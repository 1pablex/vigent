"""Validação do e-mail no cadastro e na edição (RN-17, RN-42), com validate_email do Django."""
from django.test import TestCase

from contas.models import Usuario
from contas.services import validar_colaborador

INVALIDO = "Endereço de correio eletrônico inválido."


def dados(email):
    return {"matricula": "NTX-2001", "nome": "Carlos Souza", "email": email, "cargo": "Analista"}


class ValidacaoEmailTest(TestCase):

    def test_deve_recusar_enderecos_que_a_checagem_antiga_aceitava(self):
        for email in ("ana@@nortex.com.br", "ana silva@nortex.com.br", "ana@nortex..com.br",
                      "@nortex.com.br", "ana@nortex.com.br<script>"):
            with self.subTest(email=email):
                # Act
                erro, _ = validar_colaborador(dados(email))

                # Assert
                self.assertEqual(erro, INVALIDO)

    def test_deve_normalizar_antes_de_validar(self):
        # Act: RN-17 - espaços nas pontas e maiúsculas não impedem o cadastro
        erro, valores = validar_colaborador(dados("  Carlos.Souza@Nortex.com.br "))

        # Assert
        self.assertIsNone(erro)
        self.assertEqual(valores["email"], "carlos.souza@nortex.com.br")

    def test_deve_manter_a_unicidade_com_o_endereco_normalizado(self):
        # Arrange: RN-42
        Usuario.objects.create_user(matricula="T001", email="carlos.souza@nortex.com.br", nome="Carlos Souza",
                                    password="senha-123")

        # Act
        erro, _ = validar_colaborador(dados("CARLOS.SOUZA@nortex.com.br"))

        # Assert
        self.assertEqual(erro, "Já existe conta com este endereço.")
