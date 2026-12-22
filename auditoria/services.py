"""Gravação centralizada da trilha de auditoria (RF-27 a RF-29, RN-23, RN-24, RN-35).

Toda escrita em LogSistema, RegistroAcesso, EmailEnviado e ExecucaoRotina passa por aqui,
assim como o mascaramento dos dados pessoais exibidos na auditoria e a pseudonimização da
trilha no desligamento (LGPD).

Dependências: só os models de auditoria. Este é o service de base: os services dos
outros apps importam daqui, e este arquivo não importa nenhum outro service.
"""
import ipaddress
import re
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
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


#LGPD - mascaramento dos dados pessoais exibidos na auditoria
def mascarar_nome(nome):
    """"Lucas Andrade" vira "Lu*** An*****": cada palavra mantém as duas primeiras letras."""
    return " ".join(p[:2] + "*" * (len(p) - 2) for p in (nome or "").split())


PARTICULAS_DO_NOME = {"da", "das", "de", "do", "dos", "e"}


def abreviar_nome(nome):
    """"Lucas Andrade" vira "Lucas A.": o primeiro nome fica inteiro e os demais viram a
    inicial ("Ana da Silva Souza" vira "Ana S. S."; as partículas "da", "de"... saem).
    Usado na lista de colaboradores do RH, que precisa reconhecer a pessoa de relance."""
    primeiro, *demais = (nome or "").split() or [""]
    iniciais = [p[0].upper() + "." for p in demais if p.lower() not in PARTICULAS_DO_NOME]
    return " ".join([primeiro, *iniciais])


def mascarar_email(email):
    """"lucas.andrade@nortex.com.br" vira "lu***@no****.com.br"."""
    local, _, dominio = (email or "").partition("@")
    if not dominio:
        return "***"
    primeiro, ponto, resto = dominio.partition(".")
    return f"{local[:2]}***@{primeiro[:2]}{'*' * (len(primeiro) - 2)}{ponto}{resto}"


def mascarar_ip(ip):
    """"192.168.1.45" vira "192.168.***.***"; no IPv6 ficam só os dois primeiros grupos."""
    try:
        endereco = ipaddress.ip_address(str(ip or "").strip())
    except ValueError:
        return "***"
    if endereco.version == 4:
        a, b, _, _ = str(endereco).split(".")
        return f"{a}.{b}.***.***"
    grupos = [format(int(g, 16), "x") for g in endereco.exploded.split(":")[:2]]
    return ":".join(grupos) + ":***" * 6


RE_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
RE_IPV6 = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")
RE_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?!\w|\.\d)")


def padrao_de_nomes(nomes):
    """Expressão que encontra os nomes informados como palavras inteiras (os mais longos
    primeiro, para "Ana Souza" ser mascarado inteiro antes de "Ana"). None se não houver."""
    nomes = sorted({n.strip() for n in nomes if n and n.strip()}, key=len, reverse=True)
    if not nomes:
        return None
    return re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, nomes)) + r")(?!\w)")


def _ip_mascarado(achado):
    try:
        ipaddress.ip_address(achado.group(0))
    except ValueError:
        return achado.group(0)   # parece IP mas não é (ex.: horário 10:30:15)
    return mascarar_ip(achado.group(0))


def mascarar_texto(texto, nomes=None):
    """Mascara e-mails, IPs e os nomes de `nomes` (padrao_de_nomes) dentro de um texto
    livre, como o detalhe do LogSistema. A matrícula fica visível: é a chave da
    rastreabilidade do RH."""
    if not texto:
        return texto
    texto = RE_EMAIL.sub(lambda m: mascarar_email(m.group(0)), texto)
    texto = RE_IPV6.sub(_ip_mascarado, texto)
    texto = RE_IPV4.sub(_ip_mascarado, texto)
    if nomes is not None:
        texto = nomes.sub(lambda m: mascarar_nome(m.group(0)), texto)
    return texto


#LGPD/RN-34 - pseudonimização da trilha de auditoria no desligamento
def _substituicoes(matricula, nomes, emails, pseudonimo, email_pseudonimo):
    """(trocas, contexto): a lista de (expressão, troca) que tira os dados originais de um
    texto da trilha e a expressão que reconhece um evento sobre o titular ("Matrícula X")."""
    trocas = [(re.compile(re.escape(e), re.IGNORECASE), email_pseudonimo) for e in emails]
    trocas += [(re.compile(rf"(?<!\w){re.escape(n)}(?!\w)"), pseudonimo) for n in nomes]
    if not matricula:
        return trocas, None
    m = re.escape(matricula)
    # Só em contexto ("Matrícula X", "→ X", "X - Nome"): trocar o número solto mudaria
    # também datas e quantidades do texto quando a matrícula é só de dígitos.
    contexto = re.compile(rf"(?i)(matr[ií]cula:?\s+|→\s*){m}(?![\w-])")
    trocas.append((contexto, lambda achado: achado.group(1) + pseudonimo))
    trocas.append((re.compile(rf"(?<![\w-]){m}(?= - )"), pseudonimo))
    return trocas, contexto


RE_CARGO = re.compile(r"Cargo: [^·\n]*")


def pseudonimizar_trilha(*, matricula, nome, email, pseudonimo, email_pseudonimo,
                         primeiro_nome="", outros_nomes=(), outros_emails=(), usuario_id=None,
                         modelos=None):
    """Troca e-mail, nome, matrícula e cargo do desligado pelo pseudônimo nos registros
    de auditoria, preservando o resto do evento. Roda em lote, dentro da transação de
    quem chama (o desligamento).

    - EmailEnviado: destinatário, assunto, corpo e erro das mensagens que citam o titular
      (nas enviadas a ele, o primeiro nome da saudação também sai).
    - RegistroAcesso: a identificação (e-mail digitado no login).
    - LogSistema: o detalhe dos eventos do titular ou que o citam; nos eventos sobre ele
      ("Matrícula X ..."), o trecho "Cargo: ..." vira "Cargo: (removido)".

    `outros_nomes`/`outros_emails` cobrem pseudônimos antigos. `modelos` permite à
    migration usar os models históricos. Devolve quantos registros mudaram em cada tabela.
    """
    log_model, email_model, acesso_model = modelos or (LogSistema, EmailEnviado, RegistroAcesso)
    emails = [e for e in (email, *outros_emails) if e]
    nomes = [n for n in (nome, *outros_nomes) if n]
    trocas, contexto_matricula = _substituicoes(matricula, nomes, emails, pseudonimo,
                                                email_pseudonimo)
    trocas_saudacao = ([(re.compile(rf"(?<!\w){re.escape(primeiro_nome)}(?!\w)"), pseudonimo)]
                       if primeiro_nome else [])

    def limpar(texto, extras=()):
        if not texto:
            return texto
        sobre_o_titular = contexto_matricula is not None and contexto_matricula.search(texto)
        for expressao, troca in (*trocas, *extras):
            texto = expressao.sub(troca, texto)
        if sobre_o_titular:
            texto = RE_CARGO.sub("Cargo: (removido)", texto)
        return texto

    def citam(campo):
        filtro = Q()
        for e in emails:
            filtro |= Q(**{f"{campo}__icontains": e})
        for valor in (*nomes, matricula):
            if valor:
                filtro |= Q(**{f"{campo}__contains": valor})
        return filtro

    filtro_log = citam("detalhe")
    if usuario_id is not None:
        filtro_log |= Q(usuario_id=usuario_id)
    logs = []
    for log in log_model.objects.filter(filtro_log).only("id", "detalhe").iterator():
        novo = limpar(log.detalhe)
        if novo != log.detalhe:
            log.detalhe = novo
            logs.append(log)
    log_model.objects.bulk_update(logs, ["detalhe"], batch_size=500)

    filtro_email = citam("corpo") | citam("assunto") | citam("erro")
    for e in emails:
        filtro_email |= Q(destinatario__iexact=e)
    mensagens = []
    campos = ("destinatario", "assunto", "corpo", "erro")
    consulta = email_model.objects.filter(filtro_email).only("id", *campos)
    for mensagem in consulta.iterator():
        antes = [getattr(mensagem, c) for c in campos]
        ao_titular = mensagem.destinatario.lower() in {e.lower() for e in emails}
        extras = trocas_saudacao if ao_titular else ()
        if ao_titular:
            mensagem.destinatario = email_pseudonimo
        mensagem.assunto = limpar(mensagem.assunto, extras)
        mensagem.corpo = limpar(mensagem.corpo, extras)
        mensagem.erro = limpar(mensagem.erro, extras)
        if [getattr(mensagem, c) for c in campos] != antes:
            mensagens.append(mensagem)
    email_model.objects.bulk_update(mensagens, list(campos), batch_size=500)

    filtro_acesso = Q(pk__in=[])
    for e in emails:
        filtro_acesso |= Q(identificacao__iexact=e)
    acessos = acesso_model.objects.filter(filtro_acesso).update(identificacao=email_pseudonimo)
    return {"logs": len(logs), "emails": len(mensagens), "acessos": acessos}
