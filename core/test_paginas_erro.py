"""Páginas de erro próprias (403, 404 e 500): layout do Vigent, sem detalhes técnicos."""
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, TestCase, override_settings
from django.views import defaults

TECNICOS = ("Traceback", "Exception", "settings.py", "DEBUG", "urlpatterns")


@override_settings(DEBUG=False)
class PaginasDeErroTest(TestCase):

    def conferir_pagina_do_vigent(self, resposta, status, titulo):
        conteudo = resposta.content.decode()
        self.assertEqual(resposta.status_code, status)
        self.assertIn("VIGENT", conteudo)
        self.assertIn(titulo, conteudo)
        for termo in TECNICOS:
            self.assertNotIn(termo, conteudo)

    def test_404_usa_a_pagina_propria(self):
        # Act
        resposta = self.client.get("/rota-que-nao-existe/")

        # Assert
        self.conferir_pagina_do_vigent(resposta, 404, "Página não encontrada")
        self.assertNotIn("rota-que-nao-existe", resposta.content.decode())

    def test_403_usa_a_pagina_propria(self):
        # Arrange
        requisicao = RequestFactory().get("/")

        # Act
        resposta = defaults.permission_denied(requisicao, PermissionDenied("detalhe interno"))

        # Assert
        self.conferir_pagina_do_vigent(resposta, 403, "Acesso negado")
        self.assertNotIn("detalhe interno", resposta.content.decode())

    def test_500_usa_a_pagina_propria(self):
        # Act
        resposta = defaults.server_error(RequestFactory().get("/"))

        # Assert
        self.conferir_pagina_do_vigent(resposta, 500, "Algo deu errado")
