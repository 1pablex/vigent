"""RN-26 - validade da senha provisória e reenvio (pelo colaborador e pelo RH)."""
import importlib
from datetime import timedelta
from unittest.mock import patch

from django.apps import apps
from django.conf import settings
from django.test import TestCase, override_settings, tag
from django.urls import reverse
from django.utils import timezone

from auditoria.models import EmailEnviado, LogSistema, RegistroAcesso
from contas.models import Usuario
from contas.services import MENSAGEM_REENVIO_INDISPONIVEL, reenviar_senha_provisoria
from core.correio import MASCARA, TIPO_SENHA_REENVIADA

SENHA = "Provisoria1"
AVISO = "Sua senha provisória expirou"


def ha(**tempo):
    return timezone.now() - timedelta(**tempo)


@tag("unitario")
@override_settings(VIGENT={**settings.VIGENT, "VALIDADE_SENHA_PROVISORIA_HORAS": 24})
class SenhaProvisoriaExpiradaModelTest(TestCase):

    def novo(self, **extra):
        return Usuario.objects.create_user(matricula="T001", email="ana@nortex.com.br", nome="Ana",
                                           password=SENHA,
                                           **extra)

    def test_dentro_do_prazo_nao_expirou(self):
        self.assertFalse(self.novo(senha_provisoria_gerada_em=ha(hours=23)).senha_provisoria_expirada)

    def test_depois_do_prazo_expirou(self):
        self.assertTrue(self.novo(senha_provisoria_gerada_em=ha(hours=25)).senha_provisoria_expirada)

    def test_sem_senha_provisoria_nunca_expira(self):
        usuario = self.novo(senha_provisoria=False, senha_provisoria_gerada_em=ha(days=9))
        self.assertFalse(usuario.senha_provisoria_expirada)
        self.assertIsNone(usuario.senha_provisoria_gerada_em)   # a data só existe com a senha

    def test_conta_nova_sem_data_comeca_a_contar_ao_gravar(self):
        usuario = self.novo()
        self.assertIsNotNone(usuario.senha_provisoria_gerada_em)
        self.assertFalse(usuario.senha_provisoria_expirada)

    def test_sem_data_registrada_conta_como_expirada(self):
        usuario = self.novo()
        Usuario.objects.filter(pk=usuario.pk).update(senha_provisoria_gerada_em=None)
        usuario.refresh_from_db()
        self.assertTrue(usuario.senha_provisoria_expirada)


class CenarioSenhaExpirada(TestCase):

    def setUp(self):
        self.enviar = patch("contas.services.enviar_nova_senha_provisoria").start()
        self.addCleanup(patch.stopall)
        self.rh = Usuario.objects.create_user(
            matricula="T002", email="rh@nortex.com.br", nome="Rita RH", password="senha-123",
            grupo=Usuario.Grupo.RH, senha_provisoria=False, aceite_termo_vigente=True)
        self.bruno = Usuario.objects.create_user(
            matricula="T003", email="bruno@nortex.com.br", nome="Bruno Tavares", password=SENHA,
            senha_provisoria=True, senha_provisoria_gerada_em=ha(days=2))

    def entrar(self, senha=SENHA, email="bruno@nortex.com.br"):
        return self.client.post(reverse("contas:login"), {"email": email, "senha": senha})

    def pedir_reenvio(self):
        return self.client.post(reverse("contas:reenviar_senha_provisoria"), follow=True)

    def senha_enviada(self):
        """A senha nova que iria no e-mail ao titular."""
        return self.enviar.call_args.args[1]


class LoginComSenhaProvisoriaTest(CenarioSenhaExpirada):

    def test_dentro_do_prazo_o_login_funciona(self):
        # Arrange
        self.bruno.senha_provisoria_gerada_em = ha(hours=1)
        self.bruno.save()

        # Act
        resposta = self.entrar()

        # Assert
        self.assertRedirects(resposta, reverse("contas:definir_senha"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.bruno.pk)

    def test_depois_do_prazo_e_recusado_com_o_aviso(self):
        # Act
        resposta = self.entrar()

        # Assert: aviso com o link, sem sessão autenticada
        self.assertContains(resposta, AVISO)
        self.assertContains(resposta, reverse("contas:reenviar_senha_provisoria"))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.client.session["reenvio_provisoria"]["usuario_id"], self.bruno.pk)
        acesso = RegistroAcesso.objects.get(identificacao="bruno@nortex.com.br")
        self.assertEqual(acesso.resultado, "Senha provisória expirada")
        log = LogSistema.objects.get(evento="Senha provisória expirada")
        self.assertEqual(log.nivel, LogSistema.Nivel.WARN)

    def test_senha_errada_de_conta_expirada_mostra_so_a_mensagem_generica(self):
        # Act
        resposta = self.entrar(senha="errada")

        # Assert
        self.assertContains(resposta, "E-mail ou senha inválidos.")
        self.assertNotContains(resposta, AVISO)
        self.assertNotIn("reenvio_provisoria", self.client.session)

    def test_forca_bruta_continua_valendo_para_conta_expirada(self):
        # Arrange: 5 erros com o e-mail
        for _ in range(settings.VIGENT["MAX_TENTATIVAS_LOGIN"]):
            self.entrar(senha="errada")

        # Act: agora com a senha certa
        resposta = self.entrar()

        # Assert
        self.assertContains(resposta, "Muitas tentativas de acesso")
        self.assertNotContains(resposta, AVISO)


class ReenvioPeloColaboradorTest(CenarioSenhaExpirada):

    def test_reenvio_gera_senha_nova_e_invalida_a_antiga(self):
        # Arrange
        self.entrar()

        # Act
        resposta = self.pedir_reenvio()

        # Assert
        self.assertContains(resposta, "Enviamos uma nova senha provisória")
        self.bruno.refresh_from_db()
        nova = self.senha_enviada()
        self.assertFalse(self.bruno.check_password(SENHA))
        self.assertTrue(self.bruno.check_password(nova))
        self.assertFalse(self.bruno.senha_provisoria_expirada)   # o prazo recomeçou
        log = LogSistema.objects.get(evento="Senha provisória reenviada")
        self.assertEqual(log.nivel, LogSistema.Nivel.INFO)

    def test_com_a_senha_nova_o_login_volta_a_funcionar(self):
        # Arrange
        self.entrar()
        self.pedir_reenvio()

        # Act
        resposta = self.entrar(senha=self.senha_enviada())

        # Assert
        self.assertRedirects(resposta, reverse("contas:definir_senha"), fetch_redirect_response=False)

    def test_sem_a_marca_na_sessao_nao_ha_reenvio(self):
        # Act: direto na tela, sem ter acertado a senha
        resposta = self.pedir_reenvio()

        # Assert
        self.assertRedirects(resposta, reverse("contas:login"))
        self.enviar.assert_not_called()
        self.bruno.refresh_from_db()
        self.assertTrue(self.bruno.check_password(SENHA))

    def test_marca_vencida_nao_libera_o_reenvio(self):
        # Arrange
        self.entrar()
        minutos = settings.VIGENT["VALIDADE_MARCA_REENVIO_MIN"]

        # Act: depois da validade da marca
        with patch("contas.views.time.time", return_value=timezone.now().timestamp() + minutos * 60):
            resposta = self.pedir_reenvio()

        # Assert
        self.assertRedirects(resposta, reverse("contas:login"))
        self.enviar.assert_not_called()

    def test_a_marca_vale_para_um_pedido_so(self):
        # Arrange
        self.entrar()
        self.pedir_reenvio()

        # Act
        self.pedir_reenvio()

        # Assert
        self.assertEqual(self.enviar.call_count, 1)

    @override_settings(VIGENT={**settings.VIGENT, "MAX_REENVIOS_SENHA_PROVISORIA_DIA": 3})
    def test_teto_de_reenvios_e_respeitado(self):
        # Arrange: 3 reenvios nas últimas 24 horas
        for _ in range(3):
            EmailEnviado.objects.create(tipo=TIPO_SENHA_REENVIADA, destinatario=self.bruno.email,
                                        assunto="x", corpo="x")
        self.entrar()

        # Act
        resposta = self.pedir_reenvio()

        # Assert: mensagem neutra, nada enviado, senha antiga intacta, evento registrado
        self.assertContains(resposta, MENSAGEM_REENVIO_INDISPONIVEL)
        self.enviar.assert_not_called()
        self.bruno.refresh_from_db()
        self.assertTrue(self.bruno.check_password(SENHA))
        self.assertTrue(LogSistema.objects.filter(
            evento="Teto de reenvios de senha provisória", nivel=LogSistema.Nivel.WARN).exists())

    @override_settings(VIGENT={**settings.VIGENT, "MAX_REENVIOS_SENHA_PROVISORIA_DIA": 3})
    def test_reenvios_de_mais_de_24_horas_nao_contam_no_teto(self):
        # Arrange
        for _ in range(3):
            antigo = EmailEnviado.objects.create(tipo=TIPO_SENHA_REENVIADA,
                                                 destinatario=self.bruno.email, assunto="x")
            EmailEnviado.objects.filter(pk=antigo.pk).update(data_hora=ha(hours=25))

        # Act
        motivo = reenviar_senha_provisoria(self.bruno)

        # Assert
        self.assertIsNone(motivo)

    def test_servico_nao_age_em_conta_fora_das_condicoes(self):
        # Arrange
        dentro_do_prazo = Usuario.objects.create_user(
            matricula="T004", email="c@nortex.com.br", nome="Carla", password=SENHA,
            senha_provisoria_gerada_em=ha(hours=1))
        sem_provisoria = Usuario.objects.create_user(
            matricula="T005", email="d@nortex.com.br", nome="Davi", password=SENHA, senha_provisoria=False)
        desativada = Usuario.objects.create_user(
            matricula="T006", email="e@nortex.com.br", nome="Edu", password=SENHA, is_active=False,
            senha_provisoria_gerada_em=ha(days=2))

        # Act / Assert
        for conta in (dentro_do_prazo, sem_provisoria, desativada):
            with self.subTest(conta=conta.email):
                self.assertEqual(reenviar_senha_provisoria(conta), "nao_elegivel")
        self.enviar.assert_not_called()


class ReenvioPeloRhTest(CenarioSenhaExpirada):

    def setUp(self):
        super().setUp()
        self.client.force_login(self.rh)

    def test_lista_indica_senha_expirada_e_oferece_o_botao(self):
        resposta = self.client.get(reverse("core:rh_colaboradores"))
        self.assertContains(resposta, "Senha provisória expirada")
        self.assertContains(resposta, reverse("core:rh_reenviar_senha", args=[self.bruno.pk]))

    def test_conta_em_dia_nao_tem_o_botao(self):
        self.bruno.senha_provisoria_gerada_em = ha(hours=1)
        self.bruno.save()
        resposta = self.client.get(reverse("core:rh_colaboradores"))
        self.assertNotContains(resposta, reverse("core:rh_reenviar_senha", args=[self.bruno.pk]))

    @override_settings(VIGENT={**settings.VIGENT, "MAX_REENVIOS_SENHA_PROVISORIA_DIA": 0})
    def test_rh_reenvia_mesmo_depois_do_teto_do_colaborador(self):
        # Act
        resposta = self.client.post(reverse("core:rh_reenviar_senha", args=[self.bruno.pk]), follow=True)

        # Assert
        self.assertContains(resposta, "Nova senha provisória enviada")
        self.bruno.refresh_from_db()
        self.assertTrue(self.bruno.check_password(self.senha_enviada()))
        log = LogSistema.objects.get(evento="Senha provisória reenviada")
        self.assertEqual(log.usuario, self.rh)
        self.assertIn("pelo RH", log.detalhe)

    def test_rh_nao_reenvia_para_conta_em_dia(self):
        # Arrange
        self.bruno.senha_provisoria_gerada_em = ha(hours=1)
        self.bruno.save()

        # Act
        resposta = self.client.post(reverse("core:rh_reenviar_senha", args=[self.bruno.pk]), follow=True)

        # Assert
        self.assertContains(resposta, "nada foi enviado")
        self.enviar.assert_not_called()


class SenhaNuncaEmClaroNaAuditoriaTest(CenarioSenhaExpirada):

    @override_settings(DEBUG=False)
    def test_email_e_logs_guardam_a_senha_mascarada(self):
        # Arrange: o envio de verdade (sem o mock), para um endereço que não sai pelo Brevo
        patch.stopall()
        self.bruno.email = "bruno@nortex.invalid"
        self.bruno.save()

        # Act
        with patch("contas.services.gerar_senha_provisoria", return_value="NovaSenha9"):
            self.assertIsNone(reenviar_senha_provisoria(self.bruno))

        # Assert
        email = EmailEnviado.objects.get(tipo=TIPO_SENHA_REENVIADA)
        self.assertIn(MASCARA, email.corpo)
        self.assertNotIn("NovaSenha9", email.corpo)
        for log in LogSistema.objects.all():
            self.assertNotIn("NovaSenha9", log.detalhe)


class MigracaoDeDadosTest(TestCase):

    def test_contas_existentes_com_senha_provisoria_nao_ficam_bloqueadas(self):
        # Arrange: conta antiga, de antes do campo existir
        usuario = Usuario.objects.create_user(matricula="T007", email="f@nortex.com.br", nome="Fábio", password=SENHA)
        sem_provisoria = Usuario.objects.create_user(matricula="T008", email="g@nortex.com.br", nome="Gil",
                                                     password=SENHA, senha_provisoria=False)
        Usuario.objects.filter(pk=usuario.pk).update(senha_provisoria_gerada_em=None)
        migracao = importlib.import_module("contas.migrations.0009_preencher_senha_provisoria_gerada_em")

        # Act
        migracao.preencher(apps, None)

        # Assert
        usuario.refresh_from_db()
        sem_provisoria.refresh_from_db()
        self.assertIsNotNone(usuario.senha_provisoria_gerada_em)
        self.assertFalse(usuario.senha_provisoria_expirada)
        self.assertIsNone(sem_provisoria.senha_provisoria_gerada_em)
