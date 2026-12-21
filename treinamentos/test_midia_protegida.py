"""Fase 9 - imagens dos cursos servidas só pelo Vigent, com login e permissão.

Cobre as rotas da capa e da imagem do slide (anônimo, IDOR entre departamentos, rascunho,
aula ainda não liberada, cabeçalhos, rate limit), os templates sem a URL do arquivo, a CSP,
o armazenamento privado no Cloudinary e o comando de migração manual.
"""
import os
import shutil
import tempfile
from io import BytesIO, StringIO
from unittest.mock import MagicMock, patch

import cloudinary
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings, tag
from django.urls import reverse
from PIL import Image

from auditoria.models import LogSistema, RegistroAcesso
from avaliacoes.models import Alternativa, Prova, Questao
from contas.models import Departamento
from core.middleware import CSP
from treinamentos.models import Aula, Curso, CursoDepartamento, ProgressoAula, SlideAula
from treinamentos.seguranca import tipo_da_imagem

Usuario = get_user_model()


def imagem(formato="PNG", nome=None):
    buffer = BytesIO()
    Image.new("RGB", (20, 20), (47, 78, 143)).save(buffer, format=formato)
    return SimpleUploadedFile(nome or f"foto.{formato.lower()}", buffer.getvalue(),
                              content_type=f"image/{formato.lower()}")


class CenarioMidia(TestCase):
    """Curso publicado de Vendas com 2 aulas: a 1ª liberada, a 2ª só depois de concluir a 1ª."""

    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        configuracao = override_settings(MEDIA_ROOT=self.media)
        configuracao.enable()
        self.addCleanup(configuracao.disable)

        self.vendas = Departamento.objects.create(nome="Vendas")
        self.financeiro = Departamento.objects.create(nome="Financeiro")
        dados = {"password": "senha-123", "senha_provisoria": False, "aceite_termo_vigente": True}
        self.rh = Usuario.objects.create_user(
            matricula="M001", email="rh@teste.invalid", nome="Rita RH",
            grupo=Usuario.Grupo.RH, **dados)
        self.ana = Usuario.objects.create_user(
            matricula="M002", email="ana@teste.invalid", nome="Ana Vendas",
            departamento=self.vendas, **dados)
        self.caio = Usuario.objects.create_user(
            matricula="M003", email="caio@teste.invalid", nome="Caio Financeiro",
            departamento=self.financeiro, **dados)

        self.curso = self.criar_curso("LGPD na Prática", self.vendas, capa=imagem("PNG"))
        self.aula1 = self.curso.aulas.get(ordem=1)
        self.aula2 = Aula.objects.create(curso=self.curso, ordem=2, titulo="Direitos")
        self.slide1 = SlideAula.objects.create(aula=self.aula1, ordem=0, titulo="Boas-vindas",
                                               imagem=imagem("JPEG"))
        self.slide2 = SlideAula.objects.create(aula=self.aula2, ordem=0, titulo="Titular",
                                               imagem=imagem("WEBP"))

    def criar_curso(self, nome, departamento, capa=None, publicar=True):
        curso = Curso.objects.create(nome=nome, categoria="Compliance", imagem_capa=capa)
        CursoDepartamento.objects.create(curso=curso, departamento=departamento)
        if publicar:   # RN-04: publicado = ao menos uma aula e uma questão
            Aula.objects.create(curso=curso, ordem=1, titulo="Introdução")
            questao = Questao.objects.create(prova=Prova.objects.create(curso=curso),
                                             ordem=1, enunciado="Q1?")
            Alternativa.objects.create(questao=questao, letra="A", texto="Certa", correta=True)
        return curso

    def capa(self, curso=None):
        return reverse("treinamentos:capa", args=[(curso or self.curso).id])

    def do_slide(self, slide):
        return reverse("treinamentos:slide_imagem", args=[slide.id])


class AcessoAsImagensTest(CenarioMidia):

    def test_anonimo_vai_para_o_login(self):
        for url in (self.capa(), self.do_slide(self.slide1)):
            with self.subTest(url=url):
                resposta = self.client.get(url)
                self.assertEqual(resposta.status_code, 302)
                self.assertEqual(resposta["Location"], f"{reverse('contas:login')}?next={url}")

    def test_colaborador_ve_capa_e_slide_liberado_do_proprio_departamento(self):
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get(self.capa()).status_code, 200)
        self.assertEqual(self.client.get(self.do_slide(self.slide1)).status_code, 200)

    def test_idor_colaborador_de_outro_departamento_recebe_404(self):
        self.client.force_login(self.caio)
        for url in (self.capa(), self.do_slide(self.slide1), self.do_slide(self.slide2)):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_slide_de_aula_ainda_nao_liberada_recebe_404(self):
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get(self.do_slide(self.slide2)).status_code, 404)
        # concluída a 1ª aula, a 2ª libera (RN-06)
        ProgressoAula.objects.create(usuario=self.ana, aula=self.aula1, concluida=True)
        self.assertEqual(self.client.get(self.do_slide(self.slide2)).status_code, 200)

    def test_rascunho_so_aparece_para_o_rh(self):
        rascunho = self.criar_curso("Em construção", self.vendas, capa=imagem(), publicar=False)
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get(self.capa(rascunho)).status_code, 404)
        self.client.force_login(self.rh)
        self.assertEqual(self.client.get(self.capa(rascunho)).status_code, 200)

    def test_rh_ve_qualquer_curso_e_qualquer_slide(self):
        self.client.force_login(self.rh)
        for url in (self.capa(), self.do_slide(self.slide1), self.do_slide(self.slide2)):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_colaborador_desligado_nao_ve(self):
        self.client.force_login(self.ana)
        Usuario.objects.filter(pk=self.ana.pk).update(is_active=False)
        self.assertNotEqual(self.client.get(self.capa()).status_code, 200)

    def test_sem_imagem_ou_id_inexistente_da_404(self):
        sem_capa = self.criar_curso("Sem capa", self.vendas)
        self.client.force_login(self.rh)
        for url in (self.capa(sem_capa), reverse("treinamentos:capa", args=[999999]),
                    reverse("treinamentos:slide_imagem", args=[999999])):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_arquivo_que_nao_e_imagem_nao_e_servido(self):
        nome = default_storage.save("capas/falsa.png", ContentFile(b"<script>alert(1)</script>"))
        Curso.objects.filter(pk=self.curso.pk).update(imagem_capa=nome)
        self.client.force_login(self.rh)
        self.assertEqual(self.client.get(self.capa()).status_code, 404)


class CabecalhosDaImagemTest(CenarioMidia):

    def test_tipo_real_nosniff_e_cache_privado(self):
        self.client.force_login(self.rh)
        for url, tipo in ((self.capa(), "image/png"), (self.do_slide(self.slide1), "image/jpeg"),
                          (self.do_slide(self.slide2), "image/webp")):
            with self.subTest(url=url):
                resposta = self.client.get(url)
                self.assertEqual(resposta["Content-Type"], tipo)
                self.assertEqual(resposta["X-Content-Type-Options"], "nosniff")
                self.assertEqual(resposta["Cache-Control"], "private, max-age=3600")
                self.assertTrue(resposta.content)

    def test_tipo_vem_do_conteudo_e_nao_do_nome(self):
        # A extensão mente (.png), o conteúdo é JPEG: vale o conteúdo.
        nome = default_storage.save("capas/disfarce.png", ContentFile(imagem("JPEG").read()))
        Curso.objects.filter(pk=self.curso.pk).update(imagem_capa=nome)
        self.client.force_login(self.rh)
        self.assertEqual(self.client.get(self.capa())["Content-Type"], "image/jpeg")

    def test_rate_limit_nas_rotas_de_imagem(self):
        limites = {**settings.VIGENT["LIMITES_REQUISICAO"],
                   "midia": {"por_ip": 100, "por_identificador": 2, "janela_min": 10}}
        self.client.force_login(self.ana)
        with self.settings(VIGENT={**settings.VIGENT, "LIMITES_REQUISICAO": limites}):
            codigos = [self.client.get(url).status_code
                       for url in (self.capa(), self.do_slide(self.slide1), self.capa())]
        self.assertEqual(codigos, [200, 200, 429])
        self.assertTrue(RegistroAcesso.objects.filter(evento="Rate limit: midia").exists())


class TemplatesSemUrlDoArquivoTest(CenarioMidia):

    def conferir_sem_endereco_do_arquivo(self, html):
        self.assertNotIn("/media/", html)
        self.assertNotIn("res.cloudinary.com", html)
        self.assertNotIn("Atualmente", html)
        self.assertNotIn("Currently", html)

    def test_lista_do_colaborador_usa_a_rota_da_capa(self):
        self.client.force_login(self.ana)
        html = self.client.get(reverse("treinamentos:inicio")).content.decode()
        self.assertIn(self.capa(), html)
        self.conferir_sem_endereco_do_arquivo(html)

    def test_curso_usa_a_rota_do_slide(self):
        self.client.force_login(self.ana)
        html = self.client.get(reverse("treinamentos:curso", args=[self.curso.id])).content.decode()
        self.assertIn(self.do_slide(self.slide1), html)
        self.conferir_sem_endereco_do_arquivo(html)

    def test_telas_do_rh_nao_mostram_o_endereco_do_arquivo(self):
        self.client.force_login(self.rh)
        telas = {
            reverse("cursos_rh:lista"): self.capa(),
            reverse("cursos_rh:editar", args=[self.curso.id]): self.capa(),
            reverse("cursos_rh:aula_editar", args=[self.curso.id, self.aula1.id]):
                self.do_slide(self.slide1),
            reverse("cursos_rh:slide_editar", args=[self.curso.id, self.aula1.id, self.slide1.id]):
                self.do_slide(self.slide1),
        }
        for tela, rota_da_imagem in telas.items():
            with self.subTest(tela=tela):
                html = self.client.get(tela).content.decode()
                self.assertIn(rota_da_imagem, html)
                self.conferir_sem_endereco_do_arquivo(html)

    def test_formulario_mantem_a_opcao_de_remover_a_imagem(self):
        self.client.force_login(self.rh)
        html = self.client.get(reverse("cursos_rh:editar", args=[self.curso.id])).content.decode()
        self.assertIn("Remover imagem atual", html)
        self.assertIn('name="imagem_capa-clear"', html)

    def test_media_nao_e_servida_direto(self):
        self.client.force_login(self.rh)
        resposta = self.client.get(f"/media/{self.curso.imagem_capa.name}")
        self.assertEqual(resposta.status_code, 404)


@tag("unitario")
class CspETipoDaImagemTest(SimpleTestCase):

    def test_csp_nao_libera_mais_o_cloudinary(self):
        self.assertNotIn("res.cloudinary.com", CSP)
        self.assertIn("img-src 'self' data:", CSP)

    def test_tipo_da_imagem_pelos_bytes(self):
        for formato, tipo in (("JPEG", "image/jpeg"), ("PNG", "image/png"),
                              ("WEBP", "image/webp")):
            with self.subTest(formato=formato):
                self.assertEqual(tipo_da_imagem(imagem(formato).read()), tipo)

    def test_formato_fora_da_lista_ou_lixo_nao_tem_tipo(self):
        self.assertIsNone(tipo_da_imagem(imagem("GIF").read()))
        self.assertIsNone(tipo_da_imagem(b"<?php echo 1; ?>"))
        self.assertIsNone(tipo_da_imagem(b""))


class ComCloudinaryFalso(SimpleTestCase):
    """Credenciais fictícias: nenhuma chamada sai para a rede (requests e uploader mockados)."""

    def setUp(self):
        ambiente = patch.dict(os.environ, {"CLOUDINARY_URL": "cloudinary://chave:segredo@nuvem"})
        ambiente.start()
        self.addCleanup(ambiente.stop)
        cloudinary.config(cloud_name="nuvem", api_key="chave", api_secret="segredo")
        self.addCleanup(cloudinary.reset_config)
        from treinamentos.armazenamento import MidiaPrivadaCloudinary
        self.storage = MidiaPrivadaCloudinary()


def resposta(status, conteudo=b""):
    falsa = MagicMock(status_code=status, content=conteudo, headers={"content-length": "3"})
    falsa.raise_for_status.side_effect = None if status < 400 else Exception(status)
    return falsa


@tag("unitario")
class ArmazenamentoPrivadoTest(ComCloudinaryFalso):

    def test_upload_vai_como_authenticated(self):
        with patch("cloudinary.uploader.upload", return_value={"public_id": "media/capas/x"}) as up:
            self.storage._upload("media/capas/x.png", b"123")
        self.assertEqual(up.call_args.kwargs["type"], "authenticated")

    def test_leitura_usa_url_assinada_do_tipo_privado(self):
        with patch("treinamentos.armazenamento.requests.get",
                   return_value=resposta(200, b"abc")) as get:
            with self.storage.open("capas/x", "rb") as arquivo:
                self.assertEqual(arquivo.read(), b"abc")
        url = get.call_args.args[0]
        self.assertIn("/image/authenticated/s--", url)

    def test_arquivo_antigo_publico_ainda_e_lido_ate_a_migracao(self):
        with patch("treinamentos.armazenamento.requests.get",
                   side_effect=[resposta(404), resposta(200, b"velho")]) as get:
            with self.storage.open("capas/x", "rb") as arquivo:
                self.assertEqual(arquivo.read(), b"velho")
        self.assertIn("/image/upload/", get.call_args_list[1].args[0])

    def test_arquivo_inexistente_vira_file_not_found(self):
        with patch("treinamentos.armazenamento.requests.get", return_value=resposta(404)):
            with self.assertRaises(FileNotFoundError):
                self.storage.open("capas/sumiu", "rb")

    def test_url_publica_nao_tem_assinatura(self):
        url = self.storage.url("capas/x")
        self.assertIn("/image/authenticated/", url)
        self.assertNotIn("s--", url)

    def test_tornar_privado_troca_o_tipo_de_entrega(self):
        with patch("cloudinary.uploader.rename") as rename:
            self.assertEqual(self.storage.tornar_privado("capas/x"), "migrado")
        self.assertEqual(rename.call_args.args, ("media/capas/x", "media/capas/x"))
        self.assertEqual(rename.call_args.kwargs["type"], "upload")
        self.assertEqual(rename.call_args.kwargs["to_type"], "authenticated")

    def test_tornar_privado_reconhece_quem_ja_e_privado(self):
        with patch("cloudinary.uploader.rename", side_effect=cloudinary.exceptions.NotFound), \
             patch("treinamentos.armazenamento.requests.head", return_value=resposta(200)):
            self.assertEqual(self.storage.tornar_privado("capas/x"), "ja_privado")
        with patch("cloudinary.uploader.rename", side_effect=cloudinary.exceptions.NotFound), \
             patch("treinamentos.armazenamento.requests.head", return_value=resposta(404)):
            self.assertEqual(self.storage.tornar_privado("capas/x"), "nao_encontrado")


class ComandoTornarMidiaPrivadaTest(CenarioMidia):

    def test_sem_cloudinary_o_comando_recusa(self):
        with self.assertRaisesMessage(CommandError, "CLOUDINARY_URL"):
            call_command("tornar_midia_privada", "--confirmar", stdout=StringIO())

    def test_sem_confirmar_so_simula(self):
        falso = MagicMock()
        with patch("treinamentos.management.commands.tornar_midia_privada.default_storage", falso):
            saida = StringIO()
            call_command("tornar_midia_privada", stdout=saida)
        falso.tornar_privado.assert_not_called()
        self.assertIn("Simulação: 3 imagem(ns)", saida.getvalue())
        self.assertFalse(LogSistema.objects.filter(
            evento="Imagens dos cursos tornadas privadas").exists())

    def test_com_confirmar_migra_cada_imagem_e_registra(self):
        falso = MagicMock()
        falso.tornar_privado.side_effect = ["migrado", "ja_privado", "nao_encontrado"]
        with patch("treinamentos.management.commands.tornar_midia_privada.default_storage", falso):
            call_command("tornar_midia_privada", "--confirmar", stdout=StringIO())
        self.assertEqual(falso.tornar_privado.call_count, 3)
        log = LogSistema.objects.get(evento="Imagens dos cursos tornadas privadas")
        self.assertEqual(log.nivel, LogSistema.Nivel.WARN)
        self.assertIn("1 imagem(ns) tornadas privadas, 1 já eram privadas, 1 não encontradas",
                      log.detalhe)
