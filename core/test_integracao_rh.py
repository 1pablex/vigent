"""Testes de integração do painel do RH (RF-11, RF-14, RF-15, RN-29).

Views, services e banco de teste são reais. Só o envio de e-mail pelo Brevo é
substituído por mock, para nenhum teste chamar a API externa.
"""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from auditoria.models import ExecucaoRotina, LogSistema
from avaliacoes.models import Alternativa, AvaliacaoReacao, Prova, Questao
from contas.models import Departamento
from treinamentos.models import Aula, Curso, CursoDepartamento, ProgressoAula

Usuario = get_user_model()


class PainelRhIntegracaoTest(TestCase):

    def setUp(self):
        self.departamento = Departamento.objects.create(nome="Vendas")
        self.rh = Usuario.objects.create_user(
            matricula="T001", email="rh@nortex.com.br", nome="Rita RH", password="senha-123",
            grupo=Usuario.Grupo.RH, senha_provisoria=False, aceite_termo_vigente=True,
        )
        self.colaborador = Usuario.objects.create_user(
            matricula="T002", email="maria@nortex.com.br", nome="Maria Souza", password="senha-123",
            departamento=self.departamento, senha_provisoria=False, aceite_termo_vigente=True,
        )
        Usuario.objects.create_user(
            matricula="T003", email="joao@nortex.com.br", nome="João Lima", password="senha-123",
            departamento=self.departamento, senha_provisoria=False, aceite_termo_vigente=True,
        )
        self.curso = Curso.objects.create(nome="LGPD na Prática", categoria="Compliance")
        CursoDepartamento.objects.create(curso=self.curso, departamento=self.departamento)
        self.aula = Aula.objects.create(curso=self.curso, ordem=1, titulo="Introdução")
        questao = Questao.objects.create(prova=Prova.objects.create(curso=self.curso),
                                         ordem=1, enunciado="Q1?")
        Alternativa.objects.create(questao=questao, letra="A", texto="Certa", correta=True)

        self.client.force_login(self.rh)

    def test_colaborador_nao_acessa_painel_do_rh(self):
        # Arrange
        self.client.force_login(self.colaborador)

        # Act
        resposta = self.client.get(reverse("core:rh_colaboradores"))

        # Assert
        self.assertRedirects(resposta, reverse("treinamentos:inicio"))

    def test_deve_filtrar_colaboradores_pela_busca(self):
        # Act
        resposta = self.client.get(reverse("core:rh_colaboradores"), {"busca": "maria"})

        # Assert
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(list(resposta.context["colaboradores"]), [self.colaborador])
        self.assertContains(resposta, "Maria S.")   # nome mascarado na lista (LGPD)
        self.assertNotContains(resposta, "João L.")

    def criar_colaboradores(self, quantidade, departamento=None):
        for i in range(quantidade):
            Usuario.objects.create_user(
                matricula=f"EXTRA-{i}", email=f"extra{i}@nortex.com.br", nome=f"Extra {i:02d}",
                password="senha-123",
                departamento=departamento or self.departamento,
                senha_provisoria=False, aceite_termo_vigente=True)

    def test_lista_de_colaboradores_mostra_10_por_pagina(self):
        # Arrange: 3 do setUp + 9 = 12 usuários
        self.criar_colaboradores(9)

        # Act
        primeira = self.client.get(reverse("core:rh_colaboradores"))
        segunda = self.client.get(reverse("core:rh_colaboradores"), {"pagina": 2})

        # Assert
        self.assertEqual(len(primeira.context["colaboradores"]), 10)
        self.assertEqual(len(segunda.context["colaboradores"]), 2)
        self.assertContains(primeira, "Página 1 de 2")
        self.assertContains(primeira, "Próxima")

    def test_paginacao_mantem_busca_e_departamento(self):
        # Arrange
        self.criar_colaboradores(12)

        # Act
        resposta = self.client.get(reverse("core:rh_colaboradores"),
                                   {"busca": "extra", "departamento": self.departamento.id})

        # Assert
        self.assertContains(
            resposta, f"?busca=extra&departamento={self.departamento.id}&pagina=2")

    def test_pagina_invalida_mostra_a_primeira(self):
        # Act
        resposta = self.client.get(reverse("core:rh_colaboradores"), {"pagina": "abc"})

        # Assert
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.context["pagina"].number, 1)

    def test_deve_filtrar_auditoria_por_nivel(self):
        # Arrange
        LogSistema.objects.create(nivel=LogSistema.Nivel.WARN, evento="Evento de alerta")
        LogSistema.objects.create(nivel=LogSistema.Nivel.INFO, evento="Evento informativo")

        # Act
        resposta = self.client.get(reverse("core:rh_auditoria"), {"nivel": "WARN"})

        # Assert
        self.assertEqual(resposta.status_code, 200)
        self.assertContains(resposta, "Evento de alerta")
        self.assertNotContains(resposta, "Evento informativo")
        self.assertEqual(resposta.context["total_warn"], 1)

    def test_deve_calcular_conformidade_dos_colaboradores(self):
        # Act
        resposta = self.client.get(reverse("core:rh_conformidade"))

        # Assert: 2 colaboradores de Vendas, nenhum certificado emitido (RN-14)
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.context["kpis"],
                         {"em_dia": 0, "vencendo": 0, "vencido": 0, "pendente": 2})
        self.assertContains(resposta, "Maria Souza")

    def test_conformidade_mostra_10_por_pagina(self):
        # Arrange: 2 do setUp + 10 = 12 linhas (1 curso exigido por colaborador)
        self.criar_colaboradores(10)

        # Act
        primeira = self.client.get(reverse("core:rh_conformidade"))
        segunda = self.client.get(reverse("core:rh_conformidade"), {"pagina": 2})

        # Assert
        self.assertEqual(len(primeira.context["linhas"]), 10)
        self.assertEqual(len(segunda.context["linhas"]), 2)
        self.assertEqual(primeira.context["total_linhas"], 12)
        self.assertContains(primeira, "Página 1 de 2")
        # os KPIs continuam considerando todas as linhas, não só a página
        self.assertEqual(primeira.context["kpis"]["pendente"], 12)

    def test_paginacao_da_conformidade_mantem_busca_e_situacao(self):
        # Arrange
        self.criar_colaboradores(12)

        # Act
        resposta = self.client.get(reverse("core:rh_conformidade"),
                                   {"busca": "extra", "situacao": "PENDENTE"})

        # Assert
        self.assertContains(resposta, "?busca=extra&situacao=PENDENTE&pagina=2")

    def test_pagina_invalida_da_conformidade_mostra_a_primeira(self):
        # Act
        resposta = self.client.get(reverse("core:rh_conformidade"), {"pagina": "abc"})

        # Assert
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.context["pagina"].number, 1)

    def test_deve_executar_rotinas_de_vencimento_e_expurgo(self):
        # Act
        resposta = self.client.post(reverse("core:rh_conformidade"), {"rodar_rotina": "1"})

        # Assert
        self.assertRedirects(resposta, reverse("core:rh_conformidade"))
        self.assertTrue(ExecucaoRotina.objects.exists())

    @patch("avaliacoes.services.enviar_notificacao_reciclagem")
    def test_deve_reiniciar_treinamento_e_notificar_colaborador(self, enviar_notificacao):
        # Arrange
        ProgressoAula.objects.create(usuario=self.colaborador, aula=self.aula, concluida=True)
        AvaliacaoReacao.objects.create(usuario=self.colaborador, curso=self.curso,
                                       nota_didatica=8, nota_entendimento=8)

        # Act
        resposta = self.client.post(
            reverse("core:rh_reciclagem", args=[self.colaborador.id, self.curso.id]))

        # Assert (RF-11, RN-29: mesmo efeito da reciclagem por tentativas esgotadas)
        self.assertRedirects(resposta, reverse("core:rh_conformidade"))
        self.assertFalse(ProgressoAula.objects.filter(usuario=self.colaborador).exists())
        # RN-29/RN-30: a reação não some; fica arquivada, deixa de liberar a prova e segue no indicador
        self.assertFalse(AvaliacaoReacao.objects.filter(
            usuario=self.colaborador, arquivada=False).exists())
        self.assertTrue(AvaliacaoReacao.objects.filter(
            usuario=self.colaborador, arquivada=True).exists())
        enviar_notificacao.assert_called_once_with(self.colaborador, self.curso)
        self.assertTrue(LogSistema.objects.filter(
            evento="Reciclagem solicitada pelo RH", usuario=self.rh).exists())

    @patch("avaliacoes.services.enviar_notificacao_reciclagem")
    def test_reciclagem_via_get_nao_altera_dados(self, enviar_notificacao):
        # Arrange
        ProgressoAula.objects.create(usuario=self.colaborador, aula=self.aula, concluida=True)

        # Act
        resposta = self.client.get(
            reverse("core:rh_reciclagem", args=[self.colaborador.id, self.curso.id]))

        # Assert
        self.assertRedirects(resposta, reverse("core:rh_conformidade"))
        self.assertTrue(ProgressoAula.objects.filter(usuario=self.colaborador).exists())
        enviar_notificacao.assert_not_called()
