"""LGPD na auditoria: máscaras, trilha pseudonimizada no desligamento, tela sem dados em
claro, "Ver completo" restrito ao RH e exportação dos dados pelo titular."""
import json
from datetime import date, timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, tag
from django.urls import reverse

from auditoria.models import EmailEnviado, LogSistema, RegistroAcesso
from auditoria.services import (
    mascarar_email,
    mascarar_ip,
    mascarar_nome,
    mascarar_texto,
    padrao_de_nomes,
    registrar,
    registrar_acesso,
    registrar_email,
)
from avaliacoes.models import AvaliacaoReacao, Prova, RespostaProva
from certificacao.models import Certificado
from contas.models import Reidentificacao
from contas.services import expurgar_reidentificacoes, remover_colaborador, validar_matricula
from treinamentos.models import Aula, Curso, Presenca, ProgressoAula

Usuario = get_user_model()
SENHA = "senha-123"


@tag("unitario")
class MascaramentoTest(SimpleTestCase):

    def test_nome(self):
        self.assertEqual(mascarar_nome("Lucas Andrade"), "Lu*** An*****")
        self.assertEqual(mascarar_nome("Ana da Silva"), "An* da Si***")
        self.assertEqual(mascarar_nome(""), "")

    def test_email(self):
        self.assertEqual(mascarar_email("lucas.andrade@nortex.com.br"), "lu***@no****.com.br")
        self.assertEqual(mascarar_email("x@ab"), "x***@ab")
        self.assertEqual(mascarar_email("sem-arroba"), "***")

    def test_ip_v4_e_v6(self):
        self.assertEqual(mascarar_ip("192.168.1.45"), "192.168.***.***")
        self.assertEqual(mascarar_ip("2001:db8:85a3::8a2e:370:7334"),
                         "2001:db8:***:***:***:***:***:***")
        self.assertEqual(mascarar_ip("nao-e-ip"), "***")
        self.assertEqual(mascarar_ip(None), "***")

    def test_texto_livre(self):
        nomes = padrao_de_nomes(["Lucas Andrade", "Ana"])
        texto = ("Matrícula T010 - Lucas Andrade · lucas.andrade@nortex.com.br entrou de "
                 "192.168.1.45 e 2001:db8::1 às 10:30:15; Ana aprovou. Analista ok.")

        mascarado = mascarar_texto(texto, nomes)

        self.assertEqual(mascarado, (
            "Matrícula T010 - Lu*** An***** · lu***@no****.com.br entrou de "
            "192.168.***.*** e 2001:db8:***:***:***:***:***:*** às 10:30:15; An* aprovou. "
            "Analista ok."))

    def test_texto_vazio_e_sem_nomes(self):
        self.assertEqual(mascarar_texto("", None), "")
        self.assertIsNone(padrao_de_nomes(["", "  "]))
        self.assertEqual(mascarar_texto("Maria entrou", None), "Maria entrou")


class CenarioLgpd(TestCase):

    def setUp(self):
        self.rh = Usuario.objects.create_user(
            matricula="R001", email="rita.rh@nortex.com.br", nome="Rita Ramos", password=SENHA,
            grupo=Usuario.Grupo.RH, senha_provisoria=False, aceite_termo_vigente=True)
        self.maria = Usuario.objects.create_user(
            matricula="T004", email="maria.souza@nortex.com.br", nome="Maria Souza",
            password=SENHA, cargo="Analista", senha_provisoria=False, aceite_termo_vigente=True)
        self.joao = Usuario.objects.create_user(
            matricula="T0041", email="joao.lima@nortex.com.br", nome="João Lima",
            password=SENHA, cargo="Gerente", senha_provisoria=False, aceite_termo_vigente=True)


class TrilhaPseudonimizadaTest(CenarioLgpd):
    """No desligamento, a trilha troca e-mail, nome, matrícula e cargo pelo pseudônimo."""

    def setUp(self):
        super().setUp()
        nivel = LogSistema.Nivel.INFO
        self.cadastro = registrar(nivel, "Colaborador cadastrado",
                                  "Matrícula T004 - Maria Souza · maria.souza@nortex.com.br · "
                                  "grupo COLABORADOR", self.rh)
        self.alteracao = registrar(nivel, "Colaborador alterado",
                                   "Matrícula T004 · Cargo: Estagiária → Analista", self.rh)
        self.acao_dela = registrar(nivel, "Prova realizada", "Nota 9,0 em 10/12/2026",
                                   self.maria, "10.0.0.9")
        self.de_outro = registrar(nivel, "Colaborador alterado",
                                  "Matrícula T0041 · Cargo: Gerente → Diretor · em 2026", self.rh)
        self.email_dela = registrar_email(
            "Primeiro acesso", "maria.souza@nortex.com.br", "Suas credenciais",
            "Olá, Maria.\n\nMatrícula: T004\nE-mail: maria.souza@nortex.com.br\n"
            "Senha provisória: ******", True)
        self.email_dele = registrar_email("Primeiro acesso", "joao.lima@nortex.com.br",
                                          "Suas credenciais", "Olá, João.\nMatrícula: T0041", True)
        registrar_acesso("maria.souza@nortex.com.br", "Tentativa de login", "Colaborador",
                         "10.0.0.9", "Negado")
        registrar_acesso("MARIA.SOUZA@nortex.com.br", "Tentativa de login", "-", "10.0.0.9",
                         "Negado")
        self.acesso_dele = registrar_acesso("joao.lima@nortex.com.br", "Login realizado",
                                            "Colaborador", "10.0.0.7", "Autorizado")

    def desligar(self):
        remover_colaborador(self.maria, self.rh)
        self.maria.refresh_from_db()
        return self.maria.matricula

    def test_logs_trocam_dados_originais_pelo_pseudonimo(self):
        pseudonimo = self.desligar()
        self.cadastro.refresh_from_db()
        self.alteracao.refresh_from_db()

        self.assertEqual(self.cadastro.detalhe,
                         f"Matrícula {pseudonimo} - {pseudonimo} · "
                         f"{pseudonimo.lower()}@pseudonimizado.invalid · grupo COLABORADOR")
        self.assertEqual(self.alteracao.detalhe, f"Matrícula {pseudonimo} · Cargo: (removido)")
        self.assertEqual(self.cadastro.evento, "Colaborador cadastrado")   # o resto fica

    def test_nada_da_trilha_mantem_os_dados_originais(self):
        self.desligar()
        textos = [*LogSistema.objects.values_list("detalhe", flat=True),
                  *EmailEnviado.objects.values_list("corpo", flat=True),
                  *EmailEnviado.objects.values_list("destinatario", flat=True),
                  *RegistroAcesso.objects.values_list("identificacao", flat=True)]
        for texto in textos:
            with self.subTest(texto=texto):
                self.assertNotIn("Maria", texto)
                self.assertNotIn("maria.souza", texto.lower())
                self.assertNotRegex(texto, r"T004(?![\w-])")
                self.assertNotIn("Estagiária", texto)

    def test_email_e_acesso_do_desligado_ficam_com_o_pseudonimo(self):
        pseudonimo = self.desligar()
        email_pseudonimo = f"{pseudonimo.lower()}@pseudonimizado.invalid"
        self.email_dela.refresh_from_db()

        self.assertEqual(self.email_dela.destinatario, email_pseudonimo)
        self.assertIn(f"Olá, {pseudonimo}.", self.email_dela.corpo)
        self.assertIn(f"Matrícula: {pseudonimo}", self.email_dela.corpo)
        self.assertIn("Senha provisória: ******", self.email_dela.corpo)
        self.assertEqual(RegistroAcesso.objects.filter(identificacao=email_pseudonimo).count(), 2)

    def test_registros_de_outras_pessoas_nao_mudam(self):
        self.desligar()
        for registro, campo, valor in (
                (self.de_outro, "detalhe", "Matrícula T0041 · Cargo: Gerente → Diretor · em 2026"),
                (self.email_dele, "corpo", "Olá, João.\nMatrícula: T0041"),
                (self.acesso_dele, "identificacao", "joao.lima@nortex.com.br")):
            registro.refresh_from_db()
            self.assertEqual(getattr(registro, campo), valor)

    def test_acao_do_desligado_continua_ligada_a_ele(self):
        self.desligar()
        self.acao_dela.refresh_from_db()
        self.assertEqual(self.acao_dela.usuario, self.maria)
        self.assertEqual(self.acao_dela.detalhe, "Nota 9,0 em 10/12/2026")   # data intacta

    def test_matricula_e_cargo_saem_do_cadastro_e_ficam_no_cofre(self):
        pseudonimo = self.desligar()
        cofre = Reidentificacao.objects.get(usuario=self.maria)

        self.assertRegex(pseudonimo, r"^DESL-[0-9A-F]{8}$")
        self.assertEqual(self.maria.cargo, "")
        self.assertEqual((cofre.matricula, cofre.cargo_original, cofre.pseudonimo),
                         ("T004", "Analista", pseudonimo))
        self.assertFalse(Usuario.objects.filter(matricula="T004").exists())

    def test_trilha_e_desligamento_estao_na_mesma_transacao(self):
        with patch("contas.services.pseudonimizar_trilha", side_effect=RuntimeError("falhou")):
            with self.assertRaises(RuntimeError):
                remover_colaborador(self.maria, self.rh)

        self.maria.refresh_from_db()
        self.assertTrue(self.maria.is_active)
        self.assertEqual(self.maria.matricula, "T004")
        self.assertFalse(Reidentificacao.objects.filter(usuario=self.maria).exists())

    def test_matricula_original_fica_reservada_so_enquanto_estiver_no_cofre(self):
        self.desligar()
        erro, _ = validar_matricula("T004")
        self.assertIn("pertence a um colaborador desligado", erro)

        cofre = Reidentificacao.objects.get(usuario=self.maria)
        expurgar_reidentificacoes(hoje=cofre.data_exclusao)

        self.assertEqual(validar_matricula("T004"), (None, "T004"))


class TelaDeAuditoriaMascaradaTest(CenarioLgpd):

    def setUp(self):
        super().setUp()
        self.log = registrar(LogSistema.Nivel.INFO, "Colaborador cadastrado",
                             "Matrícula T004 - Maria Souza · maria.souza@nortex.com.br",
                             self.rh, "192.168.1.45")
        registrar_email("Primeiro acesso", "maria.souza@nortex.com.br",
                        "Credenciais de Maria Souza", "corpo", False,
                        erro="Recusado para maria.souza@nortex.com.br")
        registrar_acesso("maria.souza@nortex.com.br", "Tentativa de login", "Colaborador",
                         "2001:db8::77", "Negado")
        self.client.force_login(self.rh)

    def test_html_nao_tem_nome_email_nem_ip_em_claro(self):
        html = self.client.get(reverse("core:rh_auditoria")).content.decode()

        for valor in ("Maria Souza", "maria.souza@nortex.com.br", "192.168.1.45", "2001:db8::77"):
            with self.subTest(valor=valor):
                self.assertNotIn(valor, html)
        self.assertIn("Ma*** So***", html)
        self.assertIn("ma***@no****.com.br", html)
        self.assertIn("192.168.***.***", html)
        self.assertIn("2001:db8:***", html)

    def test_matricula_continua_visivel_para_a_rastreabilidade(self):
        resposta = self.client.get(reverse("core:rh_auditoria"))
        self.assertContains(resposta, "Matrícula T004")
        self.assertContains(resposta, "R001")   # quem fez a ação

    def test_cada_linha_tem_o_ver_completo(self):
        resposta = self.client.get(reverse("core:rh_auditoria"))
        self.assertContains(resposta, reverse("core:rh_auditoria_revelar", args=["log", self.log.pk]))
        self.assertContains(resposta, "data-revelar", count=3)
        self.assertContains(resposta, 'aria-label="Ver completo"', count=3)   # botão do olho


class RevelarRegistroTest(CenarioLgpd):

    def setUp(self):
        super().setUp()
        self.log = registrar(LogSistema.Nivel.INFO, "Colaborador cadastrado",
                             "Matrícula T004 - Maria Souza · maria.souza@nortex.com.br",
                             self.rh, "192.168.1.45")
        self.url = reverse("core:rh_auditoria_revelar", args=["log", self.log.pk])

    def revelacoes(self):
        return LogSistema.objects.filter(evento="Dados revelados na auditoria")

    def test_rh_ve_o_registro_completo_e_a_revelacao_fica_registrada(self):
        self.client.force_login(self.rh)
        resposta = self.client.post(self.url)

        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.json(), {"campos": {
            "detalhe": "Matrícula T004 - Maria Souza · maria.souza@nortex.com.br",
            "ip": "192.168.1.45"}})
        self.assertEqual(resposta["Cache-Control"], "no-store")
        revelacao = self.revelacoes().get()
        self.assertEqual(revelacao.usuario, self.rh)
        self.assertEqual(revelacao.detalhe, f"Revelado o log do sistema #{self.log.pk}")

    def test_email_e_acesso_tambem_sao_revelados(self):
        email = registrar_email("Primeiro acesso", "maria.souza@nortex.com.br", "Assunto",
                                "corpo", True)
        acesso = registrar_acesso("maria.souza@nortex.com.br", "Login", "-", "10.0.0.9", "Negado")
        self.client.force_login(self.rh)

        de_email = self.client.post(reverse("core:rh_auditoria_revelar", args=["email", email.pk]))
        de_acesso = self.client.post(reverse("core:rh_auditoria_revelar", args=["acesso", acesso.pk]))

        self.assertEqual(de_email.json()["campos"]["destinatario"], "maria.souza@nortex.com.br")
        self.assertEqual(de_acesso.json()["campos"], {"identificacao": "maria.souza@nortex.com.br",
                                                      "ip": "10.0.0.9"})

    def test_colaborador_nao_revela_nem_o_proprio_registro(self):
        self.client.force_login(self.maria)
        resposta = self.client.post(self.url)

        self.assertRedirects(resposta, reverse("treinamentos:inicio"), fetch_redirect_response=False)
        self.assertFalse(self.revelacoes().exists())

    def test_get_nao_revela(self):
        self.client.force_login(self.rh)
        self.assertRedirects(self.client.get(self.url), reverse("core:rh_auditoria"))
        self.assertFalse(self.revelacoes().exists())

    def test_tipo_ou_registro_inexistente_da_404(self):
        self.client.force_login(self.rh)
        for tipo, registro_id in (("usuario", self.maria.pk), ("log", 999999),
                                  ("cofre", self.log.pk)):
            with self.subTest(tipo=tipo):
                url = reverse("core:rh_auditoria_revelar", args=[tipo, registro_id])
                self.assertEqual(self.client.post(url).status_code, 404)
        self.assertFalse(self.revelacoes().exists())

    def test_desligado_nao_tem_os_dados_do_cofre_revelados(self):
        remover_colaborador(self.maria, self.rh)
        self.client.force_login(self.rh)

        conteudo = self.client.post(self.url).content.decode()

        self.assertNotIn("Maria", conteudo)
        self.assertNotIn("maria.souza", conteudo)
        self.assertNotIn("T004", conteudo)
        self.assertIn("DESL-", conteudo)

    def test_rate_limit(self):
        limites = {**settings.VIGENT["LIMITES_REQUISICAO"],
                   "revelar_auditoria": {"por_ip": 10, "por_identificador": 2, "janela_min": 10}}
        self.client.force_login(self.rh)
        with self.settings(VIGENT={**settings.VIGENT, "LIMITES_REQUISICAO": limites}):
            codigos = [self.client.post(self.url).status_code for _ in range(3)]
        self.assertEqual(codigos, [200, 200, 429])
        self.assertEqual(self.revelacoes().count(), 2)


class ExportarMeusDadosTest(CenarioLgpd):

    def setUp(self):
        super().setUp()
        self.curso = Curso.objects.create(nome="LGPD na Prática", categoria="Compliance")
        aula = Aula.objects.create(curso=self.curso, ordem=1, titulo="Introdução")
        prova = Prova.objects.create(curso=self.curso)
        for usuario, nota in ((self.maria, 9), (self.joao, 6)):
            Presenca.objects.create(usuario=usuario, curso=self.curso)
            ProgressoAula.objects.create(usuario=usuario, aula=aula, slides_vistos=[1, 2],
                                         concluida=True)
            AvaliacaoReacao.objects.create(usuario=usuario, curso=self.curso, nota_didatica=8,
                                           nota_entendimento=9, comentario=f"Comentário {nota}")
            RespostaProva.objects.create(usuario=usuario, prova=prova, numero_tentativa=1,
                                         nota_obtida=nota)
        Certificado.objects.create(usuario=self.maria, curso=self.curso, nota_prova=9,
                                   versao_curso=1, data_emissao=date(2026, 12, 1),
                                   data_validade=date(2026, 12, 1) + timedelta(days=365))
        self.url = reverse("contas:exportar_dados")

    def exportar(self, **dados):
        self.client.force_login(self.maria)
        return self.client.post(self.url, dados)

    def test_url_nao_tem_id(self):
        self.assertEqual(self.url, "/conta/meus-dados/exportar/")

    def test_baixa_json_com_os_dados_do_titular(self):
        resposta = self.exportar()

        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta["Content-Type"], "application/json; charset=utf-8")
        self.assertRegex(resposta["Content-Disposition"],
                         r'^attachment; filename="vigent-meus-dados-\d{8}\.json"$')
        dados = json.loads(resposta.content)
        self.assertEqual(dados["cadastro"]["matricula"], "T004")
        self.assertEqual(dados["cadastro"]["email"], "maria.souza@nortex.com.br")
        self.assertEqual(dados["cadastro"]["cargo"], "Analista")
        self.assertEqual(len(dados["aceites_politica_privacidade"]), 1)
        self.assertEqual(set(dados["aceites_politica_privacidade"][0]), {"versao", "data_hora", "ip"})
        self.assertEqual(dados["presencas"][0]["curso"], "LGPD na Prática")
        self.assertEqual(dados["progresso_aulas"][0]["slides_vistos"], 2)
        self.assertEqual(dados["avaliacoes_reacao"][0]["comentario"], "Comentário 9")
        self.assertEqual(dados["provas"][0]["nota"], "9.0")
        self.assertEqual(dados["certificados"][0], {
            "curso": "LGPD na Prática", "nota": "9.0", "versao_curso": 1,
            "emissao": "2026-12-01", "validade": "2027-12-01",
            "situacao": dados["certificados"][0]["situacao"]})

    def test_so_traz_dados_do_proprio_titular(self):
        # IDOR: um id de outra pessoa no POST é ignorado; vale só request.user
        conteudo = self.exportar(usuario_id=self.joao.pk, matricula="T0041").content.decode()

        self.assertNotIn("joao.lima", conteudo)
        self.assertNotIn("Comentário 6", conteudo)
        self.assertNotIn("T0041", conteudo)

    def test_nao_exporta_segredos_de_seguranca(self):
        conteudo = self.exportar().content.decode()
        self.maria.refresh_from_db()
        self.assertNotIn(self.maria.password, conteudo)
        for chave in ("password", "senha", "sessao", "segredo", "codigo"):
            self.assertNotIn(f'"{chave}', conteudo)

    def test_exportacao_fica_registrada(self):
        self.exportar()
        log = LogSistema.objects.get(evento="Dados pessoais exportados")
        self.assertEqual(log.usuario, self.maria)

    def test_get_volta_para_meus_dados_sem_exportar(self):
        self.client.force_login(self.maria)
        self.assertRedirects(self.client.get(self.url), reverse("contas:meus_dados"))
        self.assertFalse(LogSistema.objects.filter(evento="Dados pessoais exportados").exists())

    def test_botao_em_meus_dados(self):
        self.client.force_login(self.maria)
        resposta = self.client.get(reverse("contas:meus_dados"))
        self.assertContains(resposta, f'action="{self.url}"')

    def test_rate_limit(self):
        limites = {**settings.VIGENT["LIMITES_REQUISICAO"],
                   "exportar_dados": {"por_ip": 10, "por_identificador": 2, "janela_min": 60}}
        self.client.force_login(self.maria)
        with self.settings(VIGENT={**settings.VIGENT, "LIMITES_REQUISICAO": limites}):
            codigos = [self.client.post(self.url).status_code for _ in range(3)]
        self.assertEqual(codigos, [200, 200, 429])


class MigrationDosDesligadosAntigosTest(CenarioLgpd):
    """0013: desligado de antes da Fase 8 (colab<matrícula>) ganha pseudônimo aleatório."""

    def desligar_no_formato_antigo(self, usuario, manter_cofre=True):
        registrar(LogSistema.Nivel.INFO, "Colaborador cadastrado",
                  f"Matrícula {usuario.matricula} - {usuario.nome} · {usuario.email}", self.rh)
        registrar_email("Primeiro acesso", usuario.email, "Credenciais",
                        f"Olá, {usuario.get_short_name()}.\nMatrícula: {usuario.matricula}", True)
        antigo = f"colab{usuario.matricula}"
        if manter_cofre:
            Reidentificacao.objects.create(
                usuario=usuario, matricula=usuario.matricula, pseudonimo=antigo,
                nome_original=usuario.nome, email_original=usuario.email,
                cargo_original=usuario.cargo, registrado_por=self.rh,
                data_exclusao=date.today() + timedelta(days=90))
        registrar(LogSistema.Nivel.WARN, "Colaborador removido",
                  f"Matrícula {usuario.matricula} desligada - dados substituídos por {antigo}",
                  self.rh)
        Usuario.objects.filter(pk=usuario.pk).update(
            nome=antigo, email=f"{antigo.lower()}@pseudonimizado.invalid", cargo="",
            is_active=False, pseudonimizado=True)

    def migrar(self):
        from importlib import import_module

        from django.apps import apps
        import_module("contas.migrations.0013_pseudonimo_aleatorio_dos_desligados").repseudonimizar(
            apps, None)

    def test_desligado_com_cofre_some_da_trilha(self):
        self.desligar_no_formato_antigo(self.maria)

        self.migrar()

        self.maria.refresh_from_db()
        pseudonimo = self.maria.matricula
        self.assertRegex(pseudonimo, r"^DESL-[0-9A-F]{8}$")
        self.assertEqual(self.maria.nome, pseudonimo)
        self.assertEqual(Reidentificacao.objects.get(usuario=self.maria).pseudonimo, pseudonimo)
        textos = [*LogSistema.objects.values_list("detalhe", flat=True),
                  *EmailEnviado.objects.values_list("corpo", flat=True),
                  *EmailEnviado.objects.values_list("destinatario", flat=True)]
        for texto in textos:
            with self.subTest(texto=texto):
                self.assertNotIn("Maria", texto)
                self.assertNotIn("maria.souza", texto)
                self.assertNotIn("colabT004", texto)
                self.assertNotRegex(texto, r"T004(?![\w-])")
        self.assertTrue(LogSistema.objects.filter(evento="Desligado com novo pseudônimo").exists())

    def test_desligado_ja_expurgado_perde_ao_menos_matricula_e_pseudonimo_antigo(self):
        self.desligar_no_formato_antigo(self.maria, manter_cofre=False)

        self.migrar()

        removido = LogSistema.objects.get(evento="Colaborador removido").detalhe
        self.assertNotIn("T004", removido)
        self.assertNotIn("colabT004", removido)

    def test_desligado_no_formato_novo_e_ativos_nao_mudam(self):
        remover_colaborador(self.maria, self.rh)
        self.maria.refresh_from_db()
        antes = self.maria.matricula

        self.migrar()

        self.maria.refresh_from_db()
        self.joao.refresh_from_db()
        self.assertEqual(self.maria.matricula, antes)
        self.assertEqual((self.joao.matricula, self.joao.nome), ("T0041", "João Lima"))
