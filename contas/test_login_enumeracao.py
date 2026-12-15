"""Login de conta desativada sem enumeração de contas (RN-16)."""
from django.test import TestCase
from django.urls import reverse

from auditoria.models import RegistroAcesso
from contas.models import Usuario

DESATIVADA = "Conta desativada. Procure o setor de RH."
GENERICA = "E-mail ou senha inválidos."


class LoginContaDesativadaTest(TestCase):

    def setUp(self):
        Usuario.objects.create_user(
            matricula="T001", email="ex@nortex.com.br", nome="Ex Colaborador", password="senha-correta-123",
            senha_provisoria=False, is_active=False)

    def entrar(self, email, senha):
        return self.client.post(reverse("contas:login"), {"email": email, "senha": senha})

    def test_senha_errada_em_conta_desativada_mostra_a_mensagem_generica(self):
        # Act
        resposta = self.entrar("ex@nortex.com.br", "senha-errada")

        # Assert: a resposta é a mesma de um e-mail que não existe
        self.assertContains(resposta, GENERICA)
        self.assertNotContains(resposta, DESATIVADA)
        self.assertEqual(RegistroAcesso.objects.get().resultado, "Negado")

    def test_resposta_igual_para_conta_desativada_e_email_inexistente_com_senha_errada(self):
        # Act
        desativada = self.entrar("ex@nortex.com.br", "senha-errada")
        inexistente = self.entrar("ninguem@nortex.com.br", "senha-errada")

        # Assert
        self.assertEqual(desativada.context["erro"], inexistente.context["erro"])

    def test_senha_certa_em_conta_desativada_mostra_o_aviso_especifico(self):
        # Act
        resposta = self.entrar("ex@nortex.com.br", "senha-correta-123")

        # Assert
        self.assertContains(resposta, DESATIVADA)
        self.assertFalse(resposta.wsgi_request.user.is_authenticated)
        self.assertEqual(RegistroAcesso.objects.get().resultado, "Conta desativada")
