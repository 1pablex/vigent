"""Comando carregar_dados_demonstracao: base grande de colaboradores para o dashboard."""
import shutil
import tempfile
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from auditoria.models import EmailEnviado
from contas.models import Departamento, Usuario
from core.correio import enviar_notificacao_reciclagem
from core.services import (
    conformidade_por_departamento,
    indice_conformidade,
    kpis_conformidade,
    matriz_conformidade,
    vencimentos_por_faixa,
)
from treinamentos.models import Curso

SEED = {"email__endswith": "@exemplo.invalid"}


def rodar(*args):
    call_command("carregar_dados_demonstracao", *args, stdout=StringIO())


class SeedDemonstracaoTest(TestCase):

    @classmethod
    def setUpClass(cls):
        # A carga de cursos grava capas e slides: ficam numa pasta temporária, não em media/.
        media = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, media, ignore_errors=True)
        configuracao = override_settings(DEBUG=True, MEDIA_ROOT=media)
        configuracao.enable()
        cls.addClassCleanup(configuracao.disable)
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        rodar()

    def test_cria_60_colaboradores_com_as_quatro_situacoes(self):
        self.assertEqual(Usuario.objects.filter(**SEED).count(), 60)
        kpis = kpis_conformidade(matriz_conformidade())
        for situacao in ("em_dia", "vencendo", "vencido", "pendente"):
            with self.subTest(situacao=situacao):
                self.assertGreater(kpis[situacao], 0)

    def test_departamentos_tem_perfis_diferentes(self):
        por_dep = {d["departamento"]: d["percentual"] for d in
                   conformidade_por_departamento(matriz_conformidade())}
        self.assertGreaterEqual(por_dep["Vendas"], 90)     # acima da meta
        self.assertLess(por_dep["Sala Limpa"], 50)         # crítico

    def test_preenche_as_tres_faixas_de_vencimento(self):
        faixas = vencimentos_por_faixa(matriz_conformidade())
        self.assertTrue(all(f["quantidade"] > 0 for f in faixas))

    def test_rodar_de_novo_recria_sem_duplicar_e_com_os_mesmos_numeros(self):
        antes = indice_conformidade(matriz_conformidade())
        rodar()
        self.assertEqual(Usuario.objects.filter(**SEED).count(), 60)
        self.assertEqual(indice_conformidade(matriz_conformidade()), antes)

    def test_limpar_remove_so_a_seed(self):
        rodar("--limpar")
        self.assertFalse(Usuario.objects.filter(**SEED).exists())
        self.assertTrue(Usuario.objects.filter(email="ricardo.lima@nortex.com.br").exists())
        # Departamentos e cursos são da carga de cursos, não da base de colaboradores.
        self.assertTrue(Departamento.objects.filter(nome__in=["Financeiro", "TI"]).exists())
        self.assertTrue(Curso.objects.filter(nome="Abertura de chamados").exists())


class ProtecoesDaSeedTest(TestCase):

    @override_settings(DEBUG=False)
    def test_nao_roda_sem_debug_para_proteger_producao(self):
        with self.assertRaisesMessage(CommandError, "DEBUG=True"):
            rodar()
        self.assertFalse(Usuario.objects.exists())

    @override_settings(DEBUG=False)
    def test_producao_so_roda_quando_pedido_explicitamente(self):
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        with override_settings(MEDIA_ROOT=media):
            rodar("--permitir-producao")
        self.assertEqual(Usuario.objects.filter(**SEED).count(), 60)
        # sem as contas @nortex.com.br, que têm senha pública e domínio real
        self.assertFalse(Usuario.objects.filter(email__endswith="@nortex.com.br").exists())

    def test_email_para_dominio_invalid_nao_sai_pelo_brevo(self):
        usuario = Usuario.objects.create_user(matricula="T001", email="teste@exemplo.invalid", nome="Teste")
        curso = Curso.objects.create(nome="LGPD", categoria="X")

        with patch("core.correio.Brevo") as brevo:
            enviar_notificacao_reciclagem(usuario, curso)

        brevo.assert_not_called()
        registro = EmailEnviado.objects.get()
        self.assertFalse(registro.entregue)
        self.assertIn(".invalid", registro.erro)
