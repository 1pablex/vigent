import re
from html import escape

from brevo import Brevo
from brevo.core.api_error import ApiError
from brevo.transactional_emails import (
    SendTransacEmailRequestSender,
    SendTransacEmailRequestToItem,
)
from django.conf import settings
from django.urls import reverse

from auditoria.models import LogSistema
from auditoria.services import registrar, registrar_email

DOMINIO_SEM_ENTREGA = ".invalid"   # RFC 2606: reservado, nunca existe na internet
MASCARA = "******"
TIPO_SENHA_REENVIADA = "Senha provisória reenviada"   # contado no teto de reenvios


def _html(corpo_texto):
    """Corpo em HTML: o texto é escapado (um nome com tags não vira HTML) e cada
    endereço http(s) vira um link clicável."""
    seguro = escape(corpo_texto)
    com_links = re.sub(r"(https?://[^\s<]+)", r'<a href="\1">\1</a>', seguro)
    return f"<pre style='font-family:inherit;white-space:pre-wrap'>{com_links}</pre>"


def _link(nome_rota):
    """Endereço completo de uma tela do Vigent, para colocar no e-mail."""
    return settings.SITE_URL.rstrip("/") + reverse(nome_rota)


def _enviar(destinatario, assunto, corpo_texto, tipo, segredo=None):
    """Envia pelo Brevo e registra na auditoria.

    `segredo` (código de verificação ou senha provisória) vai no e-mail ao titular, mas
    é mascarado no registro da auditoria: o banco nunca guarda credencial em texto.
    """
    corpo_auditoria = corpo_texto.replace(segredo, MASCARA) if segredo else corpo_texto
    if segredo and settings.DEBUG:
        # Só em desenvolvimento: permite entrar sem chave do Brevo, lendo no terminal.
        print(f"[DEBUG] {tipo} para {destinatario}: {segredo}")
    if destinatario.lower().endswith(DOMINIO_SEM_ENTREGA):
        # Contas de demonstração: o e-mail fica registrado na auditoria, mas não sai
        # pelo Brevo (não gasta cota nem prejudica a reputação do remetente).
        return registrar_email(tipo, destinatario, assunto, corpo_auditoria, entregue=False,
                               erro="Endereço de demonstração (.invalid): envio não realizado.")
    erro = ""
    try:
        cliente = Brevo(api_key=settings.BREVO_API_KEY)
        cliente.transactional_emails.send_transac_email(
            subject=assunto,
            html_content=_html(corpo_texto),
            sender=SendTransacEmailRequestSender(
                name="Vigent", email=settings.DEFAULT_FROM_EMAIL),
            to=[SendTransacEmailRequestToItem(email=destinatario)],
        )
        entregue = True
    except ApiError as exc:
        entregue = False
        erro = f"[{exc.status_code}] {exc.body}"[:500]
        registrar(LogSistema.Nivel.ERRO, "Falha no envio de e-mail",
                  f"{destinatario} - [{exc.status_code}] {exc.body}"[:500])
    except Exception as exc:
        entregue = False
        erro = str(exc)[:500]
        registrar(LogSistema.Nivel.ERRO, "Falha no envio de e-mail",
                  f"{destinatario} - {exc}"[:500])
    return registrar_email(tipo, destinatario, assunto, corpo_auditoria, entregue, erro)


def enviar_primeiro_acesso(usuario, senha_provisoria):
    """RN-19 - a credencial trafega apenas para o titular."""
    assunto = "Suas credenciais de acesso ao Vigent"
    corpo = (
        f"Olá, {usuario.get_short_name()}.\n\n"
        f"Sua conta no Vigent foi criada. Use as credenciais abaixo no "
        f"primeiro acesso:\n\n"
        f"Matrícula: {usuario.matricula}\n"
        f"E-mail: {usuario.email}\n"
        f"Senha provisória: {senha_provisoria}\n\n"
        f"Acesse o Vigent em: {_link('contas:login')}\n\n"
        f"Essa senha é de uso único - o sistema vai pedir que você defina "
        f"uma senha pessoal ao entrar.\n\n{_aviso_validade()}"
    )
    return _enviar(usuario.email, assunto, corpo, "Primeiro acesso", segredo=senha_provisoria)


def enviar_nova_senha_provisoria(usuario, senha_provisoria):
    """RN-26 - reenvio da senha provisória expirada; a credencial trafega só para o titular."""
    assunto = "Sua nova senha provisória do Vigent"
    corpo = (
        f"Olá, {usuario.get_short_name()}.\n\n"
        f"Geramos uma nova senha provisória para a sua conta no Vigent. A anterior "
        f"deixou de valer.\n\n"
        f"E-mail: {usuario.email}\n"
        f"Senha provisória: {senha_provisoria}\n\n"
        f"Acesse o Vigent em: {_link('contas:login')}\n\n"
        f"No primeiro acesso o sistema vai pedir que você defina uma senha pessoal.\n\n"
        f"{_aviso_validade()} Se você não pediu uma nova senha, procure o setor de RH."
    )
    return _enviar(usuario.email, assunto, corpo, TIPO_SENHA_REENVIADA,
                   segredo=senha_provisoria)


def _aviso_validade():
    horas = settings.VIGENT["VALIDADE_SENHA_PROVISORIA_HORAS"]
    return f"Atenção: a senha provisória vale por {horas} horas a partir do envio deste e-mail."


def enviar_codigo_verificacao(usuario, codigo):
    """RN-25 - segundo fator de autenticação."""
    assunto = "Seu código de verificação Vigent"
    corpo = (
        f"Olá, {usuario.get_short_name()}.\n\n"
        f"Seu código de verificação é: {codigo}\n\n"
        f"Ele é válido por 5 minutos e só pode ser usado uma vez. Se você não "
        f"tentou entrar no Vigent agora, ignore este e-mail."
    )
    return _enviar(usuario.email, assunto, corpo, "Código de verificação", segredo=codigo)

def enviar_codigo_troca_email(usuario, novo_email, codigo):
    """Confirmação da troca de e-mail: o código vai só para o endereço novo."""
    minutos = settings.VIGENT["VALIDADE_CODIGO_TROCA_EMAIL_MIN"]
    assunto = "Confirme o seu novo e-mail no Vigent"
    corpo = (
        f"Olá, {usuario.get_short_name()}.\n\n"
        f"Recebemos um pedido para que este passe a ser o e-mail de acesso da sua conta "
        f"no Vigent.\n\n"
        f"Código de confirmação: {codigo}\n\n"
        f"Ele vale por {minutos} minutos e só pode ser usado uma vez. Digite-o em: "
        f"{_link('contas:confirmar_email')}\n\n"
        f"Se você não reconhece este pedido, ignore este e-mail: o endereço só muda depois "
        f"da confirmação."
    )
    return _enviar(novo_email, assunto, corpo, "Confirmação de troca de e-mail", segredo=codigo)


def enviar_codigo_redefinicao(usuario, codigo):
    """Redefinição de senha - código enviado por e-mail."""
    assunto = "Redefinição de senha Vigent"
    corpo = (
        f"Olá, {usuario.get_short_name()}.\n\n"
        f"Recebemos uma solicitação para redefinir sua senha no Vigent.\n\n"
        f"Seu código de redefinição é: {codigo}\n\n"
        f"Ele é válido por 5 minutos e só pode ser usado uma vez. Se você não "
        f"solicitou essa redefinição, ignore este e-mail: sua senha continuará a mesma."
    )
    return _enviar(usuario.email, assunto, corpo, "Redefinição de senha", segredo=codigo)

def enviar_alerta_vencimento(usuario, certificado, dias):
    """RF-13 - alerta nos marcos de aviso antes do vencimento (padrão 30, 15 e 7 dias)."""
    assunto = f"Seu certificado vence em {dias} dias - Vigent"
    corpo = (
        f"Olá, {usuario.get_short_name()}.\n\n"
        f"Seu certificado do curso \"{certificado.curso.nome}\" vence em {dias} dias, "
        f"em {certificado.data_validade.strftime('%d/%m/%Y')}.\n\n"
        f"Acesse o Vigent para renovar o treinamento antes do vencimento."
    )
    return _enviar(usuario.email, assunto, corpo, "Alerta de vencimento")

def enviar_notificacao_reciclagem(usuario, curso):
    assunto = f"Treinamento vencido: {curso.nome} - Vigent"
    corpo = (
        f"Olá, {usuario.get_short_name()}.\n\n"
        f"Seu certificado do curso \"{curso.nome}\" venceu e precisa ser refeito.\n\n"
        f"Acesse o Vigent e conclua o treinamento novamente o quanto antes, "
        f"para manter sua conformidade em dia."
    )
    return _enviar(usuario.email, assunto, corpo, "Reciclagem solicitada")
