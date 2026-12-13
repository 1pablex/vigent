"""Aba "Registros e auditoria" do painel do RH (RF-27 a RF-29). A rota fica em core/urls.py."""
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import redirect, render

from auditoria.models import EmailEnviado, ExecucaoRotina, LogSistema, RegistroAcesso


@login_required
def rh_auditoria(request):
    if not request.user.e_rh:
        return redirect("treinamentos:inicio")

    busca = (request.GET.get("busca") or "").strip()
    nivel = request.GET.get("nivel") or "TODOS"
    por_pagina = request.GET.get("por_pagina") or "10"
    if por_pagina not in ("10", "15", "20"):
        por_pagina = "10"
    n = int(por_pagina)

    logs_qs = LogSistema.objects.all()
    if busca:
        logs_qs = logs_qs.filter(Q(evento__icontains=busca) | Q(detalhe__icontains=busca))
    if nivel != "TODOS":
        logs_qs = logs_qs.filter(nivel=nivel)

    pagina_logs = Paginator(logs_qs, n).get_page(request.GET.get("pagina_logs") or 1)
    pagina_jobs = Paginator(ExecucaoRotina.objects.all(), n).get_page(request.GET.get("pagina_jobs") or 1)
    pagina_email = Paginator(EmailEnviado.objects.all(), n).get_page(request.GET.get("pagina_email") or 1)
    pagina_acesso = Paginator(RegistroAcesso.objects.all(), n).get_page(request.GET.get("pagina_acesso") or 1)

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
