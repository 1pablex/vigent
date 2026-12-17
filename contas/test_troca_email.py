"""Troca de e-mail com confirmação no endereço novo.

O usuario.email só muda depois do código enviado ao endereço novo. Quem confirma é o
dono da conta: o próprio RH quando troca o seu, ou o colaborador no próximo acesso,
quando o RH trocou o dele. A exceção é antes do primeiro acesso: o e-mail digitado
errado no cadastro é corrigido na hora, com nova senha provisória. O envio pelo Brevo é
substituído por mock (ou por um endereço .invalid, que só registra na auditoria).
"""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.admin.sites import site
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from auditoria.models import EmailEnviado, LogSistema
from auditoria.services import mascarar_email
from contas.admin import UsuarioAdmin
from contas.models import CodigoVerificacao, TrocaEmailPendente
from contas.services import (
    corrigir_email_antes_do_primeiro_acesso,
    gerar_codigo_verificacao,
    remover_colaborador,
    troca_pendente,
)
from core.correio import MASCARA, enviar_codigo_troca_email

Usuario = get_user_model()
SENHA = "senha-123"
Finalidade = CodigoVerificacao.Finalidade


def codigo_errado(certo):
    return "000000" if certo != "000000" else "111111"


class CenarioTroca(TestCase):

    def setUp(self):
        self.enviar_troca = patch("contas.services.enviar_codigo_troca_email").start()
        self.enviar_login = patch("contas.services.enviar_codigo_verificacao").start()
        self.addCleanup(patch.stopall)
        self.rh = Usuario.objects.create_user(
            matricula="T001", email="rh@nortex.com.br", nome="Rita RH", password=SENHA,
            grupo=Usuario.Grupo.RH, senha_provisoria=False, aceite_termo_vigente=True)
        self.carlos = Usuario.objects.create_user(
            matricula="T002", email="carlos@nortex.com.br", nome="Carlos Pereira", password=SENHA,
            cargo="Analista", senha_provisoria=False, aceite_termo_vigente=True)

    def editar(self, usuario, **mudancas):
        dados = {"nome": usuario.nome, "email": usuario.email, "cargo": usuario.cargo or "Analista",
                 "departamento": "", "grupo": usuario.grupo, **mudancas}
        return self.client.post(reverse("contas:editar", args=[usuario.pk]), dados)

    def rh_troca_email_do_carlos(self, novo="carlos.novo@nortex.com.br"):
        self.client.force_login(self.rh)
        self.editar(self.carlos, email=novo)
        self.client.logout()

    def entrar(self, email, senha=SENHA):
        """Login completo (senha e código do 2FA por e-mail)."""
        self.client.post(reverse("contas:login"), {"email": email, "senha": senha})
        codigo = self.enviar_login.call_args.args[1]
        return self.client.post(reverse("contas:verificar_codigo"), {"codigo": codigo})

    def pedir_codigo(self):
        return self.client.post(reverse("contas:confirmar_email"), {"enviar": "1"})

    def ultimo_codigo_de_troca(self):
        return self.enviar_troca.call_args.args[2]

    def confirmar(self, codigo):
        return self.client.post(reverse("contas:confirmar_email"), {"codigo": codigo}, follow=True)


class TrocaPeloRhTest(CenarioTroca):
    """O RH troca o e-mail de outro colaborador: quem confirma é o colaborador."""

    def test_email_nao_muda_e_a_troca_fica_pendente_sem_enviar_codigo(self):
        self.client.force_login(self.rh)
        resposta = self.editar(self.carlos, email="  Carlos.Novo@Nortex.com.br ")
        self.assertRedirects(resposta, reverse("core:rh_colaboradores"))

        self.carlos.refresh_from_db()
        self.assertEqual(self.carlos.email, "carlos@nortex.com.br")
        troca = TrocaEmailPendente.objects.get(usuario=self.carlos)
        self.assertEqual((troca.novo_email, troca.solicitado_por), ("carlos.novo@nortex.com.br", self.rh))
        self.assertFalse(troca.codigo_enviado)
        self.enviar_troca.assert_not_called()   # venceria antes do próximo acesso
        log = LogSistema.objects.get(evento="Troca de e-mail solicitada")
        self.assertIn("ca***@no****.com.br → ca***@no****.com.br", log.detalhe)
        self.assertNotIn("carlos.novo@", log.detalhe)

    def test_rh_ve_a_troca_pendente_na_lista_e_na_edicao(self):
        self.rh_troca_email_do_carlos()
        self.client.force_login(self.rh)
        self.assertContains(self.client.get(reverse("core:rh_colaboradores")),
                            "E-mail pendente de confirmação")
        edicao = self.client.get(reverse("contas:editar", args=[self.carlos.pk]))
        self.assertContains(edicao, "carlos.novo@nortex.com.br")
        self.assertContains(edicao, reverse("contas:cancelar_troca_email", args=[self.carlos.pk]))

    def test_colaborador_confirma_no_proximo_acesso(self):
        self.rh_troca_email_do_carlos()

        resposta = self.entrar("carlos@nortex.com.br")   # o login ainda é o e-mail atual
        self.assertRedirects(resposta, reverse("contas:confirmar_email"))
        self.assertContains(self.client.get(reverse("core:inicio"), follow=True),
                            "Seu e-mail de acesso está sendo alterado")

        self.pedir_codigo()
        self.assertEqual(self.enviar_troca.call_args.args[1], "carlos.novo@nortex.com.br")
        registro = CodigoVerificacao.objects.get(finalidade=Finalidade.TROCA_EMAIL)
        self.assertAlmostEqual(registro.data_expiracao, timezone.now() + timedelta(minutes=15),
                               delta=timedelta(seconds=30))

        resposta = self.confirmar(self.ultimo_codigo_de_troca())
        self.assertContains(resposta, "E-mail alterado para carlos.novo@nortex.com.br")
        self.carlos.refresh_from_db()
        self.assertEqual(self.carlos.email, "carlos.novo@nortex.com.br")
        self.assertFalse(TrocaEmailPendente.objects.exists())
        log = LogSistema.objects.get(evento="E-mail alterado")
        self.assertEqual((log.nivel, log.usuario), (LogSistema.Nivel.WARN, self.carlos))
        self.assertIn("ca***@no****.com.br → ca***@no****.com.br", log.detalhe)
        self.assertNotIn("carlos@", log.detalhe)

    def test_reenvio_respeita_o_intervalo(self):
        self.rh_troca_email_do_carlos()
        self.entrar("carlos@nortex.com.br")
        self.pedir_codigo()   # o primeiro envio dispensa o intervalo (o login acabou de mandar um)
        resposta = self.pedir_codigo()
        self.assertContains(resposta, "Aguarde")
        self.assertEqual(self.enviar_troca.call_count, 1)

    def test_rh_cancela_a_troca(self):
        self.rh_troca_email_do_carlos()
        self.client.force_login(self.rh)
        resposta = self.client.post(reverse("contas:cancelar_troca_email", args=[self.carlos.pk]),
                                    follow=True)
        self.assertContains(resposta, "cancelada")
        self.assertFalse(TrocaEmailPendente.objects.exists())
        self.assertTrue(LogSistema.objects.filter(evento="Troca de e-mail cancelada").exists())

    def test_get_nao_cancela(self):
        self.rh_troca_email_do_carlos()
        self.client.force_login(self.rh)
        self.client.get(reverse("contas:cancelar_troca_email", args=[self.carlos.pk]))
        self.assertTrue(TrocaEmailPendente.objects.exists())

    def test_endereco_aguardando_outra_conta_e_recusado(self):
        self.rh_troca_email_do_carlos()
        ana = Usuario.objects.create_user(
            matricula="T003", email="ana@nortex.com.br", nome="Ana Souza", password=SENHA,
            cargo="Analista", senha_provisoria=False, aceite_termo_vigente=True)
        self.client.force_login(self.rh)
        resposta = self.editar(ana, email="carlos.novo@nortex.com.br")
        self.assertContains(resposta, "Este endereço aguarda a confirmação de outra conta.")
        self.assertFalse(TrocaEmailPendente.objects.filter(usuario=ana).exists())

    def test_salvar_de_novo_o_mesmo_endereco_nao_refaz_a_troca(self):
        self.rh_troca_email_do_carlos()
        self.rh_troca_email_do_carlos()
        self.assertEqual(LogSistema.objects.filter(evento="Troca de e-mail solicitada").count(), 1)

    def test_desligamento_apaga_a_troca(self):
        self.rh_troca_email_do_carlos()
        remover_colaborador(self.carlos, self.rh)
        self.assertFalse(TrocaEmailPendente.objects.exists())


class TrocaPeloProprioTest(CenarioTroca):
    """O RH troca o próprio e-mail: o código vai na hora e ele mesmo confirma."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.rh)

    def test_codigo_vai_na_hora_e_a_confirmacao_troca_o_email(self):
        resposta = self.editar(self.rh, email="rita@nortex.com.br")
        self.assertRedirects(resposta, reverse("contas:confirmar_email"))
        self.enviar_troca.assert_called_once()
        self.rh.refresh_from_db()
        self.assertEqual(self.rh.email, "rh@nortex.com.br")

        self.confirmar(self.ultimo_codigo_de_troca())
        self.rh.refresh_from_db()
        self.assertEqual(self.rh.email, "rita@nortex.com.br")

    def test_codigo_errado_informa_as_tentativas(self):
        self.editar(self.rh, email="rita@nortex.com.br")
        resposta = self.confirmar(codigo_errado(self.ultimo_codigo_de_troca()))
        self.assertContains(resposta, "Código incorreto. Tentativas restantes: 4.")
        self.rh.refresh_from_db()
        self.assertEqual(self.rh.email, "rh@nortex.com.br")

    def test_cinco_erros_cancelam_a_troca(self):
        self.editar(self.rh, email="rita@nortex.com.br")
        certo = self.ultimo_codigo_de_troca()
        for _ in range(5):
            resposta = self.confirmar(codigo_errado(certo))
        self.assertContains(resposta, "bloqueado após 5 tentativas incorretas")
        self.assertFalse(TrocaEmailPendente.objects.exists())
        self.confirmar(certo)
        self.rh.refresh_from_db()
        self.assertEqual(self.rh.email, "rh@nortex.com.br")

    def test_troca_vence_junto_com_o_codigo(self):
        self.editar(self.rh, email="rita@nortex.com.br")
        codigo = self.ultimo_codigo_de_troca()
        CodigoVerificacao.objects.filter(finalidade=Finalidade.TROCA_EMAIL).update(
            data_expiracao=timezone.now() - timedelta(seconds=1))

        resposta = self.client.get(reverse("contas:confirmar_email"))
        self.assertRedirects(resposta, reverse("contas:meus_dados"))
        self.assertFalse(TrocaEmailPendente.objects.exists())
        self.assertTrue(LogSistema.objects.filter(evento="Troca de e-mail expirada").exists())
        self.confirmar(codigo)
        self.rh.refresh_from_db()
        self.assertEqual(self.rh.email, "rh@nortex.com.br")

    def test_unicidade_e_conferida_de_novo_na_confirmacao(self):
        self.editar(self.rh, email="rita@nortex.com.br")
        Usuario.objects.create_user(   # outra conta ficou com o endereço nesse meio tempo
            matricula="T009", email="rita@nortex.com.br", nome="Outra Rita", password=SENHA)
        resposta = self.confirmar(self.ultimo_codigo_de_troca())
        self.assertContains(resposta, "passou a ser usado por outra conta")
        self.rh.refresh_from_db()
        self.assertEqual(self.rh.email, "rh@nortex.com.br")
        self.assertFalse(TrocaEmailPendente.objects.exists())


class FinalidadeDoCodigoTest(CenarioTroca):

    def test_codigo_do_login_nao_confirma_a_troca(self):
        self.client.force_login(self.rh)
        self.editar(self.rh, email="rita@nortex.com.br")
        _, codigo_login = gerar_codigo_verificacao(self.rh, Finalidade.LOGIN)
        self.confirmar(codigo_login)
        self.rh.refresh_from_db()
        self.assertEqual(self.rh.email, "rh@nortex.com.br")

    def test_codigos_de_troca_e_de_redefinicao_nao_entram_no_login(self):
        for finalidade in (Finalidade.TROCA_EMAIL, Finalidade.REDEFINICAO):
            with self.subTest(finalidade=finalidade):
                self.client.logout()
                self.client.post(reverse("contas:login"),
                                 {"email": "carlos@nortex.com.br", "senha": SENHA})
                _, codigo = gerar_codigo_verificacao(self.carlos, finalidade)
                self.client.post(reverse("contas:verificar_codigo"), {"codigo": codigo})
                self.assertNotIn("_auth_user_id", self.client.session)


class CorrecaoAntesDoPrimeiroAcessoTest(CenarioTroca):
    """E-mail digitado errado no cadastro: o colaborador nunca entrou (a senha foi para o
    endereço errado), então não teria como confirmar a troca. A correção vale na hora."""

    def setUp(self):
        super().setUp()
        self.primeiro_acesso = patch("contas.services.enviar_primeiro_acesso").start()
        self.novato = Usuario.objects.create_user(
            matricula="T010", email="joao.siva@nortex.com.br", nome="João Silva",
            password=SENHA, cargo="Analista")
        self.client.force_login(self.rh)

    def test_email_e_corrigido_na_hora_com_nova_senha(self):
        resposta = self.editar(self.novato, email="joao.silva@nortex.com.br")
        self.assertRedirects(resposta, reverse("core:rh_colaboradores"))
        self.novato.refresh_from_db()
        self.assertEqual(self.novato.email, "joao.silva@nortex.com.br")
        self.assertFalse(TrocaEmailPendente.objects.filter(usuario=self.novato).exists())
        conta, senha = self.primeiro_acesso.call_args.args
        self.assertEqual(conta.email, "joao.silva@nortex.com.br")
        self.assertTrue(self.novato.check_password(senha))
        self.assertFalse(self.novato.check_password(SENHA))   # a senha antiga não vale mais
        self.assertTrue(self.novato.senha_provisoria)

    def test_correcao_fica_no_log_com_emails_mascarados(self):
        self.editar(self.novato, email="joao.silva@nortex.com.br")
        log = LogSistema.objects.get(evento="E-mail corrigido")
        self.assertEqual(log.nivel, LogSistema.Nivel.WARN)
        self.assertIn("jo***@no****.com.br → jo***@no****.com.br", log.detalhe)
        self.assertNotIn("joao.silva", log.detalhe)
        self.assertNotIn("joao.siva", log.detalhe)

    def test_mensagem_e_dica_da_tela(self):
        pagina = self.client.get(reverse("contas:editar", args=[self.novato.pk]))
        self.assertContains(pagina, "a correção do e-mail vale na hora")
        resposta = self.editar(self.novato, email="joao.silva@nortex.com.br")
        aviso = [str(m) for m in resposta.wsgi_request._messages]
        self.assertTrue(any("E-mail corrigido para joao.silva@nortex.com.br" in m for m in aviso))

    def test_correcao_descarta_troca_pendente(self):
        TrocaEmailPendente.objects.create(usuario=self.novato, novo_email="x@nortex.com.br",
                                          solicitado_por=self.rh)
        self.editar(self.novato, email="joao.silva@nortex.com.br")
        self.assertFalse(TrocaEmailPendente.objects.filter(usuario=self.novato).exists())

    def test_depois_do_primeiro_acesso_a_troca_fica_pendente(self):
        self.novato.last_login = timezone.now()
        self.novato.save(update_fields=["last_login"])
        self.editar(self.novato, email="joao.silva@nortex.com.br")
        self.novato.refresh_from_db()
        self.assertEqual(self.novato.email, "joao.siva@nortex.com.br")
        self.assertEqual(self.novato.troca_email.novo_email, "joao.silva@nortex.com.br")
        self.primeiro_acesso.assert_not_called()

    def test_servico_recusa_quem_ja_acessou_e_endereco_de_outra_conta(self):
        erro = corrigir_email_antes_do_primeiro_acesso(self.novato, "carlos@nortex.com.br", self.rh)
        self.assertEqual(erro, "Já existe um colaborador com este e-mail.")
        erro = corrigir_email_antes_do_primeiro_acesso(self.carlos, "c2@nortex.com.br", self.rh)
        self.assertIn("já acessou o sistema", erro)
        self.carlos.refresh_from_db()
        self.assertEqual(self.carlos.email, "carlos@nortex.com.br")
        self.primeiro_acesso.assert_not_called()


class SoODonoConfirmaTest(CenarioTroca):

    def test_outro_usuario_nao_confirma_a_troca_alheia(self):
        self.rh_troca_email_do_carlos()
        self.client.force_login(self.rh)
        self.pedir_codigo()
        resposta = self.client.get(reverse("contas:confirmar_email"))
        self.assertRedirects(resposta, reverse("contas:meus_dados"))
        self.enviar_troca.assert_not_called()
        self.assertIsNone(TrocaEmailPendente.objects.get().codigo)

    def test_colaborador_nao_cancela(self):
        self.rh_troca_email_do_carlos()
        self.client.force_login(self.carlos)
        self.client.post(reverse("contas:cancelar_troca_email", args=[self.carlos.pk]))
        self.assertTrue(TrocaEmailPendente.objects.exists())


class AuditoriaEAdminTest(CenarioTroca):

    def test_codigo_sai_mascarado_no_email_enviado(self):
        patch.stopall()
        with patch("contas.services.enviar_codigo_troca_email", wraps=enviar_codigo_troca_email) as envio:
            self.client.force_login(self.rh)
            self.editar(self.rh, email="rita@exemplo.invalid")   # .invalid: só registra
        codigo = envio.call_args.args[2]
        registro = EmailEnviado.objects.get(destinatario="rita@exemplo.invalid")
        self.assertNotIn(codigo, registro.corpo)
        self.assertIn(MASCARA, registro.corpo)
        self.assertNotIn(codigo, CodigoVerificacao.objects.get().codigo_hash)

    def test_mascara_de_email(self):
        self.assertEqual(mascarar_email("carlos@nortex.com.br"), "ca***@no****.com.br")
        self.assertEqual(mascarar_email("x"), "***")

    def test_admin_nao_edita_o_email_de_conta_existente(self):
        admin = UsuarioAdmin(Usuario, site)
        requisicao = RequestFactory().get("/")
        self.assertIn("email", admin.get_readonly_fields(requisicao, self.carlos))
        self.assertNotIn("email", admin.get_readonly_fields(requisicao, None))

    def test_troca_pendente_ignora_quem_nao_tem(self):
        self.assertIsNone(troca_pendente(self.carlos))
