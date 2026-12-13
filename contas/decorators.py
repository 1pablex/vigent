"""Controle de acesso por perfil nas views.

O login já é exigido em todas as telas pelo LoginRequiredMiddleware; as telas de
entrada são liberadas com @login_not_required. Este decorador acrescenta a checagem
do perfil RH, conferida no servidor.
"""
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect


def rh_obrigatorio(view):
    """Só o RH entra; o colaborador volta para os seus treinamentos."""
    @login_required
    @wraps(view)
    def _view(request, *args, **kwargs):
        if not request.user.e_rh:
            return redirect("treinamentos:inicio")
        return view(request, *args, **kwargs)
    return _view
