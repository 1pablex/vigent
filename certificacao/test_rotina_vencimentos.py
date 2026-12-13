"""Testes unitários da rotina verificar_vencimentos (RF-13, RN-11, RN-12).

Banco, envio de e-mail (Brevo) e log de auditoria são mocks: o teste verifica
apenas a decisão da rotina de notificar ou não cada certificado.
"""
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, tag

from auditoria.models import LogSistema
from certificacao.management.commands.verificar_vencimentos import Command, marco_devido, marcos_dias

MODULO = "certificacao.management.commands.verificar_vencimentos"


def certificado(dias):
    return SimpleNamespace(
        usuario=SimpleNamespace(email="colab@nortex.com.br"),
        curso=SimpleNamespace(nome="LGPD"),
        dias_para_vencer=dias,
    )


@tag("unitario")
@patch(f"{MODULO}.registrar")
@patch("auditoria.services.ExecucaoRotina")
@patch(f"{MODULO}.enviar_alerta_vencimento")
@patch(f"{MODULO}.NotificacaoEnviada")
@patch(f"{MODULO}.certificados_monitorados")
class VerificarVencimentosTest(SimpleTestCase):

    def _rodar(self, certificado_mock, notificacao_mock, certificados, ja_notificado=False):
        certificado_mock.return_value = certificados
        notificacao_mock.objects.filter.return_value.exists.return_value = ja_notificado
        Command(stdout=StringIO()).handle()

    def test_deve_enviar_alerta_quando_certificado_atinge_marco_de_30_dias(
            self, certificado_mock, notificacao_mock, enviar_mock, execucao_mock, _registrar):
        # Arrange
        cert = certificado(30)

        # Act
        self._rodar(certificado_mock, notificacao_mock, [cert])

        # Assert
        enviar_mock.assert_called_once_with(cert.usuario, cert, 30)
        notificacao_mock.objects.create.assert_called_once_with(certificado=cert, marco_dias=30)
        execucao = execucao_mock.objects.create.call_args.kwargs
        self.assertEqual((execucao["notificados"], execucao["sucesso"]), (1, True))

    def test_nao_deve_reenviar_alerta_quando_marco_ja_foi_notificado(
            self, certificado_mock, notificacao_mock, enviar_mock, execucao_mock, _registrar):
        # Act
        self._rodar(certificado_mock, notificacao_mock, [certificado(15)], ja_notificado=True)

        # Assert
        enviar_mock.assert_not_called()
        notificacao_mock.objects.create.assert_not_called()
        self.assertEqual(execucao_mock.objects.create.call_args.kwargs["ignorados"], 1)

    def test_nao_deve_notificar_certificado_vencido_nem_antes_do_primeiro_marco(
            self, certificado_mock, notificacao_mock, enviar_mock, execucao_mock, _registrar):
        # Arrange: vencido ontem (RN-12) e a um dia de chegar ao marco de 30
        certificados = [certificado(-1), certificado(31)]

        # Act
        self._rodar(certificado_mock, notificacao_mock, certificados)

        # Assert
        enviar_mock.assert_not_called()
        execucao = execucao_mock.objects.create.call_args.kwargs
        self.assertEqual((execucao["avaliados"], execucao["notificados"]), (2, 0))

    def test_deve_enviar_marco_pendente_quando_rotina_nao_rodou_no_dia_exato(
            self, certificado_mock, notificacao_mock, enviar_mock, execucao_mock, _registrar):
        # Arrange: a rotina não rodou no dia 30; hoje faltam 28 dias
        cert = certificado(28)

        # Act
        self._rodar(certificado_mock, notificacao_mock, [cert])

        # Assert: o aviso sai com os dias reais e fica registrado no marco de 30
        enviar_mock.assert_called_once_with(cert.usuario, cert, 28)
        notificacao_mock.objects.create.assert_called_once_with(certificado=cert, marco_dias=30)

    def test_deve_registrar_falha_quando_envio_do_email_lanca_excecao(
            self, certificado_mock, notificacao_mock, enviar_mock, execucao_mock, registrar_mock):
        # Arrange
        enviar_mock.side_effect = RuntimeError("Brevo indisponível")

        # Act
        self._rodar(certificado_mock, notificacao_mock, [certificado(7)])

        # Assert
        notificacao_mock.objects.create.assert_not_called()
        self.assertFalse(execucao_mock.objects.create.call_args.kwargs["sucesso"])
        nivel, evento, detalhe = registrar_mock.call_args.args
        self.assertEqual(nivel, LogSistema.Nivel.ERRO)
        self.assertEqual(evento, "Falha ao notificar vencimento")
        self.assertIn("Brevo indisponível", detalhe)


@tag("unitario")
class MarcoDevidoTest(SimpleTestCase):

    def test_deve_escolher_o_menor_marco_maior_ou_igual_aos_dias_restantes(self):
        # Arrange
        marcos = [30, 15, 7]

        # Act / Assert
        self.assertEqual(marco_devido(30, marcos), 30)
        self.assertEqual(marco_devido(28, marcos), 30)
        self.assertEqual(marco_devido(15, marcos), 15)
        self.assertEqual(marco_devido(10, marcos), 15)
        self.assertEqual(marco_devido(0, marcos), 7)

    def test_nao_deve_ter_marco_para_vencido_nem_antes_do_primeiro_marco(self):
        # Act / Assert
        self.assertIsNone(marco_devido(-1, [30, 15, 7]))
        self.assertIsNone(marco_devido(31, [30, 15, 7]))

    def test_primeiro_marco_deve_seguir_o_limite_de_alerta_configurado(self):
        # Arrange
        vigent = {**settings.VIGENT, "DIAS_ALERTA_VENCIMENTO": 20}

        # Act
        with self.settings(VIGENT=vigent):
            marcos = marcos_dias()

        # Assert
        self.assertEqual(marcos, [20, 15, 7])
