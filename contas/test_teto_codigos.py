"""Teto de e-mails de código (2FA e redefinição) por usuário, para proteger a cota do Brevo.

Padrão: 5 códigos por hora e 10 por 24 horas, além do intervalo de 5 minutos (RN-25).
O envio pelo Brevo é substituído por mock; o histórico é a tabela de códigos.
"""
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from auditoria.models import LogSistema, RegistroAcesso
from contas.models import CodigoVerificacao, Usuario
from contas.services import espera_por_teto, gerar_codigo_verificacao

SENHA = "senha-correta-123"


class TetoDeCodigosTest(TestCase):

    def setUp(self):
        self.enviar_codigo = patch("contas.services.enviar_codigo_verificacao").start()
        self.enviar_redefinicao = patch("contas.services.enviar_codigo_redefinicao").start()
        self.addCleanup(patch.stopall)
        self.usuario = Usuario.objects.create_user(
            matricula="T001", email="ana@nortex.com.br", nome="Ana Colaboradora", password=SENHA,
            senha_provisoria=False, aceite_termo_vigente=True)

    def gerar_codigos(self, quantidade, ha):
        """Cria `quantidade` códigos com data de geração `ha` atrás."""
        for _ in range(quantidade):
            registro, _ = gerar_codigo_verificacao(self.usuario)
            CodigoVerificacao.objects.filter(pk=registro.pk).update(
                data_geracao=timezone.now() - ha)

    def entrar(self):
        return self.client.post(reverse("contas:login"),
                                {"email": "ana@nortex.com.br", "senha": SENHA})

    # --- regra ---
    def test_abaixo_do_teto_nao_ha_espera(self):
        # Arrange
        self.gerar_codigos(4, ha=timedelta(minutes=10))

        # Act / Assert
        self.assertEqual(espera_por_teto(self.usuario), 0)

    def test_teto_por_hora_libera_quando_o_mais_antigo_sai_da_janela(self):
        # Arrange: 5 códigos, o mais antigo há 40 minutos
        self.gerar_codigos(1, ha=timedelta(minutes=40))
        self.gerar_codigos(4, ha=timedelta(minutes=5))

        # Act / Assert: faltam cerca de 20 minutos
        self.assertIn(espera_por_teto(self.usuario), (20, 21))

    def test_teto_por_dia_vale_mesmo_com_a_ultima_hora_livre(self):
        # Arrange: 10 códigos nas últimas 24 horas, nenhum na última hora
        self.gerar_codigos(10, ha=timedelta(hours=3))

        # Act
        espera = espera_por_teto(self.usuario)

        # Assert: só libera quando esses saírem da janela de 24 horas
        self.assertGreater(espera, 20 * 60)

    def test_codigos_com_mais_de_24_horas_nao_contam(self):
        # Arrange
        self.gerar_codigos(10, ha=timedelta(hours=25))

        # Act / Assert
        self.assertEqual(espera_por_teto(self.usuario), 0)

    # --- telas ---
    def test_login_no_teto_nao_envia_codigo_e_explica_o_bloqueio(self):
        # Arrange
        self.gerar_codigos(5, ha=timedelta(minutes=10))

        # Act
        resposta = self.entrar()

        # Assert
        self.assertContains(resposta, "Limite de códigos de verificação atingido")
        self.enviar_codigo.assert_not_called()
        self.assertEqual(CodigoVerificacao.objects.filter(usuario=self.usuario).count(), 5)
        self.assertNotIn("pre_2fa_usuario_id", self.client.session)
        self.assertTrue(LogSistema.objects.filter(evento="Teto de códigos atingido").exists())
        self.assertEqual(RegistroAcesso.objects.get(evento="Teto de códigos de verificação").resultado,
                         "Bloqueado temporariamente")

    def test_login_abaixo_do_teto_continua_enviando(self):
        # Arrange
        self.gerar_codigos(4, ha=timedelta(minutes=10))

        # Act
        resposta = self.entrar()

        # Assert
        self.assertRedirects(resposta, reverse("contas:verificar_codigo"))
        self.enviar_codigo.assert_called_once()

    def test_reenvio_no_teto_nao_envia_e_mostra_o_bloqueio(self):
        # Arrange: login com 4 códigos anteriores (o 5º é o do login)
        self.gerar_codigos(4, ha=timedelta(minutes=10))
        self.entrar()
        CodigoVerificacao.objects.update(data_geracao=timezone.now() - timedelta(minutes=6))
        self.enviar_codigo.reset_mock()

        # Act: o intervalo de 5 minutos já passou, mas o teto de 5 por hora não
        resposta = self.client.post(reverse("contas:verificar_codigo"), {"reenviar": "1"})

        # Assert
        self.assertContains(resposta, "Limite de códigos de verificação atingido")
        self.enviar_codigo.assert_not_called()

    def test_esqueci_senha_no_teto_responde_igual_e_nao_envia(self):
        # Arrange
        self.gerar_codigos(5, ha=timedelta(minutes=10))

        # Act
        resposta = self.client.post(reverse("contas:esqueci_senha"),
                                    {"email": "ana@nortex.com.br"}, follow=True)

        # Assert: RN-27, a resposta não revela nada; só o registro mostra o bloqueio
        self.assertContains(resposta, "Se o e-mail informado estiver cadastrado")
        self.enviar_redefinicao.assert_not_called()
        self.assertTrue(LogSistema.objects.filter(evento="Teto de códigos atingido").exists())
