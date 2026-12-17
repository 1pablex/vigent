from django.urls import path

from . import views

app_name = "contas"

urlpatterns = [
    path("entrar/", views.tela_login, name="login"),
    path("sair/", views.sair, name="logout"),
    path("definir-senha/", views.definir_senha, name="definir_senha"),
    path("verificar-codigo/", views.verificar_codigo, name="verificar_codigo"),
    path("colaboradores/novo/", views.cadastrar_colaborador, name="cadastrar"),
    path("colaboradores/<int:usuario_id>/editar/", views.editar_colaborador, name="editar"),
    path("colaboradores/<int:usuario_id>/corrigir-matricula/", views.corrigir_matricula_colaborador,
         name="corrigir_matricula"),
    path("colaboradores/<int:usuario_id>/resetar-autenticador/", views.resetar_autenticador_colaborador,
         name="resetar_autenticador"),
    path("colaboradores/<int:usuario_id>/cancelar-troca-email/", views.cancelar_troca_email_colaborador,
         name="cancelar_troca_email"),
    path("confirmar-email/", views.confirmar_email, name="confirmar_email"),
    path("esqueci-senha/", views.esqueci_senha, name="esqueci_senha"),
    path("redefinir-senha/", views.redefinir_senha, name="redefinir_senha"),
    path("senha-provisoria/reenviar/", views.reenviar_senha_provisoria,
         name="reenviar_senha_provisoria"),
    path("aceitar-termo/", views.aceitar_termo, name="aceitar_termo"),
    path("politica-privacidade/", views.ver_politica_privacidade, name="politica_privacidade"),
    path("meus-dados/", views.meus_dados, name="meus_dados"),
    path("meus-dados/exportar/", views.exportar_meus_dados, name="exportar_dados"),
    path("meus-dados/autenticador/ativar/", views.ativar_aplicativo_autenticador,
         name="totp_ativar"),
    path("meus-dados/autenticador/desativar/", views.desativar_aplicativo_autenticador,
         name="totp_desativar"),
]
