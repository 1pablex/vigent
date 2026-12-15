"""2FA por aplicativo autenticador (TOTP).

Ativação em "Meus dados" com QR Code e confirmação por código, login pelo aplicativo
sem e-mail (tolerância de uma janela, sem reutilização e com limite de erros), um meio
só por conta (quem ativa o aplicativo não recebe código por e-mail), desativação, reset
pelo RH, troca de chave e o segredo sempre cifrado.

O relógio do TOTP é fixado com patch em contas.autenticador.passo_atual; os códigos
esperados são calculados com codigo_no_passo. O envio pelo Brevo é substituído por mock.
"""
import json
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings, tag
from django.urls import reverse
from django.utils import timezone

from auditoria.models import LogSistema
from contas.autenticador import (
    chave_legivel,
    codigo_no_passo,
    gerar_segredo,
    passo_do_codigo,
    qr_code_svg,
)
from contas.cifra import CifraIndisponivelError, cifra_disponivel, cifrar, decifrar
from contas.models import AutenticadorTOTP, CodigoVerificacao
from contas.services import gerar_codigo_verificacao, remover_colaborador

Usuario = get_user_model()

CHAVE = Fernet.generate_key().decode()
OUTRA_CHAVE = Fernet.generate_key().decode()
PASSO = 59_000_000          # um instante fixo (passo de 30 s)
SENHA = "senha-correta-123"


def relogio(passo=PASSO):
    """Fixa o relógio do TOTP no passo informado."""
    return patch("contas.autenticador.passo_atual", return_value=passo)


def codigo_errado(certo):
    return "000000" if certo != "000000" else "111111"


# --- unitários: cifra e cálculo do código, sem banco ---

@tag("unitario")
@override_settings(TOTP_CHAVES=[CHAVE])
class CifraTest(SimpleTestCase):

    def test_cifra_e_decifra_sem_deixar_o_texto_visivel(self):
        cifrado = cifrar("JBSWY3DPEHPK3PXP")
        self.assertNotIn("JBSWY3DPEHPK3PXP", cifrado)
        self.assertEqual(decifrar(cifrado), "JBSWY3DPEHPK3PXP")

    def test_chave_antiga_na_lista_continua_decifrando(self):
        with override_settings(TOTP_CHAVES=[OUTRA_CHAVE]):
            antigo = cifrar("segredo")
        with override_settings(TOTP_CHAVES=[CHAVE, OUTRA_CHAVE]):
            self.assertEqual(decifrar(antigo), "segredo")
        with self.assertRaises(CifraIndisponivelError):
            decifrar(antigo)   # só CHAVE na lista

    def test_sem_chave_ou_com_chave_invalida_fica_indisponivel(self):
        with override_settings(TOTP_CHAVES=[]):
            self.assertFalse(cifra_disponivel())
            with self.assertRaises(CifraIndisponivelError):
                cifrar("x")
        with override_settings(TOTP_CHAVES=["nao-e-uma-chave-fernet"]):
            self.assertFalse(cifra_disponivel())
        self.assertTrue(cifra_disponivel())


@tag("unitario")
class CodigoDoAplicativoTest(SimpleTestCase):

    def setUp(self):
        self.segredo = gerar_segredo()

    def test_aceita_a_janela_atual_e_uma_para_cada_lado(self):
        with relogio():
            for desvio in (-1, 0, 1):
                with self.subTest(desvio=desvio):
                    codigo = codigo_no_passo(self.segredo, PASSO + desvio)
                    self.assertEqual(passo_do_codigo(self.segredo, codigo), PASSO + desvio)

    def test_recusa_duas_janelas_de_distancia(self):
        with relogio():
            for desvio in (-2, 2):
                with self.subTest(desvio=desvio):
                    codigo = codigo_no_passo(self.segredo, PASSO + desvio)
                    if codigo not in {codigo_no_passo(self.segredo, PASSO + d) for d in (-1, 0, 1)}:
                        self.assertIsNone(passo_do_codigo(self.segredo, codigo))

    def test_recusa_passo_ja_usado_ou_anterior(self):
        codigo = codigo_no_passo(self.segredo, PASSO)
        with relogio():
            self.assertIsNone(passo_do_codigo(self.segredo, codigo, ultimo_passo=PASSO))
            self.assertIsNone(passo_do_codigo(
                self.segredo, codigo_no_passo(self.segredo, PASSO - 1), ultimo_passo=PASSO))

    def test_recusa_formato_invalido(self):
        with relogio():
            for digitado in ("", None, "12345", "1234567", "abcdef"):
                with self.subTest(digitado=digitado):
                    self.assertIsNone(passo_do_codigo(self.segredo, digitado))

    def test_qr_code_e_svg_sem_script(self):
        svg = qr_code_svg("otpauth://totp/Vigent:ana?secret=JBSWY3DPEHPK3PXP&issuer=Vigent")
        self.assertTrue(svg.startswith("<svg"))
        self.assertNotIn("<script", svg)

    def test_chave_legivel_em_blocos_de_quatro(self):
        self.assertEqual(chave_legivel("ABCDEFGHIJ"), "ABCD EFGH IJ")


# --- integração ---

@override_settings(TOTP_CHAVES=[CHAVE])
class CenarioTotp(TestCase):

    def setUp(self):
        self.enviar_codigo = patch("contas.services.enviar_codigo_verificacao").start()
        self.addCleanup(patch.stopall)
        self.usuario = Usuario.objects.create_user(
            matricula="T001", email="ana@nortex.com.br", nome="Ana Colaboradora", password=SENHA,
            senha_provisoria=False, aceite_termo_vigente=True)

    def ativar_direto(self, usuario=None):
        segredo = gerar_segredo()
        AutenticadorTOTP.objects.create(usuario=usuario or self.usuario,
                                        segredo_cifrado=cifrar(segredo))
        return segredo

    def entrar_com_senha(self):
        return self.client.post(reverse("contas:login"),
                                {"email": "ana@nortex.com.br", "senha": SENHA})

    def digitar(self, codigo):
        return self.client.post(reverse("contas:verificar_codigo"), {"codigo": codigo})

    def logado(self):
        return "_auth_user_id" in self.client.session


class AtivacaoTest(CenarioTotp):

    def setUp(self):
        super().setUp()
        self.client.force_login(self.usuario)

    def abrir_ativacao(self):
        resposta = self.client.get(reverse("contas:totp_ativar"))
        return resposta, resposta.context["chave"].replace(" ", "")

    def test_meus_dados_oferece_a_ativacao(self):
        resposta = self.client.get(reverse("contas:meus_dados"))
        self.assertContains(resposta, "Autenticação em duas etapas")
        self.assertContains(resposta, reverse("contas:totp_ativar"))

    def test_tela_mostra_qr_code_svg_e_a_chave_e_mantem_o_segredo_ao_recarregar(self):
        resposta, segredo = self.abrir_ativacao()
        self.assertContains(resposta, "<svg")
        self.assertContains(resposta, chave_legivel(segredo))
        _, de_novo = self.abrir_ativacao()
        self.assertEqual(de_novo, segredo)
        self.assertFalse(AutenticadorTOTP.objects.exists())   # nada gravado antes de confirmar

    def test_codigo_certo_ativa_e_registra_no_log(self):
        _, segredo = self.abrir_ativacao()
        with relogio():
            resposta = self.client.post(reverse("contas:totp_ativar"),
                                        {"codigo": codigo_no_passo(segredo, PASSO)})
        self.assertRedirects(resposta, reverse("contas:meus_dados"))
        autenticador = AutenticadorTOTP.objects.get(usuario=self.usuario)
        self.assertEqual(autenticador.segredo, segredo)
        self.assertEqual(autenticador.ultimo_passo, PASSO)
        self.assertTrue(LogSistema.objects.filter(
            evento="Autenticação em duas etapas ativada", usuario=self.usuario).exists())
        self.assertNotIn("ativacao_totp", self.client.session)

    def test_codigo_errado_nao_ativa(self):
        _, segredo = self.abrir_ativacao()
        with relogio():
            resposta = self.client.post(reverse("contas:totp_ativar"),
                                        {"codigo": codigo_errado(codigo_no_passo(segredo, PASSO))})
        self.assertContains(resposta, "Código incorreto.")
        self.assertFalse(AutenticadorTOTP.objects.exists())

    def test_qr_code_vencido_nao_ativa(self):
        _, segredo = self.abrir_ativacao()
        sessao = self.client.session
        sessao["ativacao_totp"]["ate"] = 0
        sessao.save()
        with relogio():
            resposta = self.client.post(reverse("contas:totp_ativar"),
                                        {"codigo": codigo_no_passo(segredo, PASSO)})
        self.assertContains(resposta, "expirou")
        self.assertFalse(AutenticadorTOTP.objects.exists())

    def test_quem_ja_ativou_volta_para_meus_dados(self):
        self.ativar_direto()
        self.assertRedirects(self.client.get(reverse("contas:totp_ativar")),
                             reverse("contas:meus_dados"))

    @override_settings(TOTP_CHAVES=[])
    def test_sem_chave_configurada_a_ativacao_fica_indisponivel(self):
        self.assertContains(self.client.get(reverse("contas:meus_dados")), "indisponível")
        self.assertRedirects(self.client.get(reverse("contas:totp_ativar")),
                             reverse("contas:meus_dados"))
        self.assertNotIn("ativacao_totp", self.client.session)


class SegredoNuncaEmTextoClaroTest(CenarioTotp):

    def textos_do_banco(self):
        """Tudo o que poderia guardar o segredo: o autenticador, as sessões e o log."""
        textos = [json.dumps(list(AutenticadorTOTP.objects.values()), default=str)]
        for sessao in Session.objects.all():
            textos += [sessao.session_data, json.dumps(sessao.get_decoded(), default=str)]
        textos += list(LogSistema.objects.values_list("detalhe", flat=True))
        return "\n".join(textos)

    def test_segredo_nao_aparece_no_banco_nem_durante_nem_depois_da_ativacao(self):
        self.client.force_login(self.usuario)
        resposta = self.client.get(reverse("contas:totp_ativar"))
        segredo = resposta.context["chave"].replace(" ", "")
        self.assertNotIn(segredo, self.textos_do_banco())   # QR Code na tela, ainda sem ativar

        with relogio():
            self.client.post(reverse("contas:totp_ativar"), {"codigo": codigo_no_passo(segredo, PASSO)})
        autenticador = AutenticadorTOTP.objects.get(usuario=self.usuario)
        self.assertNotIn(segredo, self.textos_do_banco())
        self.assertEqual(decifrar(autenticador.segredo_cifrado), segredo)

    def test_segredo_nao_aparece_no_banco_depois_do_login(self):
        segredo = self.ativar_direto()
        self.entrar_com_senha()
        with relogio():
            self.digitar(codigo_no_passo(segredo, PASSO))
        self.assertTrue(self.logado())
        self.assertNotIn(segredo, self.textos_do_banco())


class LoginPeloAplicativoTest(CenarioTotp):

    def setUp(self):
        super().setUp()
        self.segredo = self.ativar_direto()

    def test_senha_certa_pede_o_codigo_do_aplicativo_sem_enviar_email(self):
        resposta = self.entrar_com_senha()
        self.assertRedirects(resposta, reverse("contas:verificar_codigo"))
        self.enviar_codigo.assert_not_called()
        self.assertFalse(CodigoVerificacao.objects.exists())
        tela = self.client.get(reverse("contas:verificar_codigo"))
        self.assertContains(tela, "aplicativo autenticador")
        self.assertNotContains(tela, "Reenviar código")
        self.assertContains(tela, "Procure o setor de RH")

    def test_codigo_certo_entra_e_registra_o_meio(self):
        self.entrar_com_senha()
        with relogio():
            resposta = self.digitar(codigo_no_passo(self.segredo, PASSO))
        self.assertRedirects(resposta, reverse("core:inicio"), fetch_redirect_response=False)
        self.assertTrue(self.logado())
        log = LogSistema.objects.filter(evento="Login realizado", usuario=self.usuario).get()
        self.assertIn("aplicativo autenticador", log.detalhe)

    def test_tolerancia_de_uma_janela_para_cada_lado(self):
        for desvio in (-1, 1):
            with self.subTest(desvio=desvio):
                self.client.logout()
                AutenticadorTOTP.objects.update(ultimo_passo=None)
                self.entrar_com_senha()
                with relogio():
                    self.digitar(codigo_no_passo(self.segredo, PASSO + desvio))
                self.assertTrue(self.logado())

    def test_duas_janelas_de_distancia_nao_entra(self):
        validos = {codigo_no_passo(self.segredo, PASSO + d) for d in (-1, 0, 1)}
        codigo = codigo_no_passo(self.segredo, PASSO - 2)
        if codigo in validos:   # coincidência rara entre passos
            return
        self.entrar_com_senha()
        with relogio():
            resposta = self.digitar(codigo)
        self.assertContains(resposta, "Código incorreto. Tentativas restantes: 4.")
        self.assertFalse(self.logado())

    def test_codigo_errado_informa_tentativas_restantes(self):
        self.entrar_com_senha()
        with relogio():
            resposta = self.digitar(codigo_errado(codigo_no_passo(self.segredo, PASSO)))
        self.assertContains(resposta, "Código incorreto. Tentativas restantes: 4.")
        self.assertFalse(self.logado())

    def test_mesmo_codigo_nao_vale_duas_vezes_na_janela(self):
        codigo = codigo_no_passo(self.segredo, PASSO)
        self.entrar_com_senha()
        with relogio():
            self.digitar(codigo)
        self.assertTrue(self.logado())

        self.client.logout()
        self.entrar_com_senha()
        with relogio():
            resposta = self.digitar(codigo)
        self.assertContains(resposta, "Este código já foi usado.")
        self.assertFalse(self.logado())

    def test_cinco_erros_bloqueiam_o_aplicativo_mesmo_com_o_codigo_certo(self):
        certo = codigo_no_passo(self.segredo, PASSO)
        self.entrar_com_senha()
        with relogio():
            for _ in range(5):
                resposta = self.digitar(codigo_errado(certo))
            self.assertContains(resposta, "bloqueado após 5 tentativas incorretas")
            resposta = self.digitar(certo)
        self.assertContains(resposta, "bloqueado após 5 tentativas incorretas")
        self.assertFalse(self.logado())
        self.assertTrue(LogSistema.objects.filter(
            evento="Aplicativo autenticador bloqueado", nivel=LogSistema.Nivel.WARN).exists())

        # passado o bloqueio, o código certo volta a valer
        AutenticadorTOTP.objects.update(bloqueado_ate=timezone.now() - timedelta(seconds=1))
        with relogio():
            self.digitar(certo)
        self.assertTrue(self.logado())

    def test_sem_chave_configurada_nao_cai_no_email(self):
        with override_settings(TOTP_CHAVES=[]):
            self.entrar_com_senha()
            with relogio():
                resposta = self.digitar(codigo_no_passo(self.segredo, PASSO))
        self.enviar_codigo.assert_not_called()
        self.assertContains(resposta, "Procure o setor de RH.")
        self.assertFalse(self.logado())
        self.assertTrue(LogSistema.objects.filter(
            evento="Aplicativo autenticador indisponível", nivel=LogSistema.Nivel.ERRO).exists())


class UmMeioSoPorContaTest(CenarioTotp):
    """Quem ativou o aplicativo não recebe nem usa código por e-mail no login."""

    def setUp(self):
        super().setUp()
        self.segredo = self.ativar_direto()
        self.entrar_com_senha()

    def test_pedido_de_codigo_por_email_e_recusado(self):
        resposta = self.client.post(reverse("contas:verificar_codigo"), {"reenviar": "1"})
        self.assertContains(resposta, "o código não é enviado por e-mail")
        self.enviar_codigo.assert_not_called()
        self.assertFalse(CodigoVerificacao.objects.exists())

    def test_codigo_por_email_pendente_nao_vale(self):
        # código de e-mail gerado antes da ativação (ou pela redefinição de senha)
        _, codigo = gerar_codigo_verificacao(self.usuario)
        with relogio():
            self.digitar(codigo)
        self.assertFalse(self.logado())

    def test_bloqueio_nao_oferece_o_email(self):
        certo = codigo_no_passo(self.segredo, PASSO)
        with relogio():
            for _ in range(5):
                resposta = self.digitar(codigo_errado(certo))
        self.assertContains(resposta, "bloqueado após 5 tentativas incorretas")
        self.assertNotContains(resposta, "por e-mail.")
        self.enviar_codigo.assert_not_called()

    def test_sem_aplicativo_o_login_continua_pelo_email(self):
        AutenticadorTOTP.objects.all().delete()
        self.client.logout()
        self.entrar_com_senha()
        self.enviar_codigo.assert_called_once()
        self.digitar(self.enviar_codigo.call_args.args[1])
        self.assertTrue(self.logado())


class ResetPeloRhTest(CenarioTotp):

    def setUp(self):
        super().setUp()
        self.ativar_direto()
        self.rh = Usuario.objects.create_user(
            matricula="T009", email="rh@nortex.com.br", nome="Rita RH", password=SENHA,
            grupo=Usuario.Grupo.RH, senha_provisoria=False, aceite_termo_vigente=True)
        self.url = reverse("contas:resetar_autenticador", args=[self.usuario.pk])

    def test_tela_de_edicao_oferece_o_reset_so_para_quem_usa_o_aplicativo(self):
        self.client.force_login(self.rh)
        editar = reverse("contas:editar", args=[self.usuario.pk])
        self.assertContains(self.client.get(editar), self.url)
        AutenticadorTOTP.objects.all().delete()
        self.assertNotContains(self.client.get(editar), self.url)

    def test_rh_reseta_e_o_login_volta_ao_email(self):
        self.client.force_login(self.rh)
        resposta = self.client.post(self.url, follow=True)
        self.assertContains(resposta, "resetada")
        self.assertFalse(AutenticadorTOTP.objects.exists())
        log = LogSistema.objects.get(evento="Autenticação em duas etapas resetada pelo RH")
        self.assertEqual((log.nivel, log.usuario), (LogSistema.Nivel.WARN, self.rh))
        self.assertIn("T001", log.detalhe)

        self.client.logout()
        self.entrar_com_senha()
        self.enviar_codigo.assert_called_once()

    def test_sem_aplicativo_nao_ha_o_que_resetar(self):
        AutenticadorTOTP.objects.all().delete()
        self.client.force_login(self.rh)
        resposta = self.client.post(self.url, follow=True)
        self.assertContains(resposta, "não usa o aplicativo autenticador")
        self.assertFalse(LogSistema.objects.filter(
            evento="Autenticação em duas etapas resetada pelo RH").exists())

    def test_colaborador_nao_reseta(self):
        outro = Usuario.objects.create_user(
            matricula="T002", email="bruno@nortex.com.br", nome="Bruno", password=SENHA,
            senha_provisoria=False, aceite_termo_vigente=True)
        self.client.force_login(outro)
        self.client.post(self.url)
        self.assertTrue(AutenticadorTOTP.objects.exists())

    def test_get_nao_reseta(self):
        self.client.force_login(self.rh)
        self.client.get(self.url)
        self.assertTrue(AutenticadorTOTP.objects.exists())


class DesativacaoTest(CenarioTotp):

    def setUp(self):
        super().setUp()
        self.segredo = self.ativar_direto()
        self.client.force_login(self.usuario)

    def desativar(self, **dados):
        return self.client.post(reverse("contas:totp_desativar"), dados, follow=True)

    def test_com_a_senha_atual(self):
        resposta = self.desativar(senha=SENHA)
        self.assertContains(resposta, "Autenticação em duas etapas desativada.")
        self.assertFalse(AutenticadorTOTP.objects.exists())
        log = LogSistema.objects.get(evento="Autenticação em duas etapas desativada")
        self.assertEqual(log.nivel, LogSistema.Nivel.WARN)
        self.assertIn("senha", log.detalhe)

    def test_com_um_codigo_valido(self):
        with relogio():
            self.desativar(codigo=codigo_no_passo(self.segredo, PASSO))
        self.assertFalse(AutenticadorTOTP.objects.exists())

    def test_senha_errada_nao_desativa(self):
        resposta = self.desativar(senha="errada")
        self.assertContains(resposta, "Senha incorreta.")
        self.assertTrue(AutenticadorTOTP.objects.exists())

    def test_codigo_errado_nao_desativa(self):
        with relogio():
            resposta = self.desativar(codigo=codigo_errado(codigo_no_passo(self.segredo, PASSO)))
        self.assertContains(resposta, "Código incorreto.")
        self.assertTrue(AutenticadorTOTP.objects.exists())

    def test_sem_senha_e_sem_codigo_nao_desativa(self):
        resposta = self.desativar()
        self.assertContains(resposta, "Informe a senha atual ou um código do aplicativo.")
        self.assertTrue(AutenticadorTOTP.objects.exists())

    def test_get_nao_desativa(self):
        self.assertRedirects(self.client.get(reverse("contas:totp_desativar")),
                             reverse("contas:meus_dados"))
        self.assertTrue(AutenticadorTOTP.objects.exists())

    def test_cada_um_so_desativa_o_proprio(self):
        outro = Usuario.objects.create_user(
            matricula="T002", email="bruno@nortex.com.br", nome="Bruno", password=SENHA,
            senha_provisoria=False, aceite_termo_vigente=True)
        self.client.force_login(outro)
        self.desativar(senha=SENHA)
        self.assertTrue(AutenticadorTOTP.objects.filter(usuario=self.usuario).exists())

    def test_depois_de_desativar_o_login_volta_ao_email(self):
        self.desativar(senha=SENHA)
        self.client.logout()
        self.entrar_com_senha()
        self.enviar_codigo.assert_called_once()


class TrocaDeChaveEDesligamentoTest(CenarioTotp):

    def test_rotacao_recifra_com_a_chave_nova(self):
        segredo = self.ativar_direto()   # cifrado com CHAVE
        with override_settings(TOTP_CHAVES=[OUTRA_CHAVE, CHAVE]):
            call_command("rotacionar_chaves_totp", stdout=StringIO())
        with override_settings(TOTP_CHAVES=[OUTRA_CHAVE]):   # a antiga já pode sair
            self.assertEqual(AutenticadorTOTP.objects.get().segredo, segredo)

    def test_desligamento_apaga_o_autenticador(self):
        rh = Usuario.objects.create_user(
            matricula="T009", email="rh@nortex.com.br", nome="Rita RH", password=SENHA,
            grupo=Usuario.Grupo.RH, senha_provisoria=False, aceite_termo_vigente=True)
        self.ativar_direto()
        remover_colaborador(self.usuario, rh)
        self.assertFalse(AutenticadorTOTP.objects.exists())
