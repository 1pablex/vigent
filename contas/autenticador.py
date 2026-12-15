"""Cálculos do aplicativo autenticador (TOTP, RFC 6238), sem acesso ao banco.

O código de 6 dígitos não é sorteado nem gravado: o aplicativo e o servidor o calculam
a partir do mesmo segredo e do relógio, em passos de 30 segundos. Aqui ficam a geração
do segredo, a conferência do código (com tolerância de relógio) e o QR Code da ativação.
As regras com banco e auditoria ficam em contas/services.py.
"""
import hmac
import time

import pyotp
import qrcode
import qrcode.image.svg
from django.conf import settings

EMISSOR = "Vigent"     # nome que aparece no aplicativo
PASSO_SEG = 30
DIGITOS = 6


def gerar_segredo():
    """Segredo aleatório em base32 (160 bits), o formato que os aplicativos leem."""
    return pyotp.random_base32()


def passo_atual(agora=None):
    """Número do intervalo de 30 segundos em que estamos (contado desde 1970)."""
    return int((time.time() if agora is None else agora) // PASSO_SEG)


def passo_do_codigo(segredo, digitado, ultimo_passo=None, agora=None):
    """Passo de tempo em que o código digitado confere, ou None.

    Aceita a janela atual e VIGENT["TOTP_JANELAS_TOLERANCIA"] janelas antes e depois
    (relógio do celular adiantado ou atrasado). Passos até `ultimo_passo` não valem: um
    código já usado, ou mais antigo que ele, é recusado. A comparação é em tempo constante.
    """
    digitado = (digitado or "").strip()
    if len(digitado) != DIGITOS or not digitado.isdigit():
        return None
    totp = pyotp.TOTP(segredo, digits=DIGITOS, interval=PASSO_SEG)
    atual = passo_atual(agora)
    tolerancia = settings.VIGENT["TOTP_JANELAS_TOLERANCIA"]
    encontrado = None
    for passo in range(atual - tolerancia, atual + tolerancia + 1):
        confere = hmac.compare_digest(totp.generate_otp(passo), digitado)
        if confere and (ultimo_passo is None or passo > ultimo_passo):
            encontrado = passo
    return encontrado


def codigo_no_passo(segredo, passo):
    """Código esperado num passo (usado pelos testes)."""
    return pyotp.TOTP(segredo, digits=DIGITOS, interval=PASSO_SEG).generate_otp(passo)


def endereco_de_configuracao(segredo, conta):
    """Endereço otpauth:// que o aplicativo lê no QR Code."""
    return pyotp.TOTP(segredo, digits=DIGITOS, interval=PASSO_SEG).provisioning_uri(
        name=conta, issuer_name=EMISSOR)


def qr_code_svg(endereco):
    """QR Code em SVG gerado no servidor: sem serviço externo e sem JavaScript."""
    imagem = qrcode.make(endereco, image_factory=qrcode.image.svg.SvgPathImage,
                         box_size=10, border=2)
    return imagem.to_string(encoding="unicode")


def chave_legivel(segredo):
    """Segredo em blocos de 4 letras, para digitar no aplicativo sem o QR Code."""
    return " ".join(segredo[i:i + 4] for i in range(0, len(segredo), 4))
