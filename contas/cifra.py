"""Cifra do segredo do aplicativo autenticador (TOTP), com chave própria.

O segredo precisa voltar ao valor original para calcular os códigos, então não pode
ser guardado em hash como a senha: ele é cifrado com Fernet (AES com HMAC, que também
detecta adulteração). As chaves vêm de TOTP_CHAVES, fora do banco e independentes da
SECRET_KEY. A primeira chave da lista cifra; todas decifram, o que permite trocar a
chave sem perder ninguém (manage.py rotacionar_chaves_totp).
"""
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings


class CifraIndisponivelError(Exception):
    """TOTP_CHAVES vazia ou inválida, ou valor cifrado com chave que saiu da lista."""


def _cifrador():
    chaves = settings.TOTP_CHAVES
    if not chaves:
        raise CifraIndisponivelError("TOTP_CHAVES não configurada.")
    try:
        return MultiFernet([Fernet(chave) for chave in chaves])
    except (TypeError, ValueError) as erro:
        raise CifraIndisponivelError("TOTP_CHAVES tem chave em formato inválido.") from erro


def cifra_disponivel():
    """Há chave válida para cifrar e decifrar segredos."""
    try:
        _cifrador()
    except CifraIndisponivelError:
        return False
    return True


def cifrar(texto):
    return _cifrador().encrypt(texto.encode()).decode()


def decifrar(cifrado):
    try:
        return _cifrador().decrypt(cifrado.encode()).decode()
    except InvalidToken as erro:
        raise CifraIndisponivelError("Valor cifrado com chave que não está em TOTP_CHAVES.") from erro


def recifrar(cifrado):
    """Cifra de novo com a chave atual (a primeira da lista)."""
    try:
        return _cifrador().rotate(cifrado.encode()).decode()
    except InvalidToken as erro:
        raise CifraIndisponivelError("Valor cifrado com chave que não está em TOTP_CHAVES.") from erro
