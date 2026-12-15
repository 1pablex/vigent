"""Tratamento de exceções da API REST (/api/v1/).

O 429 do throttle do DRF (120/min por usuário) sai no mesmo JSON padronizado do rate
limit das telas (contas/limites.py) e fica registrado nos acessos. Os demais erros
seguem o formato padrão do DRF.
"""
import math

from rest_framework.exceptions import Throttled
from rest_framework.views import exception_handler

from contas.limites import corpo_limite_excedido, registrar_excesso, usuario_logado


def tratar_excecao(exc, context):
    resposta = exception_handler(exc, context)
    if isinstance(exc, Throttled) and resposta is not None:
        request = context["request"]
        espera = max(1, math.ceil(exc.wait or 60))
        resposta.data = corpo_limite_excedido(espera)
        registrar_excesso(request, "api", usuario_logado(request), espera)
    return resposta
