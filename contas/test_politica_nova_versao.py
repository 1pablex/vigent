"""Texto da nova versão da política de privacidade (docs/politica_privacidade/).

O texto não é publicado por migration nem por comando: o RH publica pela tela "Termo de
uso", porque a nova versão exige o aceite de todos. Estes testes garantem que o arquivo
entregue renderiza certo na mesma formatação da tela e cobre os temas da V2.
"""
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, tag

from contas.termos import formatar_termo

PASTA = Path(settings.BASE_DIR) / "docs" / "politica_privacidade"


@tag("unitario")
class TextoDaNovaPoliticaTest(SimpleTestCase):

    def setUp(self):
        self.texto = (PASTA / "texto.txt").read_text(encoding="utf-8")
        self.html = formatar_termo(self.texto)

    def test_e_texto_puro_e_vira_secoes_tabelas_e_listas(self):
        self.assertNotIn("<", self.texto)
        self.assertEqual(self.html.count("<h3>"), 13)
        self.assertEqual(self.html.count("<table>"), 2)
        self.assertGreaterEqual(self.html.count("<ul>"), 4)
        self.assertNotIn("|", self.html)   # nenhuma linha de tabela virou parágrafo

    def test_cobre_os_temas_da_v2(self):
        for tema in ("Exportar meus dados", "JSON", "aplicativo autenticador", "cifrada",
                     "mascarados", "Ver completo", "código aleatório", "trilha de auditoria",
                     "confirmar, com um código enviado para o novo endereço"):
            with self.subTest(tema=tema):
                self.assertIn(tema, self.texto)

    def test_nao_fixa_numero_de_versao_no_texto(self):
        # A tela já mostra "Versão X, publicada em ..."; número no texto ficaria
        # desatualizado (a 1.2 ainda dizia "Esta é a versão 1.1").
        self.assertNotRegex(self.texto, r"(?i)vers[aã]o \d")

    def test_sem_travessao(self):
        self.assertNotIn("\u2014", self.texto)

    def test_resumo_das_alteracoes_existe_e_e_curto(self):
        resumo = (PASTA / "resumo_alteracoes.txt").read_text(encoding="utf-8").strip()
        self.assertTrue(resumo)
        self.assertLess(len(resumo), 1000)
