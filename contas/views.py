"""Autenticação, definição de senha e cadastro de colaboradores.

As regras ficam em contas/services.py; aqui ficam a requisição, a sessão, as mensagens
da tela.
"""
import json
import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_not_required, login_required
from django.core.paginator import Paginator
from django.core.serializers.json import DjangoJSONEncoder
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.utils.safestring import mark_safe

from auditoria.models import LogSistema
from auditoria.services import abreviar_nome, mascarar_email, registrar, registrar_acesso
from contas.autenticador import (
    chave_legivel,
    endereco_de_configuracao,
    gerar_segredo,
    qr_code_svg,
)
from contas.cifra import CifraIndisponivelError, cifrar, decifrar
from contas.decorators import rh_obrigatorio
from contas.limites import (
    email_digitado,
    email_em_redefinicao,
    limitar,
    usuario_em_reenvio,
    usuario_em_verificacao,
)
from contas.models import Departamento, TermoUso, Usuario
from contas.rede import ip_do_cliente
from contas.services import (
    MENSAGEM_REENVIO_INDISPONIVEL,
    alterar_colaborador,
    ativar_autenticador,
    autenticador_de,
    bloqueado_por_forca_bruta,
    cancelar_troca_email,
    codigo_pendente,
    confirmar_codigo,
    confirmar_troca_email,
    conta_desativada,
    corrigir_matricula,
    criar_colaborador,
    definir_senha_definitiva,
    desativar_autenticador,
    enviar_codigo_login,
    enviar_codigo_troca,
    erro_de_codigo,
    mensagem_teto,
    motivo_para_nao_remover,
    pode_corrigir_email,
    pode_corrigir_matricula,
    pode_ser_editado,
    redefinir_senha_com_codigo,
    reenviar_codigo_login,
    registrar_aceite,
    remover_colaborador,
    resetar_autenticador,
    senha_minima,
    solicitar_redefinicao,
    totp_disponivel,
    troca_pendente,
    usa_aplicativo,
    validar_colaborador,
    valor_legivel,
    verificar_codigo_aplicativo,
)
from contas.services import reenviar_senha_provisoria as servico_reenviar_senha_provisoria
from contas.sessao import marcar_sessao_ativa
from contas.termos import formatar_termo
from core.services import dados_do_titular


def _destino_seguro(request, destino):
    """Endereço para onde voltar depois do login, só se for deste mesmo site (evita o
    redirecionamento aberto: ?next=https://site-malicioso não é seguido)."""
    if destino and destino.startswith("/") and url_has_allowed_host_and_scheme(
            destino, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return destino
    return None


@login_not_required
def login_admin(request):
    """O login do Django Admin passa pelo login do Vigent, com a verificação em duas etapas.

    O formulário padrão do Admin aceitaria só e-mail e senha; com isto, a única porta de
    entrada é a do Vigent. Depois do código, a pessoa volta para a página do Admin pedida.
    GET e POST são redirecionados: um POST direto com e-mail e senha não autentica ninguém.
    """
    destino = _destino_seguro(request, request.GET.get("next")) or reverse("admin:index")
    return redirect(f"{reverse('contas:login')}?{urlencode({'next': destino})}")


@login_not_required
@limitar("login", identificador=email_digitado)
def tela_login(request):
    if request.user.is_authenticated:
        return redirect("core:inicio")

    erro = None
    if request.method == "POST":
        email = (request.POST.get("email") or "").strip().lower()   # RN-17
        senha = request.POST.get("senha") or ""
        ip = ip_do_cliente(request)

        if bloqueado_por_forca_bruta(email, ip):
            erro = ("Muitas tentativas de acesso em pouco tempo. Aguarde alguns "
                    "minutos antes de tentar novamente.")
            registrar_acesso(
                identificacao=email or "-", evento="Bloqueio por força bruta",
                grupo="-", ip=ip, resultado="Bloqueado temporariamente")
            registrar(LogSistema.Nivel.WARN, "Login bloqueado",
                      f"Limite de {settings.VIGENT['MAX_TENTATIVAS_LOGIN']} tentativas "
                      f"excedido para {email or ip}")
            return render(request, "contas/login.html", {"erro": erro})

        usuario = authenticate(request, username=email, password=senha)

        if usuario is None:
            if conta_desativada(email, senha):
                erro = "Conta desativada. Procure o setor de RH."   # RN-16
                registrar_acesso(
                    identificacao=email, evento="Tentativa de login",
                    grupo="-", ip=ip, resultado="Conta desativada")
                registrar(LogSistema.Nivel.WARN, "Login recusado",
                          f"Conta desativada - {email}")
            else:
                erro = "E-mail ou senha inválidos."
                registrar_acesso(
                    identificacao=email or "-", evento="Credencial inválida",
                    grupo="-", ip=ip, resultado="Negado")
        elif usuario.senha_provisoria_expirada:
            # RN-26 - senha certa, mas a provisória venceu: sem login e sem sessão
            # autenticada. A marca na sessão libera só o pedido de uma senha nova.
            _marcar_reenvio(request, usuario)
            registrar_acesso(
                identificacao=usuario.email, evento="Tentativa de login",
                grupo=usuario.get_grupo_display(), ip=ip, resultado="Senha provisória expirada")
            registrar(LogSistema.Nivel.WARN, "Senha provisória expirada",
                      f"Login recusado para {usuario.email}: senha provisória vencida",
                      usuario, ip)
            return render(request, "contas/login.html", {"senha_expirada": True})
        elif usuario.senha_provisoria:   # RN-26 - 2FA dispensado no primeiro acesso
            login(request, usuario)
            registrar_acesso(
                identificacao=usuario.email, evento="Login realizado",
                grupo=usuario.get_grupo_display(), ip=ip, resultado="Autorizado")
            registrar(LogSistema.Nivel.INFO, "Login realizado (senha provisória)",
                      f"{usuario.nome} - grupo {usuario.get_grupo_display()}; "
                      f"2FA dispensado no primeiro acesso", usuario, ip)
            return redirect("contas:definir_senha")
        elif usa_aplicativo(usuario):
            # 2FA pelo aplicativo autenticador: nenhum e-mail é enviado
            registrar(LogSistema.Nivel.INFO, "Aguardando código do aplicativo",
                      f"Senha correta para {usuario.email}; segundo fator pelo aplicativo "
                      "autenticador", ip=ip)
            return _ir_para_segundo_fator(request, usuario)
        elif espera := enviar_codigo_login(usuario, ip):
            erro = mensagem_teto(espera)   # teto de códigos: nada é enviado
        else:
            return _ir_para_segundo_fator(request, usuario)

    return render(request, "contas/login.html", {"erro": erro})


def _ir_para_segundo_fator(request, usuario):
    """Senha certa: guarda quem aguarda o segundo fator e para onde voltar depois."""
    request.session["pre_2fa_usuario_id"] = usuario.id
    # para onde voltar depois do código (ex.: o Django Admin); só destino interno
    destino = _destino_seguro(request, request.GET.get("next"))
    if destino:
        request.session["destino_pos_login"] = destino
    else:
        request.session.pop("destino_pos_login", None)
    return redirect("contas:verificar_codigo")


def _concluir_login(request, usuario, via_aplicativo=False):
    """Segundo fator confirmado: abre a sessão, registra e segue para o destino."""
    del request.session["pre_2fa_usuario_id"]
    destino = request.session.pop("destino_pos_login", None)
    login(request, usuario)
    ip = ip_do_cliente(request)
    registrar_acesso(
        identificacao=usuario.email, evento="Login realizado",
        grupo=usuario.get_grupo_display(), ip=ip, resultado="Autorizado")
    detalhe = f"{usuario.nome} - grupo {usuario.get_grupo_display()}"
    if via_aplicativo:
        detalhe += "; código do aplicativo autenticador"
    registrar(LogSistema.Nivel.INFO, "Login realizado", detalhe, usuario, ip)
    if usuario.senha_provisoria:
        return redirect("contas:definir_senha")
    if troca_pendente(usuario) is not None:   # aviso da troca de e-mail no próximo acesso
        return redirect("contas:confirmar_email")
    return redirect(destino or "core:inicio")

CHAVE_MARCA_REENVIO = "reenvio_provisoria"


def _marcar_reenvio(request, usuario):
    """Guarda na sessão quem acertou a senha provisória expirada, com validade curta.

    O link do aviso não leva ID: sem esta marca, a tela de reenvio não envia nada.
    """
    minutos = settings.VIGENT["VALIDADE_MARCA_REENVIO_MIN"]
    request.session[CHAVE_MARCA_REENVIO] = {"usuario_id": usuario.pk,
                                            "ate": time.time() + minutos * 60}


def _usuario_da_marca(request):
    """Dono da marca de reenvio ainda válida, ou None (marca vencida é descartada)."""
    marca = request.session.get(CHAVE_MARCA_REENVIO) or {}
    if not marca.get("usuario_id") or time.time() >= marca.get("ate", 0):
        request.session.pop(CHAVE_MARCA_REENVIO, None)
        return None
    return Usuario.objects.filter(pk=marca["usuario_id"]).first()


@login_not_required
@limitar("reenviar_senha_provisoria", identificador=usuario_em_reenvio)
def reenviar_senha_provisoria(request):
    """RN-26 - quem acertou a senha provisória vencida pede uma nova, confirmando por POST."""
    usuario = _usuario_da_marca(request)
    if usuario is None:
        messages.error(request, "Entre com o seu e-mail e a senha provisória para pedir uma nova.")
        return redirect("contas:login")

    if request.method == "POST":
        request.session.pop(CHAVE_MARCA_REENVIO, None)   # a marca vale para um pedido só
        motivo = servico_reenviar_senha_provisoria(usuario, ip=ip_do_cliente(request))
        if motivo:
            messages.error(request, MENSAGEM_REENVIO_INDISPONIVEL)
        else:
            messages.success(request, "Enviamos uma nova senha provisória para o seu e-mail.")
        return redirect("contas:login")

    return render(request, "contas/reenviar_senha_provisoria.html")


@login_not_required
def sair(request):
    logout(request)
    return redirect("contas:login")


@login_not_required
def ver_politica_privacidade(request):
    """RF-24 - política de privacidade disponível ao colaborador (versão vigente)."""
    termo = TermoUso.vigente()
    return render(request, "contas/politica_privacidade.html", {
        "termo": termo,
        "conteudo": mark_safe(formatar_termo(termo.conteudo)) if termo else "",
    })

#obrigatorio apos o login, para que o usuario troque a senha provisoria
@login_required
def definir_senha(request):
    """RN-18 - troca obrigatória no primeiro acesso."""
    if not request.user.senha_provisoria:
        return redirect("core:inicio")

    erro = None
    if request.method == "POST":
        erro = definir_senha_definitiva(request.user, request.POST.get("nova1") or "",
                                        request.POST.get("nova2") or "")
        if erro is None:
            update_session_auth_hash(request, request.user)
            marcar_sessao_ativa(request, request.user)   # a chave da sessão mudou acima
            messages.success(request, "Senha definida com sucesso.")
            return redirect("core:inicio")

    return render(request, "contas/definir_senha.html", {"erro": erro, "senha_minima": senha_minima()})

@rh_obrigatorio
def cadastrar_colaborador(request):
    """RF-17, RF-18, RN-15, RN-19, RN-20."""
    erro = None
    if request.method == "POST":
        erro, dados = validar_colaborador(request.POST)
        if not erro:
            novo = criar_colaborador(dados, request.user)
            messages.success(
                request,
                f"Colaborador cadastrado com a matrícula {novo.matricula}. "
                f"As credenciais foram enviadas para {dados['email']}.")
            return redirect("core:rh_colaboradores")

    return render(request, "contas/cadastrar.html", {
        "erro": erro,
        "departamentos": Departamento.objects.all(),
        "grupos": Usuario.Grupo.choices,
        "valores": request.POST,
    })


@rh_obrigatorio
def editar_colaborador(request, usuario_id):
    """RF-04, RN-02, RN-42 - o RH corrige o cadastro ou muda o colaborador de departamento.

    Os treinamentos exigidos passam a ser os do novo departamento na hora (RN-02);
    certificados já emitidos continuam valendo. Conta desligada não é editada: os
    dados pseudonimizados não podem voltar a identificar o titular (RN-34).
    """
    colaborador = get_object_or_404(Usuario.objects.select_related("departamento"), pk=usuario_id)
    if not pode_ser_editado(colaborador):
        messages.error(request, "Conta desligada não pode ser editada.")
        return redirect("core:rh_colaboradores")
    propria_conta = colaborador.pk == request.user.pk

    erro = None
    if request.method == "POST":
        erro, dados = validar_colaborador(request.POST, editando=colaborador)
        if not erro:
            erro, alterados = alterar_colaborador(colaborador, dados, request.user)
        if not erro:
            if not alterados:
                messages.info(request, "Nenhuma alteração para salvar.")
                return redirect("core:rh_colaboradores")

            aviso = (f"Dados da matrícula {colaborador.matricula} atualizados."
                     if not set(alterados) <= {"email", "email_corrigido"} else "")
            if "departamento_id" in alterados:
                aviso += (" Os treinamentos exigidos passam a ser os do departamento "
                          f"{valor_legivel(colaborador, 'departamento_id')}.")
            if "email" in alterados and propria_conta:
                aviso += (f" Enviamos um código para {dados['email']}: o seu e-mail só muda "
                          "depois da confirmação.")
            elif "email_corrigido" in alterados:
                aviso += (f" E-mail corrigido para {dados['email']}. Como o colaborador ainda "
                          "não acessou o sistema, a correção vale na hora e uma nova senha "
                          "provisória foi enviada ao endereço corrigido; a anterior deixou de "
                          "valer.")
            elif "email" in alterados:
                aviso += (f" O novo e-mail ({dados['email']}) fica pendente de confirmação: "
                          "o colaborador confirma no próximo acesso, com o código enviado ao "
                          "novo endereço.")
            messages.success(request, aviso.strip())
            if "email" in alterados and propria_conta:
                return redirect("contas:confirmar_email")
            return redirect("core:rh_colaboradores")
        valores = request.POST
    else:
        valores = {"nome": colaborador.nome, "email": colaborador.email, "cargo": colaborador.cargo,
                   "departamento": str(colaborador.departamento_id or ""), "grupo": colaborador.grupo}

    return render(request, "contas/cadastrar.html", {
        "erro": erro,
        "colaborador": colaborador,
        "propria_conta": propria_conta,
        "pode_corrigir_matricula": pode_corrigir_matricula(colaborador),
        "pode_corrigir_email": pode_corrigir_email(colaborador),
        "usa_aplicativo": usa_aplicativo(colaborador),
        "troca_email": troca_pendente(colaborador),
        "departamentos": Departamento.objects.all(),
        "grupos": Usuario.Grupo.choices,
        "valores": valores,
    })


@rh_obrigatorio
def corrigir_matricula_colaborador(request, usuario_id):
    """Corrige erro de digitação na matrícula, só antes do primeiro acesso do colaborador."""
    if request.method != "POST":
        return redirect("contas:editar", usuario_id)

    colaborador = get_object_or_404(Usuario, pk=usuario_id)
    anterior = colaborador.matricula
    erro = corrigir_matricula(colaborador, request.POST.get("matricula"), request.user,
                              ip_do_cliente(request))
    if erro:
        messages.error(request, erro)
    else:
        messages.success(request, f"Matrícula corrigida de {anterior} para {colaborador.matricula}.")
    return redirect("contas:editar", usuario_id)

@rh_obrigatorio
def cancelar_troca_email_colaborador(request, usuario_id):
    """O RH cancela uma troca de e-mail ainda não confirmada."""
    if request.method != "POST":
        return redirect("contas:editar", usuario_id)

    colaborador = get_object_or_404(Usuario, pk=usuario_id)
    erro = cancelar_troca_email(colaborador, request.user, ip_do_cliente(request))
    if erro:
        messages.error(request, erro)
    else:
        messages.success(request, f"Troca de e-mail da matrícula {colaborador.matricula} cancelada. "
                                  "O e-mail atual continua valendo.")
    return redirect("contas:editar", usuario_id)


@login_required
@limitar("confirmar_email")
def confirmar_email(request):
    """O dono da conta confirma o e-mail novo com o código enviado a ele (só a própria
    conta: a pendência é sempre a do usuário logado)."""
    troca = troca_pendente(request.user)
    if troca is None:
        messages.info(request, "Não há troca de e-mail pendente.")
        return redirect("contas:meus_dados")

    erro = None
    if request.method == "POST":
        ip = ip_do_cliente(request)
        if "enviar" in request.POST:
            erro = enviar_codigo_troca(request.user, ip)
            if erro is None:
                messages.success(request, f"Enviamos um código para {troca.novo_email}.")
                return redirect("contas:confirmar_email")
        else:
            erro = confirmar_troca_email(request.user, request.POST.get("codigo"), ip)
            if erro is None:
                messages.success(request, f"E-mail alterado para {request.user.email}. Use-o "
                                          "no próximo login.")
                return redirect("contas:meus_dados")
            if troca_pendente(request.user) is None:   # bloqueada ou vencida: já descartada
                messages.error(request, erro)
                return redirect("contas:meus_dados")
        troca = troca_pendente(request.user) or troca

    return render(request, "contas/confirmar_email.html", {
        "erro": erro, "troca": troca,
        "validade_min": settings.VIGENT["VALIDADE_CODIGO_TROCA_EMAIL_MIN"],
    })


@rh_obrigatorio
def resetar_autenticador_colaborador(request, usuario_id):
    """O RH desliga o aplicativo autenticador de quem perdeu o acesso a ele."""
    if request.method != "POST":
        return redirect("contas:editar", usuario_id)

    colaborador = get_object_or_404(Usuario, pk=usuario_id)
    erro = resetar_autenticador(colaborador, request.user, ip_do_cliente(request))
    if erro:
        messages.error(request, erro)
    else:
        messages.success(request, f"Autenticação em duas etapas da matrícula {colaborador.matricula} "
                                  "resetada. O próximo login usa o código por e-mail.")
    return redirect("contas:editar", usuario_id)

@login_not_required
@limitar("verificar_codigo", identificador=usuario_em_verificacao)
def verificar_codigo(request):
    """RF-21, RN-25 - segundo fator: código do aplicativo autenticador, para quem o ativou,
    ou código enviado por e-mail, para os demais. Cada conta usa um meio só."""
    usuario_id = request.session.get("pre_2fa_usuario_id")
    if not usuario_id:
        return redirect("contas:login")
    usuario = Usuario.objects.filter(pk=usuario_id).first()
    if usuario is None:
        del request.session["pre_2fa_usuario_id"]
        return redirect("contas:login")

    pelo_aplicativo = usa_aplicativo(usuario)
    erro = None
    ip = ip_do_cliente(request)
    if request.method == "POST":
        if pelo_aplicativo:
            if "reenviar" in request.POST:   # quem escolheu o aplicativo não recebe por e-mail
                erro = ("Sua conta usa o aplicativo autenticador: o código não é enviado por "
                        "e-mail. Sem acesso ao aplicativo, procure o setor de RH.")
            else:
                erro = verificar_codigo_aplicativo(usuario, request.POST.get("codigo"), ip)
                if erro is None:
                    return _concluir_login(request, usuario, via_aplicativo=True)
        elif "reenviar" in request.POST:
            erro = reenviar_codigo_login(usuario, ip)
            if erro is None:
                messages.success(request, "Um novo código foi enviado.")
        else:
            digitado = (request.POST.get("codigo") or "").strip()
            pendente = codigo_pendente(usuario)
            if confirmar_codigo(pendente, digitado):
                return _concluir_login(request, usuario)
            erro = erro_de_codigo(pendente, usuario, ip,
                                  'Clique em "Reenviar código" para receber outro.')

    return render(request, "contas/verificar_codigo.html", {
        "erro": erro, "email": usuario.email, "pelo_aplicativo": pelo_aplicativo,
    })

@login_not_required
@limitar("esqueci_senha", identificador=email_digitado)
def esqueci_senha(request):
    """RF-23, RN-27 - a resposta não revela se o e-mail está cadastrado."""
    erro = None
    if request.method == "POST":
        email = (request.POST.get("email") or "").strip().lower()
        if not email:
            erro = "Informe seu e-mail corporativo."
        else:
            usuario = Usuario.objects.filter(email=email, is_active=True).first()
            if usuario:
                solicitar_redefinicao(usuario, ip_do_cliente(request))
            # RN-27: a mesma resposta em todos os casos (cadastrado, não cadastrado ou dentro
            # do intervalo), para a tela não revelar quais e-mails existem no sistema.
            request.session["reset_email"] = email
            intervalo = settings.VIGENT["INTERVALO_REENVIO_CODIGO_MIN"]
            messages.success(request, "Se o e-mail informado estiver cadastrado, um código foi "
                                      f"enviado. Um novo código só pode ser pedido {intervalo} "
                                      "minutos depois do anterior.")
            return redirect("contas:redefinir_senha")

    return render(request, "contas/esqueci_senha.html", {"erro": erro})


@login_not_required
@limitar("redefinir_senha", identificador=email_em_redefinicao)
def redefinir_senha(request):
    """RF-23, RN-25, RN-28 - redefinição por código, senha com o tamanho mínimo configurado."""
    email = request.session.get("reset_email")
    if not email:
        return redirect("contas:esqueci_senha")

    erro = None
    if request.method == "POST":
        erro = redefinir_senha_com_codigo(
            email, (request.POST.get("codigo") or "").strip(),
            request.POST.get("nova1") or "", request.POST.get("nova2") or "", ip_do_cliente(request))
        if erro is None:
            del request.session["reset_email"]
            messages.success(request, "Senha redefinida com sucesso. Faça login com a nova senha.")
            return redirect("contas:login")

    return render(request, "contas/redefinir_senha.html",
                  {"erro": erro, "email": email, "senha_minima": senha_minima()})
@login_required
def aceitar_termo(request):
    """RF-24, RN-33 - aceite obrigatório da versão vigente do termo de uso.

    Quem já aceitou uma versão anterior vê o aviso de atualização e o resumo das mudanças.
    """
    termo = TermoUso.vigente()
    if termo is None or not request.user.precisa_aceitar_termo:
        return redirect("core:inicio")

    erro = None
    if request.method == "POST":
        # O formulário informa a versão lida: se outra foi publicada nesse meio tempo,
        # o aceite não vale para ela e a tela é mostrada de novo com o texto novo.
        if request.POST.get("versao") != termo.versao:
            erro = "O termo foi atualizado enquanto você lia. Leia a versão atual para continuar."
        elif request.POST.get("aceito") == "on":
            registrar_aceite(request.user, ip_do_cliente(request))
            return redirect("core:inicio")
        else:
            erro = "É necessário marcar a caixa de aceite para continuar."

    return render(request, "contas/aceitar_termo.html", {
        "erro": erro,
        "termo": termo,
        "conteudo": mark_safe(formatar_termo(termo.conteudo)),
        "aceite_anterior": request.user.ultimo_aceite,
    })

@login_required
def meus_dados(request):
    """Dados cadastrais do próprio usuário, somente leitura (RF-25, RN-37, LGPD, art. 18, II - acesso aos dados)."""
    usuario = (Usuario.objects
               .select_related("departamento")
               .only("nome", "matricula", "cargo", "data_cadastro", "departamento__nome")
               .get(pk=request.user.pk))
    return render(request, "contas/meus_dados.html", {
        "usuario": usuario, "aceite": request.user.ultimo_aceite,
        "autenticador": autenticador_de(request.user), "totp_disponivel": totp_disponivel(),
    })


@login_required
@limitar("exportar_dados")
def exportar_meus_dados(request):
    """LGPD, art. 18, II e V - o titular baixa os próprios dados em JSON.

    Sem nenhum id na URL: só request.user, então não há como pedir os dados de outra
    pessoa. POST com CSRF, porque gera registro na auditoria.
    """
    if request.method != "POST":
        return redirect("contas:meus_dados")
    conteudo = json.dumps(dados_do_titular(request.user), cls=DjangoJSONEncoder,
                          ensure_ascii=False, indent=2)
    registrar(LogSistema.Nivel.INFO, "Dados pessoais exportados",
              "Exportação pelo próprio titular (LGPD, art. 18, II e V)",
              request.user, ip_do_cliente(request))
    resposta = HttpResponse(conteudo, content_type="application/json; charset=utf-8")
    resposta["Content-Disposition"] = (
        f'attachment; filename="vigent-meus-dados-{timezone.localdate():%Y%m%d}.json"')
    resposta["Cache-Control"] = "no-store"
    return resposta


CHAVE_ATIVACAO_TOTP = "ativacao_totp"


def _segredo_em_ativacao(request):
    """Segredo do QR Code mostrado na ativação. Devolve (segredo, novo).

    Fica na sessão cifrado (a sessão é gravada no banco) e vale por
    VIGENT["TOTP_VALIDADE_ATIVACAO_MIN"]; recarregar a tela não troca o QR Code já escaneado.
    """
    guardado = request.session.get(CHAVE_ATIVACAO_TOTP) or {}
    if guardado.get("segredo") and time.time() < guardado.get("ate", 0):
        try:
            return decifrar(guardado["segredo"]), False
        except CifraIndisponivelError:
            pass
    segredo = gerar_segredo()
    minutos = settings.VIGENT["TOTP_VALIDADE_ATIVACAO_MIN"]
    request.session[CHAVE_ATIVACAO_TOTP] = {"segredo": cifrar(segredo),
                                            "ate": time.time() + minutos * 60}
    return segredo, True


@login_required
@limitar("totp_ativar")
def ativar_aplicativo_autenticador(request):
    """Ativa o 2FA pelo aplicativo autenticador da própria conta (QR Code e confirmação)."""
    if autenticador_de(request.user) is not None:
        messages.info(request, "A autenticação em duas etapas já está ativa.")
        return redirect("contas:meus_dados")
    if not totp_disponivel():
        messages.error(request, "A autenticação por aplicativo está indisponível no momento.")
        return redirect("contas:meus_dados")

    segredo, novo = _segredo_em_ativacao(request)
    erro = None
    if request.method == "POST":
        if novo:
            erro = "O QR Code anterior expirou. Escaneie o novo QR Code e digite o código gerado."
        else:
            erro = ativar_autenticador(request.user, segredo, request.POST.get("codigo"),
                                       ip_do_cliente(request))
        if erro is None:
            request.session.pop(CHAVE_ATIVACAO_TOTP, None)
            messages.success(request, "Autenticação em duas etapas ativada. A partir do próximo "
                                      "login, o código vem do aplicativo e não mais do e-mail.")
            return redirect("contas:meus_dados")

    endereco = endereco_de_configuracao(segredo, request.user.email)
    return render(request, "contas/ativar_autenticador.html", {
        "erro": erro,
        "qr_code": mark_safe(qr_code_svg(endereco)),   # SVG gerado aqui, sem dado do usuário em texto
        "chave": chave_legivel(segredo),
        "validade_min": settings.VIGENT["TOTP_VALIDADE_ATIVACAO_MIN"],
    })


@login_required
@limitar("totp_desativar")
def desativar_aplicativo_autenticador(request):
    """Desativa o aplicativo autenticador da própria conta (senha atual ou código válido)."""
    if request.method != "POST":
        return redirect("contas:meus_dados")
    erro = desativar_autenticador(request.user, request.POST.get("senha") or "",
                                  (request.POST.get("codigo") or "").strip(),
                                  ip_do_cliente(request))
    if erro:
        messages.error(request, erro)
    else:
        messages.success(request, "Autenticação em duas etapas desativada. O código do login "
                                  "volta a ser enviado por e-mail.")
    return redirect("contas:meus_dados")


# --- Painel do RH: lista de colaboradores e desligamento (rotas em core/urls.py) ---
COLABORADORES_POR_PAGINA = 10


@rh_obrigatorio
def rh_colaboradores(request):
    busca = (request.GET.get("busca") or "").strip()
    departamento_id = request.GET.get("departamento") or "TODOS"
    if not departamento_id.isdigit():   # valor inválido na URL vira "todos", sem erro 500
        departamento_id = "TODOS"

    colaboradores = (Usuario.objects.select_related("departamento", "troca_email__codigo")
                     .order_by("nome", "pk"))
    if busca:
        colaboradores = colaboradores.filter(
            Q(matricula__icontains=busca) | Q(nome__icontains=busca) | Q(email__icontains=busca)
        )
    if departamento_id != "TODOS":
        colaboradores = colaboradores.filter(departamento_id=departamento_id)

    pagina = Paginator(colaboradores, COLABORADORES_POR_PAGINA).get_page(request.GET.get("pagina"))
    # LGPD: a lista mostra nome e e-mail mascarados; o completo só pelo "Ver completo"
    for colaborador in pagina:
        colaborador.nome_mascarado = abreviar_nome(colaborador.nome)
        colaborador.email_mascarado = mascarar_email(colaborador.email)

    return render(request, "contas/rh/colaboradores.html", {
        "secao": "colaboradores",
        "colaboradores": pagina,
        "pagina": pagina,
        "departamentos": Departamento.objects.all(),
        "departamento_selecionado": departamento_id,
        "busca": busca,
        "total_ativos": Usuario.objects.filter(is_active=True).count(),
        "total_desligados": Usuario.objects.filter(is_active=False).count(),
    })


@rh_obrigatorio
@limitar("revelar_colaborador")
def rh_revelar_colaborador(request, usuario_id):
    """Devolve, em JSON, o nome e o e-mail completos de um colaborador da lista do RH.

    De um desligado sai só o pseudônimo que está no cadastro; o cofre de reidentificação
    nunca é lido aqui. Cada revelação fica registrada na auditoria.
    """
    if request.method != "POST":
        return redirect("core:rh_colaboradores")
    colaborador = get_object_or_404(Usuario.objects.select_related("troca_email__codigo"),
                                    pk=usuario_id)
    registrar(LogSistema.Nivel.INFO, "Dados revelados na lista de colaboradores",
              f"Revelado o cadastro da matrícula {colaborador.matricula}", request.user,
              ip_do_cliente(request))
    campos = {"nome": colaborador.nome, "email": colaborador.email}
    troca = getattr(colaborador, "troca_email", None)
    if troca and not troca.expirada:
        campos["email_pendente"] = f"Novo e-mail: {troca.novo_email}"
    resposta = JsonResponse({"campos": campos})
    resposta["Cache-Control"] = "no-store"
    return resposta


@rh_obrigatorio
def rh_remover_colaborador(request, usuario_id):
    """RF-26, RN-34, RN-36 - desligamento com pseudonimização."""
    if request.method != "POST":
        return redirect("core:rh_colaboradores")

    usuario = get_object_or_404(Usuario, pk=usuario_id)
    erro = motivo_para_nao_remover(usuario, request.user)
    if erro:
        messages.error(request, erro)
    elif usuario.is_active:
        matricula = usuario.matricula
        remover_colaborador(usuario, request.user)
        messages.success(request, f"Matrícula {matricula} desligada e dados pseudonimizados.")
    return redirect("core:rh_colaboradores")


@rh_obrigatorio
def rh_reenviar_senha_provisoria(request, usuario_id):
    """RN-26 - o RH gera e envia uma nova senha provisória para quem deixou a anterior vencer."""
    if request.method != "POST":
        return redirect("core:rh_colaboradores")

    usuario = get_object_or_404(Usuario, pk=usuario_id)
    motivo = servico_reenviar_senha_provisoria(usuario, solicitado_por=request.user,
                                               ip=ip_do_cliente(request))
    if motivo:
        messages.error(request, f"A matrícula {usuario.matricula} não está com senha provisória "
                                "expirada: nada foi enviado.")
    else:
        messages.success(request, f"Nova senha provisória enviada para {usuario.email}.")
    return redirect("core:rh_colaboradores")
