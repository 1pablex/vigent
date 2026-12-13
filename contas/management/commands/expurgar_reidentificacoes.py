"""Exclui os dados originais de desligados após 90 dias no cofre (RN-35, LGPD art. 16)."""
import time

from django.core.management.base import BaseCommand

from auditoria.models import LogSistema
from auditoria.services import registrar, registrar_execucao_rotina
from contas.services import expurgar_reidentificacoes


class Command(BaseCommand):
    help = "Expurga do cofre de reidentificação os registros com prazo de 90 dias vencido."

    def handle(self, *args, **options):
        inicio = time.monotonic()
        avaliados = expurgados = 0
        sucesso = True
        try:
            avaliados, expurgados = expurgar_reidentificacoes()
        except Exception as exc:
            sucesso = False
            registrar(LogSistema.Nivel.ERRO, "Falha no expurgo de reidentificação", str(exc)[:500])

        # Na tabela de rotinas: avaliados = registros no cofre; ignorados = ainda dentro do prazo.
        registrar_execucao_rotina(
            rotina="expurgar_reidentificacoes",
            duracao_seg=round(time.monotonic() - inicio, 2),
            avaliados=avaliados, notificados=0,
            ignorados=avaliados - expurgados, sucesso=sucesso,
        )
        self.stdout.write(self.style.SUCCESS(
            f"No cofre: {avaliados} | Expurgados: {expurgados}"))
