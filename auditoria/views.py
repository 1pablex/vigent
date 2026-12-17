"""Aba "Registros e auditoria" do painel do RH (RF-27 a RF-29). As rotas ficam em core/urls.py.

Nome, e-mail e IP saem mascarados do servidor, inclusive dentro do detalhe (LGPD): o HTML
da listagem nunca leva o valor completo. O "Ver completo" busca um registro por vez,
só para o RH, com rate limit e registro de quem revelou o quê.
"""
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render

from auditoria.models import EmailEnviado, ExecucaoRotina, LogSistema, RegistroAcesso
from auditoria.services import (
    mascarar_email,
    mascarar_ip,
    mascarar_texto,
    padrao_de_nomes,
    registrar,
)
from contas.decorators import rh_obrigatorio
from contas.limites import limitar
from contas.models import Usuario
from contas.rede import ip_do_cliente


def _pagina(consulta, numero, por_pagina):
    pagina = Paginator(consulta, por_pagina).get_page(numero or 1)
    pagina.object_list = list(pagina.object_list)
    return pagina


def _nomes_cadastrados():
    """Nomes que a tela mascara no texto livre: os dos colaboradores não desligados (os
    desligados já aparecem pelo pseudônimo)."""
    return padrao_de_nomes(Usuario.objects.filter(pseudonimizado=False)
                           .values_list("nome", flat=True))


@rh_obrigatorio
def rh_auditoria(request):
    busca = (request.GET.get("busca") or "").strip()
    nivel = request.GET.get("nivel") or "TODOS"
    por_pagina = request.GET.get("por_pagina") or "10"
    if por_pagina not in ("10", "15", "20"):
        por_pagina = "10"
    n = int(por_pagina)

    logs_qs = LogSistema.objects.select_related("usuario")
    if busca:
        logs_qs = logs_qs.filter(Q(evento__icontains=busca) | Q(detalhe__icontains=busca))
    if nivel != "TODOS":
        logs_qs = logs_qs.filter(nivel=nivel)

    pagina_logs = _pagina(logs_qs, request.GET.get("pagina_logs"), n)
    pagina_jobs = Paginator(ExecucaoRotina.objects.all(), n).get_page(request.GET.get("pagina_jobs") or 1)
    pagina_email = _pagina(EmailEnviado.objects.all(), request.GET.get("pagina_email"), n)
    pagina_acesso = _pagina(RegistroAcesso.objects.all(), request.GET.get("pagina_acesso"), n)

    nomes = _nomes_cadastrados()
    for log in pagina_logs:
        log.detalhe_mascarado = mascarar_texto(log.detalhe, nomes)
        log.ip_mascarado = mascarar_ip(log.ip) if log.ip else "-"
    for email in pagina_email:
        email.destinatario_mascarado = mascarar_email(email.destinatario)
        email.assunto_mascarado = mascarar_texto(email.assunto, nomes)
        email.erro_mascarado = mascarar_texto(email.erro, nomes) or "-"
    for acesso in pagina_acesso:
        acesso.identificacao_mascarada = mascarar_texto(acesso.identificacao, nomes)
        acesso.ip_mascarado = mascarar_ip(acesso.ip) if acesso.ip else "-"

    return render(request, "auditoria/rh_auditoria.html", {
        "secao": "auditoria",
        "busca": busca,
        "nivel_selecionado": nivel,
        "por_pagina": por_pagina,
        "pagina_logs": pagina_logs,
        "pagina_jobs": pagina_jobs,
        "pagina_email": pagina_email,
        "pagina_acesso": pagina_acesso,
        "total_logs": LogSistema.objects.count(),
        "total_warn": LogSistema.objects.filter(nivel=LogSistema.Nivel.WARN).count(),
        "total_erro": LogSistema.objects.filter(nivel=LogSistema.Nivel.ERRO).count(),
    })


# tipo na URL -> (model, campos devolvidos, rótulo no log da revelação)
REGISTROS_REVELAVEIS = {
    "log": (LogSistema, ("detalhe", "ip"), "log do sistema"),
    "email": (EmailEnviado, ("destinatario", "assunto", "erro"), "e-mail enviado"),
    "acesso": (RegistroAcesso, ("identificacao", "ip"), "registro de acesso"),
}


@rh_obrigatorio
@limitar("revelar_auditoria")
def revelar_registro(request, tipo, registro_id):
    """Devolve, em JSON, os campos completos de um registro da auditoria.

    Mostra só o que está gravado na trilha: de um desligado, ela já traz o pseudônimo. O
    cofre de reidentificação nunca é lido aqui; ele é exclusivo do Django Admin.
    """
    if request.method != "POST":
        return redirect("core:rh_auditoria")
    if tipo not in REGISTROS_REVELAVEIS:
        raise Http404
    modelo, campos, rotulo = REGISTROS_REVELAVEIS[tipo]
    registro = get_object_or_404(modelo, pk=registro_id)
    registrar(LogSistema.Nivel.INFO, "Dados revelados na auditoria",
              f"Revelado o {rotulo} #{registro.pk}", request.user, ip_do_cliente(request))
    resposta = JsonResponse({"campos": {c: str(getattr(registro, c) or "") or "-" for c in campos}})
    resposta["Cache-Control"] = "no-store"
    return resposta
