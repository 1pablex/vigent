"""Registro de e-mails enviados na auditoria."""
from unittest.mock import patch

from django.test import TestCase, override_settings

from auditoria.models import EmailEnviado, LogSistema
from core.correio import _enviar


@override_settings(BREVO_API_KEY="chave-falsa", DEFAULT_FROM_EMAIL="remetente@example.com")
class ErroLongoDoEnvioTest(TestCase):
    """O Brevo pode devolver uma mensagem de erro longa. O envio corta em 500 caracteres e o
    campo precisa comportar esse tamanho: com 200, o PostgreSQL recusava a gravação
    (DataError) e o registro da falha se perdia."""

    def test_falha_com_mensagem_longa_fica_registrada_inteira_ate_500(self):
        with patch("core.correio.Brevo", side_effect=RuntimeError("x" * 800)):
            registro = _enviar("pessoa@example.com", "Assunto", "Corpo", "teste")

        registro.refresh_from_db()
        self.assertFalse(registro.entregue)
        self.assertEqual(len(registro.erro), 500)
        self.assertEqual(EmailEnviado._meta.get_field("erro").max_length, 500)
        self.assertTrue(LogSistema.objects.filter(evento="Falha no envio de e-mail").exists())
