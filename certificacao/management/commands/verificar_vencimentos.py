"""Verifica certificados próximos do vencimento e envia alerta por e-mail.
RF-12, RF-13, RN-11 (idempotencia), RN-12 (vencido não notifica de novo)."""
import time

from django.conf import settings
from django.core.management.base import BaseCommand

from auditoria.models import LogSistema
from auditoria.services import registrar, registrar_execucao_rotina
from certificacao.models import NotificacaoEnviada
from certificacao.services import certificados_monitorados
from core.correio import enviar_alerta_vencimento


def marcos_dias():
    """Marcos de aviso, do maior para o menor: o primeiro é VIGENT["DIAS_ALERTA_VENCIMENTO"]."""
    alerta = settings.VIGENT["DIAS_ALERTA_VENCIMENTO"]
    return sorted({alerta, *(m for m in (15, 7) if m < alerta)}, reverse=True)


def marco_devido(dias, marcos):
    """Menor marco maior ou igual aos dias restantes, ou None se ainda não chegou a nenhum.

    Não depende do dia exato: se a rotina falhar no dia 30 e voltar no dia 28, o
    certificado ainda está na janela do marco de 30 e o aviso sai (RN-11 evita repetir).
    """
    if dias < 0:
        return None   # RN-12 vencido não gera notificação nova
    alcancados = [m for m in marcos if m >= dias]
    return min(alcancados) if alcancados else None


class Command(BaseCommand):
    help = "Verifica vencimentos e envia alertas nos marcos de aviso (padrão 30/15/7 dias)."

    def handle(self, *args, **options):
        inicio = time.monotonic()
        avaliados = notificados = ignorados = 0
        sucesso = True
        marcos = marcos_dias()

        for cert in certificados_monitorados():   # só contas ativas e cursos exigidos (RN-02)
            avaliados += 1
            dias = cert.dias_para_vencer
            marco = marco_devido(dias, marcos)
            if marco is None:
                continue

            if NotificacaoEnviada.objects.filter(certificado=cert, marco_dias=marco).exists():
                ignorados += 1   # RN-11 notificado nesse marco
                continue

            try:
                enviar_alerta_vencimento(cert.usuario, cert, dias)
                NotificacaoEnviada.objects.create(certificado=cert, marco_dias=marco)
                notificados += 1
            except Exception as exc:
                sucesso = False
                registrar(LogSistema.Nivel.ERRO, "Falha ao notificar vencimento",
                          f"{cert.usuario.email} - {cert.curso.nome} - {exc}"[:500])

        duracao = time.monotonic() - inicio
        registrar_execucao_rotina(
            rotina="verificar_vencimentos", duracao_seg=round(duracao, 2),
            avaliados=avaliados, notificados=notificados,
            ignorados=ignorados, sucesso=sucesso,
        )
        self.stdout.write(self.style.SUCCESS(
            f"Avaliados: {avaliados} | Notificados: {notificados} | Ignorados: {ignorados}"))
