"""Troca da chave que cifra os segredos do aplicativo autenticador (TOTP).

Passo a passo:
1. Gere uma chave nova:
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
2. Ponha a nova NA FRENTE em TOTP_CHAVES, mantendo a antiga: TOTP_CHAVES=nova,antiga
   (no Render: web service; o Cron Job lê do web service). Todos continuam entrando.
3. Rode este comando: os segredos passam a ser cifrados com a chave nova.
4. Tire a chave antiga de TOTP_CHAVES.
"""
from django.core.management.base import BaseCommand, CommandError

from contas.cifra import cifra_disponivel
from contas.services import rotacionar_chaves_totp


class Command(BaseCommand):
    help = "Cifra de novo os segredos do aplicativo autenticador com a primeira chave de TOTP_CHAVES."

    def handle(self, *args, **options):
        if not cifra_disponivel():
            raise CommandError("TOTP_CHAVES vazia ou com chave inválida: nada foi alterado.")
        recifrados, falhas = rotacionar_chaves_totp()
        self.stdout.write(self.style.SUCCESS(f"{recifrados} segredo(s) cifrado(s) com a chave atual."))
        if falhas:
            self.stdout.write(self.style.WARNING(
                f"{len(falhas)} segredo(s) sem chave válida na lista; essas contas entram pelo "
                "código por e-mail até reativar o aplicativo."))
