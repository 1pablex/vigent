"""Matrícula original do colaborador, informada pelo RH: formato, unicidade, imutabilidade
e a correção controlada antes do primeiro acesso."""
from unittest.mock import patch

from django.contrib.admin.sites import site
from django.test import RequestFactory, TestCase, tag
from django.urls import reverse
from django.utils import timezone

from auditoria.models import LogSistema
from contas.models import Reidentificacao, Usuario, matricula_no_formato, normalizar_matricula
from contas.services import corrigir_matricula, remover_colaborador
from treinamentos.models import Curso, Presenca


@tag("unitario")
class FormatoDaMatriculaTest(TestCase):

    def test_normaliza_sem_espacos_e_em_maiusculas(self):
        self.assertEqual(normalizar_matricula("  ntx 10 24 "), "NTX1024")
        self.assertEqual(normalizar_matricula(None), "")

    def test_aceita_letras_numeros_e_hifen_ate_20(self):
        for valor in ("0001", "NTX-1024", "A" * 20):
            with self.subTest(valor=valor):
                self.assertTrue(matricula_no_formato(valor))

    def test_recusa_o_que_quebraria_o_pseudonimo_ou_o_email(self):
        for valor in ("", "A" * 21, "NTX/1024", "NTX.1024", "NTX_1024", "NTX@1", "ntx-1", "<b>1</b>"):
            with self.subTest(valor=valor):
                self.assertFalse(matricula_no_formato(valor))


class CenarioMatricula(TestCase):

    def setUp(self):
        patch("contas.services.enviar_primeiro_acesso").start()
        self.addCleanup(patch.stopall)
        self.rh = Usuario.objects.create_user(
            matricula="RH-0001", email="rh@nortex.com.br", nome="Rita RH", password="senha-123",
            grupo=Usuario.Grupo.RH, senha_provisoria=False, aceite_termo_vigente=True)
        self.novato = Usuario.objects.create_user(
            matricula="NTX-1024", email="bruno@nortex.com.br", nome="Bruno Tavares", password="x")
        self.client.force_login(self.rh)

    def cadastrar(self, matricula, email="carla@nortex.com.br"):
        dados = {"nome": "Carla Dias", "email": email, "cargo": "Analista", "grupo": "COLABORADOR"}
        if matricula is not None:
            dados["matricula"] = matricula
        return self.client.post(reverse("contas:cadastrar"), dados)

    def corrigir(self, nova, usuario=None):
        usuario = usuario or self.novato
        return self.client.post(reverse("contas:corrigir_matricula", args=[usuario.pk]),
                                {"matricula": nova}, follow=True)


class CadastroComMatriculaTest(CenarioMatricula):

    def test_cadastro_sem_matricula_e_recusado(self):
        for valor in (None, "", "   "):
            with self.subTest(valor=valor):
                resposta = self.cadastrar(valor)
                self.assertContains(resposta, "Informe a matrícula do colaborador.")
        self.assertFalse(Usuario.objects.filter(email="carla@nortex.com.br").exists())

    def test_formato_invalido_e_recusado(self):
        for valor in ("NTX/1024", "A" * 21, "colab@1"):
            with self.subTest(valor=valor):
                self.assertContains(self.cadastrar(valor), "Matrícula em formato inválido")
        self.assertFalse(Usuario.objects.filter(email="carla@nortex.com.br").exists())

    def test_matricula_e_gravada_normalizada(self):
        # Act
        resposta = self.cadastrar(" ntx-2048 ")

        # Assert
        self.assertRedirects(resposta, reverse("core:rh_colaboradores"))
        self.assertEqual(Usuario.objects.get(email="carla@nortex.com.br").matricula, "NTX-2048")

    def test_matricula_duplicada_e_recusada(self):
        resposta = self.cadastrar("ntx-1024")
        self.assertContains(resposta, "Já existe colaborador com a matrícula NTX-1024.")
        self.assertFalse(Usuario.objects.filter(email="carla@nortex.com.br").exists())

    def test_matricula_de_desligado_tem_mensagem_propria(self):
        # Arrange: o desligado mantém a matrícula depois da pseudonimização
        remover_colaborador(self.novato, self.rh)

        # Act
        resposta = self.cadastrar("NTX-1024")

        # Assert
        self.assertContains(resposta, "pertence a um colaborador desligado")
        self.assertFalse(Usuario.objects.filter(email="carla@nortex.com.br").exists())


class MatriculaImutavelTest(CenarioMatricula):

    def test_post_da_edicao_ignora_a_matricula(self):
        # Act: alguém altera o HTML e manda a matrícula junto com a edição
        self.client.post(reverse("contas:editar", args=[self.novato.pk]), {
            "matricula": "HACK-1", "nome": "Bruno Tavares", "email": "bruno@nortex.com.br",
            "cargo": "Técnico", "grupo": "COLABORADOR"})

        # Assert: a edição vale, a matrícula não muda
        self.novato.refresh_from_db()
        self.assertEqual(self.novato.cargo, "Técnico")
        self.assertEqual(self.novato.matricula, "NTX-1024")

    def test_tela_de_edicao_mostra_a_matricula_so_para_leitura(self):
        resposta = self.client.get(reverse("contas:editar", args=[self.novato.pk]))
        self.assertContains(resposta, 'value="NTX-1024" readonly disabled')
        self.assertNotContains(resposta, 'name="matricula" value="NTX-1024"')

    @tag("unitario")
    def test_model_recusa_mudar_a_matricula(self):
        self.novato.matricula = "OUTRA-1"
        with self.assertRaisesMessage(ValueError, "não pode ser alterada"):
            self.novato.save()
        self.assertEqual(Usuario.objects.get(pk=self.novato.pk).matricula, "NTX-1024")

    @tag("unitario")
    def test_model_recusa_conta_sem_matricula_ou_fora_do_formato(self):
        for valor in ("", "NTX/1"):
            with self.subTest(valor=valor), self.assertRaises(ValueError):
                Usuario.objects.create_user(matricula=valor, email=f"x{len(valor)}@nortex.com.br",
                                            nome="X")

    @tag("unitario")
    def test_admin_deixa_a_matricula_so_para_leitura_depois_de_criada(self):
        admin = site._registry[Usuario]
        requisicao = RequestFactory().get("/")
        self.assertIn("matricula", admin.get_readonly_fields(requisicao, self.novato))
        self.assertNotIn("matricula", admin.get_readonly_fields(requisicao, None))


class CorrecaoDeMatriculaTest(CenarioMatricula):

    def test_correcao_antes_do_primeiro_acesso_funciona_e_e_registrada(self):
        # Act
        resposta = self.corrigir(" ntx-1042 ")

        # Assert
        self.assertContains(resposta, "Matrícula corrigida de NTX-1024 para NTX-1042.")
        self.novato.refresh_from_db()
        self.assertEqual(self.novato.matricula, "NTX-1042")
        log = LogSistema.objects.get(evento="Matrícula corrigida")
        self.assertEqual(log.nivel, LogSistema.Nivel.WARN)
        self.assertEqual(log.usuario, self.rh)
        self.assertIn("NTX-1024 → NTX-1042", log.detalhe)

    def test_correcao_depois_do_primeiro_acesso_e_recusada(self):
        # Arrange: três jeitos de já ter feito o primeiro acesso
        curso = Curso.objects.create(nome="LGPD")
        casos = {
            "entrou no sistema": {"last_login": timezone.now()},
            "trocou a senha provisória": {"senha_provisoria": False},
            "tem registro de treinamento": {},
        }
        for i, (caso, campos) in enumerate(casos.items()):
            usuario = Usuario.objects.create_user(
                matricula=f"ACESSO-{i}", email=f"a{i}@nortex.com.br", nome=f"Acesso {i}", password="x",
                **campos)
            if not campos:
                Presenca.objects.create(usuario=usuario, curso=curso)
            with self.subTest(caso=caso):
                # Act
                resposta = self.corrigir(f"NOVA-{i}", usuario)

                # Assert
                self.assertContains(resposta, "só pode ser corrigida antes do primeiro acesso")
                usuario.refresh_from_db()
                self.assertEqual(usuario.matricula, f"ACESSO-{i}")
        self.assertFalse(LogSistema.objects.filter(evento="Matrícula corrigida").exists())

    def test_tela_so_oferece_a_correcao_antes_do_primeiro_acesso(self):
        url = reverse("contas:corrigir_matricula", args=[self.novato.pk])
        self.assertContains(self.client.get(reverse("contas:editar", args=[self.novato.pk])), url)
        Usuario.objects.filter(pk=self.novato.pk).update(last_login=timezone.now())
        self.assertNotContains(self.client.get(reverse("contas:editar", args=[self.novato.pk])), url)

    def test_correcao_revalida_formato_e_unicidade(self):
        casos = {"NTX/9": "formato inválido", "RH-0001": "Já existe colaborador",
                 "NTX-1024": "igual à atual", "": "Informe a matrícula"}
        for valor, mensagem in casos.items():
            with self.subTest(valor=valor):
                self.assertContains(self.corrigir(valor), mensagem)
        self.novato.refresh_from_db()
        self.assertEqual(self.novato.matricula, "NTX-1024")

    def test_get_nao_corrige(self):
        resposta = self.client.get(reverse("contas:corrigir_matricula", args=[self.novato.pk]))
        self.assertRedirects(resposta, reverse("contas:editar", args=[self.novato.pk]))

    def test_servico_recusa_conta_desligada(self):
        remover_colaborador(self.novato, self.rh)
        self.assertIn("antes do primeiro acesso", corrigir_matricula(self.novato, "NOVA-1", self.rh))


class PseudonimizacaoComMatriculaNovaTest(CenarioMatricula):

    def test_desligamento_usa_a_matricula_no_formato_novo(self):
        # Arrange: matrícula no tamanho máximo
        longa = Usuario.objects.create_user(
            matricula="NTX-ABCDEFGHIJ-12345", email="longa@nortex.com.br", nome="Lia Longa", password="x")

        # Act
        for usuario in (self.novato, longa):
            remover_colaborador(usuario, self.rh)

        # Assert: a matrícula vira o pseudônimo e a original fica só no cofre
        self.novato.refresh_from_db()
        pseudonimo = self.novato.matricula
        self.assertRegex(pseudonimo, r"^DESL-[0-9A-F]{8}$")
        self.assertEqual(self.novato.nome, pseudonimo)
        self.assertEqual(self.novato.email, f"{pseudonimo.lower()}@pseudonimizado.invalid")
        self.assertNotIn("1024", pseudonimo)
        cofre = Reidentificacao.objects.get(usuario=longa)
        self.assertEqual(cofre.matricula, "NTX-ABCDEFGHIJ-12345")
        self.assertEqual(cofre.pseudonimo, Usuario.objects.get(pk=longa.pk).matricula)
