"""Testes de autenticação: RN-25 (2FA), RN-18 (senha provisória) e RN-22 (força bruta).

O envio do código pelo Brevo é substituído por mock: nenhum teste chama a API real.
"""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from auditoria.models import LogSistema
from contas.models import CodigoVerificacao, Departamento

Usuario = get_user_model()


class AutenticacaoTestCase(TestCase):
    def setUp(self):
        self.enviar_codigo = patch("contas.services.enviar_codigo_verificacao").start()
        self.addCleanup(patch.stopall)
        self.departamento = Departamento.objects.create(nome="Vendas")
        self.colaborador = Usuario.objects.create_user(
            matricula="T001", email="teste@nortex.com.br", nome="Colaborador Teste",
            password="senha-correta-123", cargo="Analista",
            departamento=self.departamento, senha_provisoria=False,
        )

    def test_login_com_credenciais_corretas_envia_codigo_e_aguarda_segundo_fator(self):
        resposta = self.client.post(reverse("contas:login"), {
            "email": "teste@nortex.com.br", "senha": "senha-correta-123",
        })
        self.assertRedirects(resposta, reverse("contas:verificar_codigo"))
        self.assertFalse(resposta.wsgi_request.user.is_authenticated)
        self.enviar_codigo.assert_called_once()
        destinatario, valor = self.enviar_codigo.call_args.args
        self.assertEqual(destinatario, self.colaborador)
        self.assertTrue(CodigoVerificacao.objects.get(usuario=self.colaborador).confere(valor))

    def test_rn18_codigo_correto_conclui_login_e_invalida_o_codigo(self):
        self.client.post(reverse("contas:login"), {
            "email": "teste@nortex.com.br", "senha": "senha-correta-123",
        })
        codigo = CodigoVerificacao.objects.get(usuario=self.colaborador)

        resposta = self.client.post(reverse("contas:verificar_codigo"),
                                    {"codigo": self.enviar_codigo.call_args.args[1]})

        self.assertRedirects(resposta, reverse("core:inicio"), fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.colaborador.pk)
        codigo.refresh_from_db()
        self.assertTrue(codigo.utilizado)

    def test_login_com_senha_errada(self):
        resposta = self.client.post(reverse("contas:login"), {
            "email": "teste@nortex.com.br", "senha": "senha-errada",
        })
        self.assertIn("inválidos", resposta.content.decode())
        self.assertFalse(resposta.wsgi_request.user.is_authenticated)

    def test_email_normalizado_no_login(self):
        """RN-17 - maiúsculo/espaço não deveriam impedir o login."""
        resposta = self.client.post(reverse("contas:login"), {
            "email": "  TESTE@Nortex.COM.BR  ", "senha": "senha-correta-123",
        })
        self.assertRedirects(resposta, reverse("contas:verificar_codigo"))
        self.assertEqual(self.client.session["pre_2fa_usuario_id"], self.colaborador.pk)

    def test_rn27_senha_provisoria_redireciona_para_definir_senha(self):
        Usuario.objects.create_user(
            matricula="T002", email="novo@nortex.com.br", nome="Novo Colaborador",
            password="Provisoria@2026", cargo="Estagiário",
            departamento=self.departamento, senha_provisoria=True,
        )
        resposta = self.client.post(reverse("contas:login"), {
            "email": "novo@nortex.com.br", "senha": "Provisoria@2026",
        }, follow=True)
        self.assertRedirects(resposta, reverse("contas:definir_senha"))

    def test_rn27_middleware_bloqueia_outras_paginas_com_senha_provisoria(self):
        Usuario.objects.create_user(
            matricula="T003", email="preso@nortex.com.br", nome="Preso",
            password="Provisoria@2026", cargo="Estagiário",
            departamento=self.departamento, senha_provisoria=True,
        )
        self.client.login(username="preso@nortex.com.br", password="Provisoria@2026")
        resposta = self.client.get(reverse("treinamentos:inicio"), follow=True)
        self.assertRedirects(resposta, reverse("contas:definir_senha"))

    def test_rn27_definir_senha_libera_e_segue_para_aceite_do_termo(self):
        usuario = Usuario.objects.create_user(
            matricula="T004", email="troca@nortex.com.br", nome="Troca Senha",
            password="Provisoria@2026", cargo="Estagiário",
            departamento=self.departamento, senha_provisoria=True,
        )
        self.client.login(username="troca@nortex.com.br", password="Provisoria@2026")
        self.client.post(reverse("contas:definir_senha"), {
            "nova1": "senha-nova-123", "nova2": "senha-nova-123",
        })
        usuario.refresh_from_db()
        self.assertFalse(usuario.senha_provisoria)
        resposta = self.client.get(reverse("treinamentos:inicio"))
        self.assertRedirects(resposta, reverse("contas:aceitar_termo"))

    def test_rn35_bloqueio_apos_cinco_tentativas(self):
        for _ in range(5):
            self.client.post(reverse("contas:login"), {
                "email": "teste@nortex.com.br", "senha": "senha-errada",
            })
        resposta = self.client.post(reverse("contas:login"), {
            "email": "teste@nortex.com.br", "senha": "senha-correta-123",
        })
        self.assertIn("Muitas tentativas", resposta.content.decode())
        self.assertFalse(resposta.wsgi_request.user.is_authenticated)
        self.assertTrue(
            LogSistema.objects.filter(evento="Login bloqueado").exists())

class MeusDadosTestCase(TestCase):
    def setUp(self):
        self.departamento = Departamento.objects.create(nome="Vendas")
        self.colaborador = Usuario.objects.create_user(
            matricula="T005", email="dados@nortex.com.br", nome="Maria Souza",
            password="senha-correta-123", cargo="Analista",
            departamento=self.departamento, senha_provisoria=False,
            aceite_termo_vigente=True,
        )
        self.outro = Usuario.objects.create_user(
            matricula="T006", email="outro@nortex.com.br", nome="Joao Lima",
            password="senha-correta-123", cargo="Gerente",
            senha_provisoria=False, aceite_termo_vigente=True,
        )

    def test_exige_login(self):
        resposta = self.client.get(reverse("contas:meus_dados"))
        self.assertEqual(resposta.status_code, 302)
        self.assertIn(reverse("contas:login"), resposta.url)

    def test_exibe_dados_do_proprio_usuario(self):
        self.client.force_login(self.colaborador)
        resposta = self.client.get(reverse("contas:meus_dados"))
        self.assertEqual(resposta.status_code, 200)
        conteudo = resposta.content.decode()
        self.assertIn("Maria Souza", conteudo)
        self.assertIn(self.colaborador.matricula, conteudo)
        self.assertIn(timezone.localtime(self.colaborador.data_cadastro).strftime("%d/%m/%Y"), conteudo)
        self.assertIn("Analista", conteudo)
        self.assertIn("Vendas", conteudo)
        self.assertNotIn("Gerente", conteudo)

    def test_usuario_sem_cargo_e_setor_mostra_placeholder(self):
        self.client.force_login(self.outro)
        self.outro.cargo = ""
        self.outro.save()
        conteudo = self.client.get(reverse("contas:meus_dados")).content.decode()
        self.assertIn("Não informado", conteudo)
        self.assertIn("Sem departamento", conteudo)
