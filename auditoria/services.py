"""Gravação centralizada da trilha de auditoria (RF-27 a RF-29, RN-23, RN-24, RN-35).

Toda escrita em LogSistema, RegistroAcesso, EmailEnviado e ExecucaoRotina passa por aqui.

Dependências: só os models de auditoria. Este é o service de base: os services dos
outros apps importam daqui, e este arquivo não importa nenhum outro service.
"""
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from auditoria.models import EmailEnviado, ExecucaoRotina, LogSistema, RegistroAcesso


def registrar(nivel, evento, detalhe="", usuario=None, ip=None):
    return LogSistema.objects.create(
        nivel=nivel, evento=evento, detalhe=detalhe, usuario=usuario, ip=ip
    )


def registrar_acesso(identificacao, evento, grupo, ip, resultado):
    """RF-29 - tentativa de autenticação ou acesso negado."""
    return RegistroAcesso.objects.create(
        identificacao=identificacao, evento=evento, grupo=grupo, ip=ip, resultado=resultado)


def registrar_email(tipo, destinatario, assunto, corpo, entregue, erro=""):
    """RF-28 - correspondência disparada, com o conteúdo preservado para consulta."""
    return EmailEnviado.objects.create(
        tipo=tipo, destinatario=destinatario, assunto=assunto, corpo=corpo,
        entregue=entregue, erro=erro)


def registrar_execucao_rotina(rotina, duracao_seg, avaliados, notificados, ignorados, sucesso):
    """Resultado de uma execução das rotinas diárias."""
    return ExecucaoRotina.objects.create(
        rotina=rotina, duracao_seg=duracao_seg, avaliados=avaliados,
        notificados=notificados, ignorados=ignorados, sucesso=sucesso)


ROTINAS_DIARIAS = ("verificar_vencimentos", "expurgar_reidentificacoes")


def rotinas_atrasadas(agora=None):
    """RN-35 - rotinas diárias sem execução bem-sucedida dentro do prazo
    (VIGENT["HORAS_ALERTA_ROTINAS"]).

    Segunda camada do monitoramento, independente do serviço externo: se o Cron Job parar,
    o painel do RH mostra o alerta. Devolve [(rotina, última execução ok ou None)].
    """
    agora = agora or timezone.now()
    limite = agora - timedelta(hours=settings.VIGENT["HORAS_ALERTA_ROTINAS"])
    atrasadas = []
    for rotina in ROTINAS_DIARIAS:
        ultima = (ExecucaoRotina.objects.filter(rotina=rotina, sucesso=True)
                  .order_by("-data_hora").values_list("data_hora", flat=True).first())
        if ultima is None or ultima < limite:
            atrasadas.append((rotina, ultima))
    return atrasadas
