"""Rotas do início e do painel do RH.

O core monta o painel: as rotas e os nomes (core:rh_...) ficam aqui, e cada tela é
servida pela view do app dono do assunto (contas, auditoria, avaliacoes).
"""
from django.urls import path

from auditoria import views as views_auditoria
from avaliacoes import views as views_avaliacoes
from contas import views as views_contas

from . import views

app_name = "core"

urlpatterns = [
    path("", views.inicio, name="inicio"),
    path("rh/colaboradores/", views_contas.rh_colaboradores, name="rh_colaboradores"),
    path("rh/colaboradores/<int:usuario_id>/remover/", views_contas.rh_remover_colaborador, name="rh_remover"),
    path("rh/auditoria/", views_auditoria.rh_auditoria, name="rh_auditoria"),
    path("rh/dashboard/", views.rh_dashboard, name="rh_dashboard"),
    path("rh/conformidade/", views.rh_conformidade, name="rh_conformidade"),
    path("rh/reciclagem/<int:usuario_id>/<int:curso_id>/", views_avaliacoes.rh_solicitar_reciclagem,
         name="rh_reciclagem"),
]
