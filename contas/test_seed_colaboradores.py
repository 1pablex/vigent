"""Comando carregar_dados_colaboradores: trava de produção e senhas das contas criadas."""
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from contas.models import Usuario

RH = "ricardo.lima@nortex.com.br"


def rodar(*args):
    saida = StringIO()
    call_command("carregar_dados_colaboradores", *args, stdout=saida)
    return saida.getvalue()


class SeedColaboradoresTest(TestCase):

    @override_settings(DEBUG=False)
    def test_deve_recusar_rodar_em_producao_sem_permissao_explicita(self):
        # Act / Assert
        with self.assertRaises(CommandError):
            rodar()
        self.assertFalse(Usuario.objects.exists())

    @override_settings(DEBUG=True)
    def test_deve_usar_as_senhas_fixas_em_desenvolvimento(self):
        # Act
        rodar()

        # Assert
        rh = Usuario.objects.get(email=RH)
        self.assertTrue(rh.check_password("123456"))
        self.assertFalse(rh.senha_provisoria)

    @override_settings(DEBUG=False)
    def test_deve_gerar_senhas_aleatorias_e_provisorias_em_producao(self):
        # Act
        saida = rodar("--permitir-producao")

        # Assert: nenhuma senha fixa do repositório vale, e todas pedem troca no 1º acesso
        usuarios = Usuario.objects.all()
        self.assertEqual(usuarios.count(), 3)
        for usuario in usuarios:
            with self.subTest(email=usuario.email):
                self.assertTrue(usuario.senha_provisoria)
                self.assertFalse(usuario.check_password("123456"))
                self.assertFalse(usuario.check_password("Nortex@2026"))
        self.assertEqual(saida.count("senha provisória:"), 3)
