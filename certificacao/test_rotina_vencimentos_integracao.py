"""Testes de integração da rotina de vencimentos, com o banco de teste real.

Só o envio do e-mail é substituído: a idempotência (RN-11) vem do NotificacaoEnviada.
"""
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from certificacao.models import Certificado, NotificacaoEnviada
from contas.models import Departamento
from treinamentos.models import Curso, CursoDepartamento

Usuario = get_user_model()
ENVIO = "certificacao.management.commands.verificar_vencimentos.enviar_alerta_vencimento"


class RotinaVencimentosIntegracaoTest(TestCase):

    def setUp(self):
        vendas = Departamento.objects.create(nome="Vendas")
        curso = Curso.objects.create(nome="LGPD na Prática")
        CursoDepartamento.objects.create(curso=curso, departamento=vendas)
        ana = Usuario.objects.create_user(
            matricula="T001", email="ana@nortex.com.br", nome="Ana Colaboradora", password="senha-123",
            departamento=vendas)
        hoje = timezone.localdate()
        self.certificado = Certificado.objects.create(
            usuario=ana, curso=curso, nota_prova=9, versao_curso=1,
            data_emissao=hoje - timedelta(days=337), data_validade=hoje + timedelta(days=28))

    def _rodar(self):
        call_command("verificar_vencimentos", stdout=StringIO())

    @patch(ENVIO)
    def test_rotina_parada_no_dia_30_e_retomada_no_dia_28_envia_o_aviso_de_30_uma_vez(self, enviar):
        # Act: retomada no dia 28 e mais duas execuções nos dias seguintes
        self._rodar()
        self._rodar()
        self._rodar()

        # Assert
        enviar.assert_called_once()
        self.assertEqual(list(NotificacaoEnviada.objects.values_list("marco_dias", flat=True)), [30])

    @patch(ENVIO)
    def test_deve_enviar_o_marco_seguinte_quando_o_certificado_entra_na_janela_dele(self, enviar):
        # Arrange: o aviso de 30 já saiu e agora faltam 14 dias
        self._rodar()
        self.certificado.data_validade = timezone.localdate() + timedelta(days=14)
        self.certificado.save()

        # Act
        self._rodar()

        # Assert: só o marco de 15 é novo; o de 30 não se repete
        self.assertEqual(enviar.call_count, 2)
        self.assertEqual(sorted(NotificacaoEnviada.objects.values_list("marco_dias", flat=True)),
                         [15, 30])
