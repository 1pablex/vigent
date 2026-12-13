"""Dashboard resiliente: a falha de um indicador não derruba os demais."""
from django.conf import settings
from django.test import SimpleTestCase, tag

ARQUIVO = settings.BASE_DIR / "static" / "js" / "dashboard.js"


@tag("unitario")
class DashboardResilienteTest(SimpleTestCase):

    def test_indicadores_sao_buscados_com_allsettled(self):
        # Arrange
        codigo = ARQUIVO.read_text(encoding="utf-8")

        # Assert: Promise.all rejeitaria tudo na primeira falha
        self.assertIn("Promise.allSettled(", codigo)
        self.assertNotIn("Promise.all(", codigo)
