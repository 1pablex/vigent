"""Telas do core: o direcionamento após o login e as telas de agregação do painel do RH
(dashboard e conformidade). As demais telas do painel ficam nos apps donos e são ligadas
às rotas em core/urls.py.
"""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.management import call_command
from django.core.paginator import Paginator
from django.shortcuts import redirect, render
from django.urls import reverse

from auditoria.models import ExecucaoRotina
from auditoria.services import rotinas_atrasadas
from core.services import conformidade_por_departamento, kpis_conformidade, matriz_conformidade, qualidade_percebida


# após o login (tela de início)
@login_required
def inicio(request):
    if request.user.e_rh:
        return redirect("core:rh_colaboradores")
    return redirect("treinamentos:inicio")


@login_required
def rh_dashboard(request):
    """RF-30 - dashboard de indicadores. A tela é HTML; os números vêm da API (/api/v1/)."""
    if not request.user.e_rh:
        return redirect("treinamentos:inicio")
    endpoints = {
        "conformidade": reverse("api:conformidade"),
        "departamentos": reverse("api:conformidade_departamentos"),
        "cursos": reverse("api:conformidade_cursos"),
        "vencimentos": reverse("api:vencimentos"),
        "reacao": reverse("api:reacao"),
        "qualidade": reverse("api:qualidade"),
    }
    return render(request, "core/rh_dashboard.html",
                  {"secao": "dashboard", "endpoints": endpoints,
                   "dias_alerta": settings.VIGENT["DIAS_ALERTA_VENCIMENTO"]})


CONFORMIDADE_POR_PAGINA = 10


@login_required
def rh_conformidade(request):
    if not request.user.e_rh:
        return redirect("treinamentos:inicio")

    if request.method == "POST" and "rodar_rotina" in request.POST:
        call_command("verificar_vencimentos")
        call_command("expurgar_reidentificacoes")
        messages.success(request, "Rotinas de vencimento e expurgo executadas.")
        return redirect("core:rh_conformidade")

    linhas_completas = matriz_conformidade()

    busca = (request.GET.get("busca") or "").strip().lower()
    situacao_filtro = request.GET.get("situacao") or "TODOS"

    linhas = linhas_completas
    if busca:
        linhas = [linha for linha in linhas if busca in linha["usuario"].nome.lower()
                 or busca in linha["usuario"].matricula.lower()
                 or busca in linha["curso"].nome.lower()]
    if situacao_filtro != "TODOS":
        linhas = [linha for linha in linhas if linha["situacao"] == situacao_filtro]

    pagina = Paginator(linhas, CONFORMIDADE_POR_PAGINA).get_page(request.GET.get("pagina"))

    return render(request, "core/rh_conformidade.html", {
        "secao": "conformidade",
        "dias_alerta": settings.VIGENT["DIAS_ALERTA_VENCIMENTO"],
        "busca": request.GET.get("busca") or "",
        "situacao_selecionada": situacao_filtro,
        "linhas": pagina,
        "pagina": pagina,
        "total_linhas": len(linhas),
        "kpis": kpis_conformidade(linhas_completas),
        "departamentos": conformidade_por_departamento(linhas_completas),
        "qualidade": qualidade_percebida(linhas_completas),
        "ultima_execucao": ExecucaoRotina.objects.order_by("-data_hora").first(),
        "rotinas_atrasadas": rotinas_atrasadas(),
    })
