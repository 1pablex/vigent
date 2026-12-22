"""Testes de segurança dos endpoints do Vigent.

Cobrem autenticação, controle de acesso por perfil (RH x colaborador), acesso a
objetos de terceiros (IDOR), CSRF, ações destrutivas via GET, XSS, upload,
redirecionamento aberto, busca com injeção e cabeçalhos de segurança.

Os testes comentados com "Corrigido:" nasceram como @expectedFailure, documentando
uma vulnerabilidade conhecida, e passaram a valer quando a correção entrou.
"""
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import URLPattern, URLResolver, get_resolver, reverse
from django.utils import timezone

from auditoria.models import LogSistema, RegistroAcesso
from avaliacoes.models import Alternativa, AvaliacaoReacao, Prova, Questao
from certificacao.models import Certificado
from contas.models import (
    AutenticadorTOTP,
    CodigoVerificacao,
    Departamento,
    TermoUso,
    TrocaEmailPendente,
)
from treinamentos.models import Aula, Curso, CursoDepartamento, Presenca, ProgressoAula, SlideAula

Usuario = get_user_model()

PUBLICAS = {
    "contas:login", "contas:logout", "contas:esqueci_senha", "contas:redefinir_senha",
    "contas:verificar_codigo", "contas:politica_privacidade", "contas:reenviar_senha_provisoria",
    "admin_login",   # só redireciona para o login do Vigent (com 2FA)
}

# rota -> quantidade de argumentos inteiros
PROTEGIDAS = {
    "core:inicio": 0, "core:rh_colaboradores": 0, "core:rh_remover": 1, "core:rh_reenviar_senha": 1,
    "core:rh_auditoria": 0, "core:rh_conformidade": 0, "core:rh_reciclagem": 2,
    "core:rh_dashboard": 0, "core:rh_auditoria_revelar": 2, "core:rh_colaborador_revelar": 1,
    "contas:definir_senha": 0, "contas:cadastrar": 0, "contas:aceitar_termo": 0,
    "contas:meus_dados": 0, "contas:editar": 1, "contas:corrigir_matricula": 1,
    "contas:totp_ativar": 0, "contas:totp_desativar": 0, "contas:resetar_autenticador": 1,
    "contas:confirmar_email": 0, "contas:cancelar_troca_email": 1, "contas:exportar_dados": 0,
    "treinamentos:inicio": 0, "treinamentos:abrir": 1, "treinamentos:curso": 1,
    "treinamentos:capa": 1, "treinamentos:slide_imagem": 1,
    "avaliacoes:reacao": 1, "avaliacoes:prova": 1,
    "certificacao:meus": 0, "certificacao:ver": 1,
    "cursos_rh:lista": 0, "cursos_rh:novo": 0, "cursos_rh:editar": 1,
    "cursos_rh:aula_nova": 1, "cursos_rh:aula_editar": 2, "cursos_rh:aula_excluir": 2,
    "cursos_rh:slide_novo": 2, "cursos_rh:slide_editar": 3, "cursos_rh:slide_excluir": 3,
    "cursos_rh:questao_nova": 1, "cursos_rh:questao_editar": 2,
    "cursos_rh:questao_excluir": 2,
    "termo_rh:lista": 0, "termo_rh:nova": 0, "termo_rh:ver": 1,
}

SOMENTE_RH = [
    "core:rh_colaboradores", "core:rh_remover", "core:rh_reenviar_senha", "core:rh_auditoria",
    "core:rh_conformidade", "core:rh_auditoria_revelar", "core:rh_colaborador_revelar",
    "core:rh_reciclagem", "core:rh_dashboard", "contas:cadastrar", "contas:editar",
    "contas:corrigir_matricula", "contas:resetar_autenticador", "contas:cancelar_troca_email",
    "cursos_rh:lista", "cursos_rh:novo", "cursos_rh:editar", "cursos_rh:aula_nova",
    "cursos_rh:aula_editar", "cursos_rh:aula_excluir", "cursos_rh:slide_novo",
    "cursos_rh:slide_editar", "cursos_rh:slide_excluir", "cursos_rh:questao_nova",
    "cursos_rh:questao_editar", "cursos_rh:questao_excluir",
    "termo_rh:lista", "termo_rh:nova", "termo_rh:ver",
]

# API REST (/api/v1/): não redireciona, responde 403 em JSON para anônimo e não RH.
# Os testes de comportamento ficam em core/test_api_indicadores.py.
API_SOMENTE_RH = {
    "api:conformidade", "api:conformidade_departamentos", "api:conformidade_cursos",
    "api:vencimentos", "api:reacao", "api:qualidade", "api:schema", "api:docs",
}

XSS = "<script>alert('xss')</script>"


def rotas_nomeadas(padroes=None, namespace=""):
    """Todas as rotas nomeadas do projeto, como "namespace:nome" (sem o admin)."""
    nomes = set()
    for p in padroes if padroes is not None else get_resolver().url_patterns:
        if isinstance(p, URLResolver):
            if p.app_name == "admin":
                continue
            ns = f"{namespace}{p.namespace}:" if p.namespace else namespace
            nomes |= rotas_nomeadas(p.url_patterns, ns)
        elif isinstance(p, URLPattern) and p.name:
            nomes.add(f"{namespace}{p.name}")
    return nomes


def rotas_liberadas_do_login(padroes=None, namespace=""):
    """Rotas marcadas com @login_not_required, que o LoginRequiredMiddleware deixa passar."""
    nomes = set()
    for p in padroes if padroes is not None else get_resolver().url_patterns:
        if isinstance(p, URLResolver):
            if p.app_name == "admin":
                continue
            ns = f"{namespace}{p.namespace}:" if p.namespace else namespace
            nomes |= rotas_liberadas_do_login(p.url_patterns, ns)
        elif isinstance(p, URLPattern) and p.name and getattr(p.callback, "login_required", True) is False:
            nomes.add(f"{namespace}{p.name}")
    return nomes


class CenarioSeguranca(TestCase):
    """RH, colaborador de Vendas e um curso publicado com aula, slide, prova e certificado."""

    def setUp(self):
        self.vendas = Departamento.objects.create(nome="Vendas")
        self.rh = Usuario.objects.create_user(
            matricula="T001", email="rh@nortex.com.br", nome="Rita RH", password="senha-123",
            grupo=Usuario.Grupo.RH, senha_provisoria=False, aceite_termo_vigente=True)
        self.colaborador = Usuario.objects.create_user(
            matricula="T002", email="ana@nortex.com.br", nome="Ana Colaboradora", password="senha-123",
            departamento=self.vendas, senha_provisoria=False, aceite_termo_vigente=True)
        self.outro = Usuario.objects.create_user(
            matricula="T003", email="bruno@nortex.com.br", nome="Bruno Colaborador", password="senha-123",
            departamento=self.vendas, senha_provisoria=False, aceite_termo_vigente=True)

        self.curso = Curso.objects.create(nome="LGPD na Prática", categoria="Compliance")
        CursoDepartamento.objects.create(curso=self.curso, departamento=self.vendas)
        self.aula = Aula.objects.create(curso=self.curso, ordem=1, titulo="Introdução")
        self.slide = SlideAula.objects.create(aula=self.aula, ordem=0, titulo="Boas-vindas")
        self.questao = Questao.objects.create(
            prova=Prova.objects.create(curso=self.curso), ordem=1, enunciado="Q1?")
        Alternativa.objects.create(questao=self.questao, letra="A", texto="Certa", correta=True)
        Alternativa.objects.create(questao=self.questao, letra="B", texto="Errada")
        ProgressoAula.objects.create(usuario=self.outro, aula=self.aula, concluida=True)
        # Bruno usa o aplicativo autenticador: o reset do RH não pode vazar para outros perfis
        AutenticadorTOTP.objects.create(usuario=self.outro, segredo_cifrado="cifrado")
        # e tem uma troca de e-mail aguardando: só o RH cancela, só ele mesmo confirma
        TrocaEmailPendente.objects.create(usuario=self.outro, novo_email="bruno.novo@nortex.com.br",
                                          solicitado_por=self.rh)
        # registro de auditoria com dados pessoais: só o RH revela
        self.log_do_outro = LogSistema.objects.create(
            evento="Login realizado", detalhe="bruno@nortex.com.br entrou", ip="10.1.2.3")
        self.certificado_outro = Certificado.objects.create(
            usuario=self.outro, curso=self.curso, nota_prova=9, versao_curso=1,
            data_emissao="2026-01-10", data_validade="2027-01-10")

    def argumentos(self, rota):
        """Ids reais para as rotas que recebem parâmetros."""
        return {
            "core:rh_remover": [self.outro.id], "contas:editar": [self.outro.id],
            "core:rh_reenviar_senha": [self.outro.id], "contas:corrigir_matricula": [self.outro.id],
            "contas:resetar_autenticador": [self.outro.id], "contas:cancelar_troca_email": [self.outro.id],
            "core:rh_auditoria_revelar": ["log", self.log_do_outro.id],
            "core:rh_colaborador_revelar": [self.outro.id],
            "core:rh_reciclagem": [self.outro.id, self.curso.id],
            "treinamentos:abrir": [self.curso.id], "treinamentos:curso": [self.curso.id],
            "treinamentos:capa": [self.curso.id], "treinamentos:slide_imagem": [self.slide.id],
            "avaliacoes:reacao": [self.curso.id], "avaliacoes:prova": [self.curso.id],
            "certificacao:ver": [self.certificado_outro.id],
            "cursos_rh:editar": [self.curso.id], "cursos_rh:aula_nova": [self.curso.id],
            "cursos_rh:aula_editar": [self.curso.id, self.aula.id],
            "cursos_rh:aula_excluir": [self.curso.id, self.aula.id],
            "cursos_rh:slide_novo": [self.curso.id, self.aula.id],
            "cursos_rh:slide_editar": [self.curso.id, self.aula.id, self.slide.id],
            "cursos_rh:slide_excluir": [self.curso.id, self.aula.id, self.slide.id],
            "cursos_rh:questao_nova": [self.curso.id],
            "cursos_rh:questao_editar": [self.curso.id, self.questao.id],
            "cursos_rh:questao_excluir": [self.curso.id, self.questao.id],
            "termo_rh:ver": [TermoUso.vigente().id],
        }.get(rota, [])

    def url(self, rota):
        return reverse(rota, args=self.argumentos(rota))

    def estado(self):
        """Retrato do que as ações protegidas poderiam alterar."""
        self.outro.refresh_from_db()
        return {
            "usuarios": Usuario.objects.count(),
            "outro_ativo": self.outro.is_active,
            "outro_cadastro": (self.outro.nome, self.outro.email, self.outro.departamento_id,
                               self.outro.grupo, self.outro.matricula),
            "cursos": Curso.objects.count(),
            "aulas": Aula.objects.count(),
            "slides": SlideAula.objects.count(),
            "questoes": Questao.objects.count(),
            "progressos": ProgressoAula.objects.count(),
            "nome_curso": Curso.objects.get(pk=self.curso.pk).nome,
            "versoes_termo": TermoUso.objects.count(),
            "autenticadores": AutenticadorTOTP.objects.count(),
            "trocas_email": TrocaEmailPendente.objects.count(),
        }


class AutenticacaoObrigatoriaTest(CenarioSeguranca):

    def test_todas_as_rotas_estao_classificadas(self):
        # Uma rota nova sem classificação faz este teste falhar até alguém decidir
        # se ela é pública ou exige login.
        self.assertEqual(rotas_nomeadas() - PUBLICAS - set(PROTEGIDAS) - API_SOMENTE_RH, set())

    def test_login_e_exigido_por_padrao_e_so_as_telas_de_entrada_sao_liberadas(self):
        # O LoginRequiredMiddleware protege toda tela, inclusive as que esquecerem o
        # decorador. As liberadas são as de entrada e a API, que responde 403 em JSON
        # pelas permissões do DRF (testada abaixo).
        self.assertIn("django.contrib.auth.middleware.LoginRequiredMiddleware", settings.MIDDLEWARE)
        self.assertEqual(rotas_liberadas_do_login(), PUBLICAS | API_SOMENTE_RH)

    def test_rotas_protegidas_redirecionam_anonimo_para_login(self):
        for rota in PROTEGIDAS:
            for metodo in ("get", "post"):
                with self.subTest(rota=rota, metodo=metodo):
                    url = self.url(rota)
                    resposta = getattr(self.client, metodo)(url)
                    self.assertEqual(resposta.status_code, 302)
                    self.assertEqual(resposta["Location"],
                                     f"{reverse('contas:login')}?next={url}")

    def test_anonimo_nao_altera_dados(self):
        antes = self.estado()
        for rota in PROTEGIDAS:
            self.client.post(self.url(rota), {"nome": "Invadido", "rodar_rotina": "1"})
        self.assertEqual(self.estado(), antes)

    def test_rotas_publicas_abrem_sem_login(self):
        for rota in ("contas:login", "contas:esqueci_senha", "contas:politica_privacidade"):
            with self.subTest(rota=rota):
                self.assertEqual(self.client.get(reverse(rota)).status_code, 200)

    def test_etapas_do_login_exigem_etapa_anterior(self):
        # Sem senha validada não há 2FA; sem pedido de redefinição não há troca de senha.
        self.assertRedirects(self.client.get(reverse("contas:verificar_codigo")),
                             reverse("contas:login"))
        self.assertRedirects(self.client.get(reverse("contas:redefinir_senha")),
                             reverse("contas:esqueci_senha"))
        # sem ter acertado a senha provisória expirada não há reenvio
        self.assertRedirects(self.client.get(reverse("contas:reenviar_senha_provisoria")),
                             reverse("contas:login"))

    def test_admin_recusa_colaborador(self):
        self.client.force_login(self.colaborador)
        resposta = self.client.get("/admin/")
        self.assertRedirects(resposta, "/admin/login/?next=/admin/", fetch_redirect_response=False)
        # o login do Admin leva ao login do Vigent; quem já está logado e não é staff
        # vai para a própria área, nunca para o Admin
        final = self.client.get("/admin/", follow=True)
        self.assertNotIn("/admin/", final.request["PATH_INFO"])


class ControleDeAcessoPorPerfilTest(CenarioSeguranca):

    def test_colaborador_e_barrado_nas_rotas_do_rh(self):
        self.client.force_login(self.colaborador)
        for rota in SOMENTE_RH:
            for metodo in ("get", "post"):
                with self.subTest(rota=rota, metodo=metodo):
                    resposta = getattr(self.client, metodo)(self.url(rota))
                    self.assertEqual(resposta.status_code, 302)
                    self.assertIn(resposta["Location"],
                                  (reverse("treinamentos:inicio"), reverse("core:inicio")))

    def test_colaborador_nao_altera_dados_pelas_rotas_do_rh(self):
        self.client.force_login(self.colaborador)
        antes = self.estado()
        dados = {"nome": "Invadido", "email": "novo@nortex.com.br", "cargo": "X",
                 "grupo": "RH", "categoria": "X", "carga_horaria": "1h", "validade_meses": 1,
                 "nota_minima": 0, "max_tentativas": 9, "rodar_rotina": "1"}
        for rota in SOMENTE_RH:
            self.client.post(self.url(rota), dados)
        self.assertEqual(self.estado(), antes)
        self.assertFalse(Usuario.objects.filter(email="novo@nortex.com.br").exists())

    def test_senha_provisoria_bloqueia_rotas_do_rh(self):
        self.rh.senha_provisoria = True
        self.rh.save()
        self.client.force_login(self.rh)
        for rota in ("cursos_rh:lista", "core:rh_colaboradores", "contas:cadastrar"):
            with self.subTest(rota=rota):
                self.assertRedirects(self.client.get(self.url(rota)),
                                     reverse("contas:definir_senha"))

    def test_termo_nao_aceito_bloqueia_rotas_do_rh(self):
        self.rh.aceites_termo.all().delete()
        self.client.force_login(self.rh)
        self.assertRedirects(self.client.get(self.url("cursos_rh:lista")),
                             reverse("contas:aceitar_termo"))


class AcessoAObjetosDeTerceirosTest(CenarioSeguranca):

    def test_colaborador_nao_abre_certificado_de_outro(self):
        self.client.force_login(self.colaborador)
        self.assertEqual(self.client.get(self.url("certificacao:ver")).status_code, 404)

    def test_colaborador_nao_entra_em_curso_de_outro_departamento(self):
        financeiro = Departamento.objects.create(nome="Financeiro")
        restrito = Curso.objects.create(nome="Fechamento contábil")
        CursoDepartamento.objects.create(curso=restrito, departamento=financeiro)
        self.client.force_login(self.colaborador)
        for rota in ("treinamentos:abrir", "treinamentos:curso",
                     "avaliacoes:reacao", "avaliacoes:prova"):
            with self.subTest(rota=rota):
                resposta = self.client.post(reverse(rota, args=[restrito.id]))
                self.assertRedirects(resposta, reverse("treinamentos:inicio"))
        self.assertFalse(Presenca.objects.filter(usuario=self.colaborador).exists())

    def test_colaborador_nao_ve_imagens_de_curso_de_outro_departamento(self):
        # Imagens dos cursos (Fase 9): fora do departamento a resposta é 404, sem revelar
        # se o curso ou a imagem existem.
        financeiro = Departamento.objects.create(nome="Financeiro")
        restrito = Curso.objects.create(nome="Fechamento contábil")
        CursoDepartamento.objects.create(curso=restrito, departamento=financeiro)
        aula = Aula.objects.create(curso=restrito, ordem=1, titulo="Balancete")
        slide = SlideAula.objects.create(aula=aula, ordem=0, titulo="Contas")
        self.client.force_login(self.colaborador)
        for url in (reverse("treinamentos:capa", args=[restrito.id]),
                    reverse("treinamentos:slide_imagem", args=[slide.id])):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_rh_nao_mistura_aula_e_questao_de_outro_curso(self):
        # Ids válidos, mas de cursos diferentes na mesma URL: precisa dar 404 e não apagar.
        outro_curso = Curso.objects.create(nome="NR-10")
        self.client.force_login(self.rh)
        for rota, objeto in (("cursos_rh:aula_editar", self.aula.id),
                             ("cursos_rh:aula_excluir", self.aula.id),
                             ("cursos_rh:slide_editar", [self.aula.id, self.slide.id]),
                             ("cursos_rh:slide_excluir", [self.aula.id, self.slide.id]),
                             ("cursos_rh:questao_editar", self.questao.id),
                             ("cursos_rh:questao_excluir", self.questao.id)):
            with self.subTest(rota=rota):
                ids = objeto if isinstance(objeto, list) else [objeto]
                resposta = self.client.post(reverse(rota, args=[outro_curso.id, *ids]))
                self.assertEqual(resposta.status_code, 404)
        self.assertTrue(Aula.objects.filter(pk=self.aula.pk).exists())
        self.assertTrue(SlideAula.objects.filter(pk=self.slide.pk).exists())
        self.assertTrue(Questao.objects.filter(pk=self.questao.pk).exists())


class AcoesDestrutivasSoViaPostTest(CenarioSeguranca):

    @patch("avaliacoes.services.enviar_notificacao_reciclagem")
    def test_get_nao_executa_acoes_destrutivas(self, enviar_notificacao):
        self.client.force_login(self.rh)
        antes = self.estado()
        for rota in ("core:rh_remover", "core:rh_reenviar_senha", "contas:corrigir_matricula",
                     "core:rh_reciclagem", "contas:totp_desativar", "contas:resetar_autenticador",
                     "contas:cancelar_troca_email", "core:rh_auditoria_revelar",
                     "core:rh_colaborador_revelar", "cursos_rh:aula_excluir", "cursos_rh:slide_excluir",
                     "cursos_rh:questao_excluir"):
            with self.subTest(rota=rota):
                self.assertEqual(self.client.get(self.url(rota)).status_code, 302)
        self.assertEqual(self.estado(), antes)
        enviar_notificacao.assert_not_called()


class ProtecaoCsrfTest(CenarioSeguranca):

    def setUp(self):
        super().setUp()
        self.client = Client(enforce_csrf_checks=True)

    def test_post_sem_token_csrf_e_recusado(self):
        self.client.force_login(self.rh)
        antes = self.estado()
        for rota in ("contas:cadastrar", "contas:editar", "core:rh_remover", "core:rh_reciclagem",
                     "core:rh_reenviar_senha", "contas:corrigir_matricula", "core:rh_conformidade",
                     "contas:totp_ativar", "contas:totp_desativar", "contas:resetar_autenticador",
                     "contas:confirmar_email", "contas:cancelar_troca_email",
                     "core:rh_auditoria_revelar", "core:rh_colaborador_revelar",
                     "contas:exportar_dados",
                     "cursos_rh:novo", "cursos_rh:editar",
                     "cursos_rh:aula_excluir", "cursos_rh:slide_novo",
                     "cursos_rh:slide_excluir", "cursos_rh:questao_excluir"):
            with self.subTest(rota=rota):
                resposta = self.client.post(self.url(rota), {"nome": "Via CSRF"})
                self.assertEqual(resposta.status_code, 403)
        self.assertEqual(self.estado(), antes)

    def test_login_sem_token_csrf_e_recusado(self):
        resposta = self.client.post(reverse("contas:login"),
                                    {"email": "rh@nortex.com.br", "senha": "senha-123"})
        self.assertEqual(resposta.status_code, 403)
        self.assertFalse(CodigoVerificacao.objects.exists())


class XssTest(CenarioSeguranca):

    def test_nome_do_curso_e_escapado_para_rh_e_colaborador(self):
        self.client.force_login(self.rh)
        self.client.post(self.url("cursos_rh:editar"), {
            "nome": XSS, "categoria": XSS, "carga_horaria": "4 horas", "validade_meses": 12,
            "nota_minima": 7, "max_tentativas": 3, "departamentos": [self.vendas.id]})
        lista_rh = self.client.get(self.url("cursos_rh:lista"))
        self.client.force_login(self.colaborador)
        lista_colaborador = self.client.get(reverse("treinamentos:inicio"))

        for resposta in (lista_rh, lista_colaborador):
            self.assertNotContains(resposta, XSS)
            self.assertContains(resposta, "&lt;script&gt;")

    def test_questao_e_alternativas_sao_escapadas_na_prova(self):
        self.questao.enunciado = XSS
        self.questao.save()
        self.questao.alternativas.filter(letra="B").update(texto=XSS)
        ProgressoAula.objects.create(usuario=self.colaborador, aula=self.aula, concluida=True)
        AvaliacaoReacao.objects.create(usuario=self.colaborador, curso=self.curso,
                                       nota_didatica=8, nota_entendimento=8)
        self.client.force_login(self.colaborador)

        resposta = self.client.get(self.url("avaliacoes:prova"))

        self.assertEqual(resposta.status_code, 200)
        self.assertNotContains(resposta, XSS)

    def test_texto_do_slide_nao_executa_script(self):
        # Corrigido (RN-41): o texto é sanitizado ao salvar e de novo na exibição. O update
        # em massa abaixo não passa pelo save(), então quem barra aqui é o filtro html_seguro.
        self.aula.slides.update(corpo=XSS)
        self.client.force_login(self.colaborador)

        resposta = self.client.get(self.url("treinamentos:curso"))

        self.assertNotContains(resposta, XSS)


class EntradasMaliciosasTest(CenarioSeguranca):

    def test_capa_que_nao_e_imagem_e_recusada(self):
        self.client.force_login(self.rh)
        falsa = SimpleUploadedFile("capa.png", b"<?php echo 'x'; ?>", content_type="image/png")

        resposta = self.client.post(self.url("cursos_rh:novo"), {
            "nome": "Curso com capa falsa", "categoria": "X", "carga_horaria": "1h",
            "validade_meses": 12, "nota_minima": 7, "max_tentativas": 3, "imagem_capa": falsa})

        self.assertEqual(resposta.status_code, 200)
        self.assertTrue(resposta.context["form"].errors.get("imagem_capa"))
        self.assertFalse(Curso.objects.filter(nome="Curso com capa falsa").exists())

    def test_parametros_invalidos_na_url_nao_derrubam_a_lista_de_colaboradores(self):
        self.client.force_login(self.rh)
        for parametros in ({"departamento": "abc"}, {"departamento": "1 OR 1=1"},
                           {"departamento": "-1"}, {"pagina": "abc"}, {"pagina": "-1"}):
            with self.subTest(parametros=parametros):
                resposta = self.client.get(self.url("core:rh_colaboradores"), parametros)
                self.assertEqual(resposta.status_code, 200)

    def test_busca_com_injecao_sql_e_tratada_como_texto(self):
        self.client.force_login(self.rh)
        for rota in ("core:rh_colaboradores", "cursos_rh:lista", "core:rh_auditoria",
                     "core:rh_conformidade"):
            with self.subTest(rota=rota):
                resposta = self.client.get(self.url(rota), {"busca": "' OR 1=1 --"})
                self.assertEqual(resposta.status_code, 200)
        resposta = self.client.get(self.url("core:rh_colaboradores"), {"busca": "' OR 1=1 --"})
        self.assertEqual(list(resposta.context["colaboradores"]), [])

    def test_login_ignora_redirecionamento_para_site_externo(self):
        with patch("contas.services.enviar_codigo_verificacao"):
            resposta = self.client.post(
                f"{reverse('contas:login')}?next=https://site-malicioso.example",
                {"email": "rh@nortex.com.br", "senha": "senha-123"})
        self.assertRedirects(resposta, reverse("contas:verificar_codigo"))

    def test_cadastro_recusa_grupo_inexistente(self):
        # Corrigido: o grupo é validado contra Usuario.Grupo antes de criar a conta.
        self.client.force_login(self.rh)
        with patch("contas.services.enviar_primeiro_acesso"):
            self.client.post(reverse("contas:cadastrar"), {
                "nome": "Fulano de Tal", "email": "fulano@nortex.com.br", "cargo": "Analista",
                "grupo": "SUPERADMIN"})
        self.assertFalse(Usuario.objects.filter(grupo="SUPERADMIN").exists())


class LimitesDeRequisicaoTest(CenarioSeguranca):

    def test_cabecalho_x_forwarded_for_nao_burla_bloqueio_por_ip(self):
        # Corrigido: sem proxy confiável configurado, o X-Forwarded-For é ignorado.
        for i in range(6):
            resposta = self.client.post(
                reverse("contas:login"), {"email": f"x{i}@nortex.com.br", "senha": "errada"},
                HTTP_X_FORWARDED_FOR=f"10.0.0.{i}")
        self.assertContains(resposta, "Muitas tentativas de acesso")

    def test_atras_de_proxy_confiavel_o_ip_forjado_pelo_cliente_nao_burla_o_bloqueio(self):
        # O cliente troca o IP à esquerda; o proxy sempre acrescenta o IP real no fim.
        vigent = {**settings.VIGENT, "PROXIES_CONFIAVEIS": 1}
        with override_settings(VIGENT=vigent):
            for i in range(6):
                resposta = self.client.post(
                    reverse("contas:login"), {"email": f"x{i}@nortex.com.br", "senha": "errada"},
                    HTTP_X_FORWARDED_FOR=f"10.0.0.{i}, 198.51.100.7", REMOTE_ADDR="10.9.9.9")
        self.assertContains(resposta, "Muitas tentativas de acesso")
        self.assertTrue(RegistroAcesso.objects.filter(ip="198.51.100.7").exists())
        self.assertFalse(RegistroAcesso.objects.filter(ip="10.0.0.1").exists())

    def test_reenvio_de_codigo_tem_intervalo_minimo(self):
        # Corrigido: só sai outro código depois de INTERVALO_REENVIO_CODIGO_MIN minutos.
        with patch("contas.services.enviar_codigo_verificacao"):
            self.client.post(reverse("contas:login"),
                             {"email": "rh@nortex.com.br", "senha": "senha-123"})
            for _ in range(5):
                self.client.post(reverse("contas:verificar_codigo"), {"reenviar": "1"})
        self.assertLessEqual(CodigoVerificacao.objects.filter(usuario=self.rh).count(), 2)


class RateLimitRotasCriticasTest(CenarioSeguranca):
    """Rate limit por IP e por identificador nas rotas de entrada (contas/limites.py).

    Limites pequenos via settings para o teste caber em poucas requisições."""

    LIMITES = {nome: {"por_ip": 6, "por_identificador": 2, "janela_min": 10}
               for nome in ("login", "verificar_codigo", "esqueci_senha", "redefinir_senha")}

    def setUp(self):
        super().setUp()
        configuracao = self.settings(VIGENT={**settings.VIGENT, "LIMITES_REQUISICAO": self.LIMITES})
        configuracao.enable()
        self.addCleanup(configuracao.disable)
        patch("contas.services.enviar_codigo_verificacao").start()
        patch("contas.services.enviar_codigo_redefinicao").start()
        self.addCleanup(patch.stopall)

    def entrar(self, email="ana@nortex.com.br", senha="errada", **extra):
        return self.client.post(reverse("contas:login"), {"email": email, "senha": senha}, **extra)

    def test_excesso_por_identificador_responde_429_com_pagina_amigavel(self):
        # Act: 2 aceitas, a 3ª passa do limite do mesmo e-mail
        respostas = [self.entrar() for _ in range(3)]

        # Assert
        self.assertEqual([r.status_code for r in respostas[:2]], [200, 200])
        self.assertContains(respostas[2], "Muitas requisições", status_code=429)
        self.assertIn("VIGENT", respostas[2].content.decode())
        self.assertGreater(int(respostas[2]["Retry-After"]), 0)

    def test_excesso_por_ip_vale_mesmo_trocando_o_email(self):
        # Act: e-mails diferentes, mesmo IP; o limite por IP é 6
        respostas = [self.entrar(email=f"x{i}@nortex.com.br") for i in range(7)]

        # Assert
        self.assertEqual(respostas[-1].status_code, 429)
        self.assertTrue(all(r.status_code == 200 for r in respostas[:6]))

    def test_excesso_e_registrado_uma_vez_e_nao_conta_como_forca_bruta(self):
        # Act
        for _ in range(6):
            self.entrar(email="rh@nortex.com.br", senha="senha-123")

        # Assert: um registro só, com resultado próprio (fora da trava RN-22)
        excessos = RegistroAcesso.objects.filter(resultado="Limite excedido")
        self.assertEqual(excessos.count(), 1)
        self.assertEqual(excessos.get().evento, "Rate limit: login")
        self.assertFalse(RegistroAcesso.objects.filter(resultado="Negado").exists())

    def test_get_das_telas_nao_conta(self):
        # Act
        for _ in range(10):
            self.client.get(reverse("contas:login"))

        # Assert
        self.assertEqual(self.entrar().status_code, 200)

    def test_trava_de_forca_bruta_continua_valendo(self):
        # Arrange: limites altos, para só a trava RN-22 (5 erros em 15 min) agir
        altos = {nome: {"por_ip": 100, "por_identificador": 100, "janela_min": 10}
                 for nome in self.LIMITES}

        # Act
        with self.settings(VIGENT={**settings.VIGENT, "LIMITES_REQUISICAO": altos}):
            for _ in range(5):
                self.entrar()
            resposta = self.entrar()

        # Assert
        self.assertContains(resposta, "Muitas tentativas de acesso")

    def test_demais_rotas_de_entrada_tambem_sao_limitadas(self):
        # Arrange: sessão no meio do 2FA e da redefinição, para as rotas responderem
        sessao = self.client.session
        sessao["pre_2fa_usuario_id"] = self.rh.pk
        sessao["reset_email"] = "rh@nortex.com.br"
        sessao.save()
        casos = {
            "contas:verificar_codigo": {"codigo": "000000"},
            "contas:esqueci_senha": {"email": "rh@nortex.com.br"},
            "contas:redefinir_senha": {"codigo": "000000", "nova1": "x", "nova2": "x"},
        }
        for rota, dados in casos.items():
            with self.subTest(rota=rota):
                # Act
                respostas = [self.client.post(reverse(rota), dados) for _ in range(3)]

                # Assert
                self.assertNotEqual(respostas[1].status_code, 429)
                self.assertEqual(respostas[2].status_code, 429)


class SenhaProvisoriaExpiradaRotasTest(CenarioSeguranca):
    """RN-26 - reenvio da senha provisória vencida: tela pública presa à marca na sessão
    e botão do RH, ambos só por POST com CSRF."""

    def setUp(self):
        super().setUp()
        patch("contas.services.enviar_nova_senha_provisoria").start()
        self.addCleanup(patch.stopall)
        # Bruno recebeu a senha provisória há 2 dias e não entrou
        self.outro.set_password("Provisoria1")
        self.outro.senha_provisoria = True
        self.outro.senha_provisoria_gerada_em = timezone.now() - timedelta(days=2)
        self.outro.save()
        self.hash_original = self.outro.password

    def acertar_senha_expirada(self, client=None):
        return (client or self.client).post(reverse("contas:login"), {
            "email": "bruno@nortex.com.br", "senha": "Provisoria1"})

    def senha_mudou(self):
        self.outro.refresh_from_db()
        return self.outro.password != self.hash_original

    def test_colaborador_nao_reenvia_senha_de_outro_pela_rota_do_rh(self):
        # Arrange
        self.client.force_login(self.colaborador)

        # Act
        resposta = self.client.post(self.url("core:rh_reenviar_senha"))

        # Assert
        self.assertEqual(resposta.status_code, 302)
        self.assertFalse(self.senha_mudou())

    def test_reenvio_publico_sem_csrf_e_recusado(self):
        # Arrange: cliente que confere o CSRF, com a marca já na sessão
        cliente = Client(enforce_csrf_checks=True)
        cliente.get(reverse("contas:login"))
        token = cliente.cookies["csrftoken"].value
        cliente.post(reverse("contas:login"), {
            "email": "bruno@nortex.com.br", "senha": "Provisoria1", "csrfmiddlewaretoken": token})

        # Act
        resposta = cliente.post(reverse("contas:reenviar_senha_provisoria"))

        # Assert
        self.assertEqual(resposta.status_code, 403)
        self.assertFalse(self.senha_mudou())

    def test_get_da_tela_de_reenvio_nao_envia_nada(self):
        # Arrange
        self.acertar_senha_expirada()

        # Act
        resposta = self.client.get(reverse("contas:reenviar_senha_provisoria"))

        # Assert
        self.assertContains(resposta, "Enviar nova senha")
        self.assertFalse(self.senha_mudou())

    def test_tela_de_reenvio_tem_rate_limit(self):
        # Arrange: limite pequeno por IP
        limites = {**settings.VIGENT["LIMITES_REQUISICAO"],
                   "reenviar_senha_provisoria": {"por_ip": 2, "por_identificador": 2, "janela_min": 10}}

        # Act
        with self.settings(VIGENT={**settings.VIGENT, "LIMITES_REQUISICAO": limites}):
            respostas = [self.client.post(reverse("contas:reenviar_senha_provisoria"))
                         for _ in range(3)]

        # Assert
        self.assertEqual([r.status_code for r in respostas], [302, 302, 429])


class CabecalhosDeSegurancaTest(CenarioSeguranca):

    def test_respostas_trazem_cabecalhos_de_protecao(self):
        resposta = self.client.get(reverse("contas:login"))
        self.assertEqual(resposta["X-Frame-Options"], "DENY")
        self.assertEqual(resposta["X-Content-Type-Options"], "nosniff")
        self.assertEqual(resposta["Referrer-Policy"], "same-origin")

    def test_logout_encerra_a_sessao(self):
        self.client.force_login(self.rh)
        self.client.get(reverse("contas:logout"))
        self.assertRedirects(self.client.get(self.url("cursos_rh:lista")),
                             f"{reverse('contas:login')}?next={self.url('cursos_rh:lista')}")
        self.assertFalse(LogSistema.objects.filter(evento="Curso alterado").exists())
