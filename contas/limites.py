"""Rate limit das rotas críticas (login, código, redefinição de senha e afins).

É uma camada a mais, que não substitui a trava de força bruta do login (RN-22): limita
quantas requisições cada IP e cada identificador (e-mail digitado ou usuário) fazem numa
janela de tempo. Os limites ficam em VIGENT["LIMITES_REQUISICAO"], um por rota.

Os contadores ficam no cache compartilhado (DatabaseCache), então valem para todos os
workers do Gunicorn e não zeram a cada reinício. As chaves guardam só um resumo (hash)
do IP e do identificador, nunca o e-mail em texto.

Uso:
    @limitar("login", identificador=email_digitado)
    def tela_login(request): ...
"""
import hashlib
import math
import time
from functools import wraps

from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render

from auditoria.services import registrar_acesso
from contas.rede import ip_do_cliente

PREFIXO_API = "/api/"
RESULTADO = "Limite excedido"   # fora da contagem da trava de força bruta (RN-22)


# --- identificadores (o que se limita além do IP) ---
def email_digitado(request):
    """E-mail do formulário, normalizado como no login (RN-17)."""
    return (request.POST.get("email") or "").strip().lower() or None


def usuario_em_verificacao(request):
    """Usuário que passou pela senha e aguarda o segundo fator."""
    usuario_id = request.session.get("pre_2fa_usuario_id")
    return f"usuário #{usuario_id}" if usuario_id else None


def email_em_redefinicao(request):
    """E-mail que pediu o código de redefinição de senha."""
    return request.session.get("reset_email") or None


def usuario_em_reenvio(request):
    """Usuário que acertou a senha provisória já expirada e pode pedir uma nova."""
    marca = request.session.get("reenvio_provisoria") or {}
    return f"usuário #{marca['usuario_id']}" if marca.get("usuario_id") else None


def usuario_logado(request):
    usuario = getattr(request, "user", None)
    return usuario.email if usuario is not None and usuario.is_authenticated else None


# --- contagem ---
def _resumo(valor):
    return hashlib.sha256(str(valor).encode()).hexdigest()[:32]


def _contar(chave, janela_seg):
    """Soma 1 no contador da janela atual. Devolve (total, segundos até a janela virar)."""
    agora = int(time.time())
    inicio = agora - agora % janela_seg
    chave = f"{chave}:{inicio}"
    cache.add(chave, 0, timeout=janela_seg)
    try:
        total = cache.incr(chave)
    except ValueError:   # a chave expirou entre o add e o incr
        cache.set(chave, 1, timeout=janela_seg)
        total = 1
    return total, max(1, inicio + janela_seg - agora)


def espera_por_limite(nome, request, identificador=None):
    """Conta a requisição na rota `nome`. Devolve os segundos de espera (0 = dentro do limite)."""
    regra = settings.VIGENT["LIMITES_REQUISICAO"][nome]
    janela = regra["janela_min"] * 60
    esperas = []
    for tipo, valor, maximo in (("ip", ip_do_cliente(request), regra["por_ip"]),
                                ("id", identificador, regra["por_identificador"])):
        if not valor:
            continue
        total, resta = _contar(f"limite:{nome}:{tipo}:{_resumo(valor)}", janela)
        if total > maximo:
            esperas.append(resta)
    return max(esperas, default=0)


# --- resposta e registro ---
def mensagem_de_espera(espera_seg):
    minutos = max(1, math.ceil(espera_seg / 60))
    return (f"Muitas requisições em pouco tempo. Tente novamente em {minutos} "
            f"minuto{'s' if minutos > 1 else ''}.")


def corpo_limite_excedido(espera_seg):
    """JSON padronizado do 429 na API (/api/v1/)."""
    return {"detail": mensagem_de_espera(espera_seg), "codigo": "limite_excedido",
            "tentar_novamente_em": espera_seg}


def registrar_excesso(request, nome, identificacao, espera_seg):
    """RF-29 - registra o excesso uma vez por período de espera, para um ataque não
    inundar o registro de acessos."""
    ip = ip_do_cliente(request)
    marca = f"limite:{nome}:registrado:{_resumo(ip)}:{_resumo(identificacao)}"
    if not cache.add(marca, 1, timeout=espera_seg):
        return
    usuario = getattr(request, "user", None)
    grupo = usuario.get_grupo_display() if usuario is not None and usuario.is_authenticated else "-"
    registrar_acesso(identificacao=identificacao or "-", evento=f"Rate limit: {nome}",
                     grupo=grupo, ip=ip, resultado=RESULTADO)


def resposta_limite_excedido(request, espera_seg):
    """HTTP 429: página amigável nas telas e JSON padronizado na API, com Retry-After."""
    if request.path.startswith(PREFIXO_API):
        resposta = JsonResponse(corpo_limite_excedido(espera_seg), status=429)
    else:
        resposta = render(request, "429.html", {"mensagem": mensagem_de_espera(espera_seg)},
                          status=429)
    resposta["Retry-After"] = str(espera_seg)
    return resposta


def limitar(nome, identificador=usuario_logado, metodos=("POST",)):
    """Decorador de rate limit. Por padrão conta só os POST (as tentativas); rotas de
    leitura sensíveis podem passar metodos=("GET", "POST")."""
    def decorador(view):
        @wraps(view)
        def _view(request, *args, **kwargs):
            if request.method in metodos:
                ident = identificador(request) if identificador else None
                espera = espera_por_limite(nome, request, ident)
                if espera:
                    registrar_excesso(request, nome, ident, espera)
                    return resposta_limite_excedido(request, espera)
            return view(request, *args, **kwargs)
        return _view
    return decorador
