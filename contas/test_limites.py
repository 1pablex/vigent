"""Rate limit: cache compartilhado, resposta 429 na API e throttle do DRF padronizado."""
import json
from unittest.mock import patch

from django.conf import settings
from django.test import RequestFactory, TestCase
from django.urls import reverse
from rest_framework.throttling import UserRateThrottle

from auditoria.models import RegistroAcesso
from contas.limites import espera_por_limite, resposta_limite_excedido
from contas.models import Usuario

LIMITE = {"teste": {"por_ip": 2, "por_identificador": 1, "janela_min": 1}}


class CacheCompartilhadoTest(TestCase):

    def test_cache_padrao_e_o_banco(self):
        # Assert: os contadores valem para todos os workers e sobrevivem a reinícios
        self.assertEqual(settings.CACHES["default"]["BACKEND"],
                         "django.core.cache.backends.db.DatabaseCache")


class EsperaPorLimiteTest(TestCase):

    def setUp(self):
        configuracao = self.settings(VIGENT={**settings.VIGENT, "LIMITES_REQUISICAO": LIMITE})
        configuracao.enable()
        self.addCleanup(configuracao.disable)
        self.requisicao = RequestFactory().post("/", REMOTE_ADDR="203.0.113.5")

    def test_conta_por_identificador_e_por_ip_separadamente(self):
        # Act
        primeira = espera_por_limite("teste", self.requisicao, "ana@nortex.com.br")
        mesmo_id = espera_por_limite("teste", self.requisicao, "ana@nortex.com.br")
        outro_id = espera_por_limite("teste", self.requisicao, "bia@nortex.com.br")

        # Assert: o 2º pedido da Ana passa do limite por identificador; o da Bia passa do
        # limite por IP (3º pedido do mesmo IP)
        self.assertEqual(primeira, 0)
        self.assertGreater(mesmo_id, 0)
        self.assertGreater(outro_id, 0)

    def test_sem_identificador_conta_so_o_ip(self):
        # Act
        esperas = [espera_por_limite("teste", self.requisicao) for _ in range(3)]

        # Assert
        self.assertEqual(esperas[:2], [0, 0])
        self.assertGreater(esperas[2], 0)


class Resposta429ApiTest(TestCase):

    def test_rotas_da_api_recebem_json_padronizado(self):
        # Arrange
        requisicao = RequestFactory().get("/api/v1/indicadores/conformidade/")

        # Act
        resposta = resposta_limite_excedido(requisicao, 90)

        # Assert
        self.assertEqual(resposta.status_code, 429)
        self.assertEqual(resposta["Retry-After"], "90")
        corpo = json.loads(resposta.content)
        self.assertEqual(corpo["codigo"], "limite_excedido")
        self.assertEqual(corpo["tentar_novamente_em"], 90)
        self.assertIn("2 minutos", corpo["detail"])

    @patch.object(UserRateThrottle, "THROTTLE_RATES", {"user": "2/min"})
    def test_throttle_da_api_responde_no_mesmo_formato_e_registra(self):
        # Arrange
        rh = Usuario.objects.create_user(
            matricula="T001", email="rh@nortex.com.br", nome="Rita RH", password="senha-123",
            grupo=Usuario.Grupo.RH, senha_provisoria=False, aceite_termo_vigente=True)
        self.client.force_login(rh)
        url = reverse("api:conformidade")

        # Act
        respostas = [self.client.get(url) for _ in range(4)]

        # Assert
        self.assertEqual([r.status_code for r in respostas], [200, 200, 429, 429])
        self.assertEqual(respostas[2].json()["codigo"], "limite_excedido")
        self.assertIn("Retry-After", respostas[2])
        self.assertEqual(RegistroAcesso.objects.filter(evento="Rate limit: api").count(), 1)
