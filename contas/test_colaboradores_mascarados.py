"""LGPD: a lista de colaboradores do RH mostra nome e e-mail mascarados, e o
"Ver completo" de cada linha revela o cadastro e fica registrado na auditoria."""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, tag
from django.urls import reverse

from auditoria.models import LogSistema
from auditoria.services import abreviar_nome
from contas.models import TrocaEmailPendente
from contas.services import remover_colaborador

Usuario = get_user_model()
SENHA = "Senha-Forte-123"


@tag("unitario")
class AbreviarNomeTest(SimpleTestCase):

    def test_primeiro_nome_inteiro_e_os_demais_pela_inicial(self):
        self.assertEqual(abreviar_nome("Lucas Andrade"), "Lucas A.")
        self.assertEqual(abreviar_nome("Ana da Silva Souza"), "Ana S. S.")
        self.assertEqual(abreviar_nome("maria de souza e lima"), "maria S. L.")

    def test_nome_simples_ou_vazio(self):
        self.assertEqual(abreviar_nome("Lucas"), "Lucas")
        self.assertEqual(abreviar_nome("DESL-AB12CD34"), "DESL-AB12CD34")
        self.assertEqual(abreviar_nome(""), "")
        self.assertEqual(abreviar_nome(None), "")


class CenarioColaboradores(TestCase):

    def setUp(self):
        self.rh = Usuario.objects.create_user(
            matricula="R001", email="rita.rh@nortex.com.br", nome="Rita Ramos", password=SENHA,
            grupo=Usuario.Grupo.RH, senha_provisoria=False, aceite_termo_vigente=True)
        self.maria = Usuario.objects.create_user(
            matricula="T004", email="maria.souza@nortex.com.br", nome="Maria Souza",
            password=SENHA, cargo="Analista", senha_provisoria=False, aceite_termo_vigente=True)
        self.lista = reverse("core:rh_colaboradores")
        self.url = reverse("core:rh_colaborador_revelar", args=[self.maria.pk])

    def revelacoes(self):
        return LogSistema.objects.filter(evento="Dados revelados na lista de colaboradores")


class ListaMascaradaTest(CenarioColaboradores):

    def test_html_nao_tem_nome_nem_email_completos(self):
        self.client.force_login(self.rh)
        conteudo = self.client.get(self.lista).content.decode()

        self.assertNotIn("Maria Souza", conteudo)
        self.assertNotIn("maria.souza@nortex.com.br", conteudo)
        self.assertIn("Maria S.", conteudo)
        self.assertIn("ma***@no****.com.br", conteudo)
        self.assertIn("T004", conteudo)   # a matrícula continua visível

    def test_email_pendente_nao_aparece_na_lista(self):
        TrocaEmailPendente.objects.create(usuario=self.maria, novo_email="maria.nova@nortex.com.br")
        self.client.force_login(self.rh)
        resposta = self.client.get(self.lista)

        self.assertContains(resposta, "E-mail pendente de confirmação")
        self.assertNotContains(resposta, "maria.nova@nortex.com.br")

    def test_busca_pelo_nome_completo_continua_funcionando(self):
        self.client.force_login(self.rh)
        resposta = self.client.get(self.lista, {"busca": "maria.souza@nortex"})

        self.assertContains(resposta, "Maria S.")
        self.assertNotContains(resposta, "Rita R.")

    def test_cada_ativo_tem_o_ver_completo(self):
        self.client.force_login(self.rh)
        resposta = self.client.get(self.lista)

        self.assertContains(resposta, self.url)
        self.assertContains(resposta, "data-revelar", count=2)

    def test_ver_completo_e_o_botao_do_olho(self):
        self.client.force_login(self.rh)
        resposta = self.client.get(self.lista)

        self.assertContains(resposta, 'aria-label="Ver completo"', count=2)
        self.assertContains(resposta, 'data-olho="aberto"', count=2)
        self.assertContains(resposta, 'data-olho="fechado" hidden', count=2)
        self.assertNotContains(resposta, ">Ver completo</button>")

    def test_aviso_do_remover_fala_do_pseudonimo(self):
        self.client.force_login(self.rh)
        resposta = self.client.get(self.lista)

        self.assertContains(resposta, "código DESL-")
        self.assertNotContains(resposta, "colabT004")


class RevelarColaboradorTest(CenarioColaboradores):

    def test_rh_ve_o_cadastro_completo_e_a_revelacao_fica_registrada(self):
        self.client.force_login(self.rh)
        resposta = self.client.post(self.url)

        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(resposta.json(), {"campos": {
            "nome": "Maria Souza", "email": "maria.souza@nortex.com.br"}})
        self.assertEqual(resposta["Cache-Control"], "no-store")
        revelacao = self.revelacoes().get()
        self.assertEqual(revelacao.usuario, self.rh)
        self.assertEqual(revelacao.detalhe, "Revelado o cadastro da matrícula T004")

    def test_revela_o_email_pendente(self):
        TrocaEmailPendente.objects.create(usuario=self.maria, novo_email="maria.nova@nortex.com.br")
        self.client.force_login(self.rh)

        campos = self.client.post(self.url).json()["campos"]

        self.assertEqual(campos["email_pendente"], "Novo e-mail: maria.nova@nortex.com.br")

    def test_colaborador_nao_revela_nem_o_proprio_cadastro(self):
        self.client.force_login(self.maria)
        resposta = self.client.post(self.url)

        self.assertRedirects(resposta, reverse("treinamentos:inicio"), fetch_redirect_response=False)
        self.assertFalse(self.revelacoes().exists())

    def test_get_nao_revela(self):
        self.client.force_login(self.rh)
        self.assertRedirects(self.client.get(self.url), self.lista)
        self.assertFalse(self.revelacoes().exists())

    def test_colaborador_inexistente_da_404(self):
        self.client.force_login(self.rh)
        url = reverse("core:rh_colaborador_revelar", args=[999999])
        self.assertEqual(self.client.post(url).status_code, 404)
        self.assertFalse(self.revelacoes().exists())

    def test_desligado_nao_tem_os_dados_do_cofre_revelados(self):
        remover_colaborador(self.maria, self.rh)
        self.client.force_login(self.rh)

        conteudo = self.client.post(self.url).content.decode()

        self.assertNotIn("Maria", conteudo)
        self.assertNotIn("maria.souza", conteudo)
        self.assertIn("DESL-", conteudo)

    def test_rate_limit(self):
        limites = {**settings.VIGENT["LIMITES_REQUISICAO"],
                   "revelar_colaborador": {"por_ip": 10, "por_identificador": 2, "janela_min": 10}}
        self.client.force_login(self.rh)
        with self.settings(VIGENT={**settings.VIGENT, "LIMITES_REQUISICAO": limites}):
            codigos = [self.client.post(self.url).status_code for _ in range(3)]
        self.assertEqual(codigos, [200, 200, 429])
        self.assertEqual(self.revelacoes().count(), 2)
