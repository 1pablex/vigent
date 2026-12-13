"""Testes unitários das regras de negócio de core/services.py e certificacao/services.py.

Rodam em SimpleTestCase (sem banco): as dependências de persistência e de log
são substituídas por mocks, e os dados de entrada são objetos em memória.
"""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.test import SimpleTestCase, tag

from certificacao.services import emitir_certificado
from core.services import (
    conformidade_por_curso,
    conformidade_por_departamento,
    indice_conformidade,
    kpis_conformidade,
    vencimentos_por_faixa,
)
from treinamentos.models import Curso

HOJE = date(2026, 10, 9)


@tag("unitario")
@patch("certificacao.services.registrar")
@patch("certificacao.services.timezone.localdate", return_value=HOJE)
@patch("certificacao.services.Certificado")
@patch("certificacao.services.tem_reacao", return_value=True)
class EmitirCertificadoTest(SimpleTestCase):
    """RN-08 (reação + nota mínima) e RN-32 (versão do curso gravada no certificado)."""

    def setUp(self):
        self.usuario = MagicMock(name="usuario")
        self.curso = Curso(nome="NR-35 Trabalho em Altura", nota_minima=Decimal("7.0"),
                           validade_meses=12, versao=2)

    def _create_devolve_os_dados(self, certificado_mock):
        certificado_mock.objects.create.side_effect = lambda **dados: SimpleNamespace(**dados)

    def test_deve_emitir_certificado_com_versao_e_validade_quando_aprovado(
            self, _tem_reacao, certificado_mock, _hoje, registrar_mock):
        # Arrange
        self._create_devolve_os_dados(certificado_mock)

        # Act
        cert = emitir_certificado(self.usuario, self.curso, nota=9)

        # Assert
        certificado_mock.objects.create.assert_called_once_with(
            usuario=self.usuario, curso=self.curso, nota_prova=9, versao_curso=2,
            data_emissao=HOJE, data_validade=date(2027, 10, 9),
        )
        self.assertEqual(cert.data_validade, date(2027, 10, 9))
        registrar_mock.assert_called_once()

    def test_deve_lancar_excecao_quando_nao_ha_avaliacao_de_reacao(
            self, tem_reacao_mock, certificado_mock, _hoje, registrar_mock):
        # Arrange
        tem_reacao_mock.return_value = False

        # Act / Assert
        with self.assertRaisesMessage(ValueError, "exige avaliação de reação registrada"):
            emitir_certificado(self.usuario, self.curso, nota=10)
        certificado_mock.objects.create.assert_not_called()
        registrar_mock.assert_not_called()

    def test_deve_lancar_excecao_quando_nota_abaixo_da_minima(
            self, _tem_reacao, certificado_mock, _hoje, _registrar):
        # Act / Assert
        with self.assertRaisesMessage(ValueError, "Nota inferior à mínima exigida"):
            emitir_certificado(self.usuario, self.curso, nota=Decimal("6.9"))
        certificado_mock.objects.create.assert_not_called()

    def test_deve_emitir_certificado_quando_nota_igual_a_minima(
            self, _tem_reacao, certificado_mock, _hoje, _registrar):
        # Arrange
        self._create_devolve_os_dados(certificado_mock)

        # Act
        cert = emitir_certificado(self.usuario, self.curso, nota=Decimal("7.0"))

        # Assert
        self.assertEqual(cert.nota_prova, Decimal("7.0"))
        certificado_mock.objects.create.assert_called_once()


def linhas_do_departamento(nome, total, em_dia):
    """Monta linhas da matriz de conformidade (RF-14) em memória."""
    departamento = SimpleNamespace(nome=nome) if nome else None
    usuario = SimpleNamespace(departamento=departamento)
    return [{"usuario": usuario, "situacao": "EM DIA" if i < em_dia else "VENCIDO"}
            for i in range(total)]


@tag("unitario")
class ConformidadePorDepartamentoTest(SimpleTestCase):
    """RF-15/RN-38: índice (em dia + vencendo) por departamento, com faixa de cor do painel."""

    def test_deve_calcular_percentual_e_ordenar_do_pior_para_o_melhor(self):
        # Arrange
        linhas = (linhas_do_departamento("Vendas", total=4, em_dia=4)
                  + linhas_do_departamento("Operações", total=4, em_dia=1))

        # Act
        resultado = conformidade_por_departamento(linhas)

        # Assert
        self.assertEqual(resultado, [
            {"departamento": "Operações", "percentual": 25, "cor": "var(--red)",
             "total": 4, "conformes": 1},
            {"departamento": "Vendas", "percentual": 100, "cor": "var(--teal)",
             "total": 4, "conformes": 4},
        ])

    def test_deve_agrupar_colaborador_sem_departamento_em_grupo_proprio(self):
        # Arrange
        linhas = linhas_do_departamento(None, total=2, em_dia=1)

        # Act
        resultado = conformidade_por_departamento(linhas)

        # Assert
        self.assertEqual(len(resultado), 1)
        self.assertEqual(resultado[0]["departamento"], "Sem departamento")
        self.assertEqual(resultado[0]["percentual"], 50)

    def test_deve_trocar_a_cor_exatamente_nas_fronteiras_de_90_e_50_por_cento(self):
        # Arrange: (colaboradores em dia de 100, cor esperada)
        casos = [
            (90, "var(--teal)"),
            (89, "var(--amber)"),
            (50, "var(--amber)"),
            (49, "var(--red)"),
        ]
        for em_dia, cor in casos:
            with self.subTest(percentual=em_dia):
                linhas = linhas_do_departamento("Vendas", total=100, em_dia=em_dia)

                # Act
                resultado = conformidade_por_departamento(linhas)

                # Assert
                self.assertEqual(resultado[0]["percentual"], em_dia)
                self.assertEqual(resultado[0]["cor"], cor)

    def test_deve_retornar_lista_vazia_e_kpis_zerados_quando_nao_ha_linhas(self):
        # Act
        departamentos = conformidade_por_departamento([])
        kpis = kpis_conformidade([])

        # Assert
        self.assertEqual(departamentos, [])
        self.assertEqual(kpis, {"em_dia": 0, "vencendo": 0, "vencido": 0, "pendente": 0})


def linha(situacao, departamento="Vendas", curso="LGPD", dias=None):
    """Uma linha da matriz em memória; com `dias`, leva um certificado que vence nesse prazo."""
    cert = SimpleNamespace(dias_para_vencer=dias) if dias is not None else None
    return {"usuario": SimpleNamespace(departamento=SimpleNamespace(nome=departamento)),
            "curso": SimpleNamespace(nome=curso), "situacao": situacao, "certificado": cert}


@tag("unitario")
@patch("core.services.settings", VIGENT={"META_CONFORMIDADE": 90})
class IndiceConformidadeTest(SimpleTestCase):
    """RN-38: um par está conforme quando o certificado está em dia ou vencendo."""

    def test_deve_contar_vencendo_como_conforme(self, _settings):
        linhas = [linha("EM DIA"), linha("VENCENDO"), linha("VENCIDO"), linha("PENDENTE")]

        resultado = indice_conformidade(linhas)

        self.assertEqual(resultado["percentual"], 50)
        self.assertEqual(resultado["total"], 4)
        self.assertEqual(resultado["meta"], 90)

    def test_deve_retornar_zero_sem_linhas(self, _settings):
        self.assertEqual(indice_conformidade([])["percentual"], 0)

    def test_deve_ordenar_cursos_do_gargalo_para_o_melhor(self, _settings):
        linhas = ([linha("EM DIA", curso="LGPD")] * 2
                  + [linha("VENCIDO", curso="NR-35"), linha("VENCENDO", curso="NR-35")])

        resultado = conformidade_por_curso(linhas)

        self.assertEqual([(r["curso"], r["percentual"]) for r in resultado],
                         [("NR-35", 50), ("LGPD", 100)])


@tag("unitario")
class VencimentosPorFaixaTest(SimpleTestCase):
    """RN-39: faixas fechadas de 0-30, 31-60 e 61-90 dias; vencidos e pendentes ficam fora."""

    def test_deve_distribuir_certificados_nas_fronteiras_das_faixas(self):
        linhas = [linha("VENCENDO", dias=d) for d in (0, 30, 31, 60, 61, 90)]
        linhas += [linha("EM DIA", dias=91), linha("VENCIDO", dias=-1), linha("PENDENTE")]

        resultado = vencimentos_por_faixa(linhas)

        self.assertEqual([(f["de_dias"], f["ate_dias"], f["quantidade"]) for f in resultado],
                         [(0, 30, 2), (31, 60, 2), (61, 90, 2)])

    def test_faixas_devem_seguir_o_limite_de_alerta_configurado(self):
        # Arrange
        vigent = {**settings.VIGENT, "DIAS_ALERTA_VENCIMENTO": 20}
        linhas = [linha("VENCENDO", dias=d) for d in (20, 21, 60)]

        # Act
        with self.settings(VIGENT=vigent):
            resultado = vencimentos_por_faixa(linhas)

        # Assert
        self.assertEqual([(f["de_dias"], f["ate_dias"], f["quantidade"]) for f in resultado],
                         [(0, 20, 1), (21, 40, 1), (41, 60, 1)])
