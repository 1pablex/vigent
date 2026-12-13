from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render

from avaliacoes.services import corrigir_prova, registrar_reacao, solicitar_reciclagem, tem_reacao, tentativas
from certificacao.services import emitir_certificado
from contas.models import Usuario
from treinamentos.models import Curso
from treinamentos.services import curso_concluido, cursos_do_usuario

"""Avaliação de reação e prova de conhecimento."""

@login_required
def reacao(request, curso_id):
    curso = get_object_or_404(Curso, pk=curso_id)
    if curso not in cursos_do_usuario(request.user):
        return redirect("treinamentos:inicio")

    # RN-06 - só abre com todas as aulas concluídas
    if not curso_concluido(request.user, curso):
        messages.warning(request, "Conclua todas as aulas antes da avaliação de reação.")
        return redirect("treinamentos:curso", curso_id=curso.id)
    if tem_reacao(request.user, curso):
        return redirect("avaliacoes:prova", curso_id=curso.id)

    erro = None
    if request.method == "POST":
        try:
            didatica = int(request.POST.get("didatica") or 0)
            entendimento = int(request.POST.get("entendimento") or 0)
        except ValueError:
            didatica = entendimento = 0
        erro = registrar_reacao(request.user, curso, didatica, entendimento,
                                (request.POST.get("comentario") or "").strip())
        if erro is None:
            return redirect("avaliacoes:prova", curso_id=curso.id)

    return render(request, "avaliacoes/reacao.html",
                  {"curso": curso, "erro": erro, "etapa": 2, "escala": range(1, 11)})

@login_required
def prova(request, curso_id):
    curso = get_object_or_404(Curso, pk=curso_id)
    if curso not in cursos_do_usuario(request.user):
        return redirect("treinamentos:inicio")

    # RN-07 - a prova exige avaliação de reação registrada
    if not tem_reacao(request.user, curso):
        messages.warning(request, "Responda a avaliação de reação antes da prova.")
        return redirect("avaliacoes:reacao", curso_id=curso.id)

    prova = getattr(curso, "prova", None)
    if prova is None or not prova.questoes.exists():
        messages.error(request, "Este curso ainda não possui prova cadastrada.")
        return redirect("treinamentos:inicio")

    questoes = list(prova.questoes.prefetch_related("alternativas"))

    if request.method == "POST":
        marcadas = {str(q.id): request.POST.get(f"q{q.id}") for q in questoes}
        if any(v is None for v in marcadas.values()):
            return render(request, "avaliacoes/prova.html", {
                "curso": curso, "questoes": questoes, "etapa": 3,
                "tentativa": tentativas(request.user, curso) + 1,
                "erro": "Responda todas as questões antes de finalizar.",
                "marcadas": marcadas,
            })
        nota, aprovado, reciclou = corrigir_prova(request.user, curso, marcadas)
        certificado = None
        if aprovado:
            certificado = emitir_certificado(request.user, curso, nota)
        return render(request, "avaliacoes/resultado.html", {
            "curso": curso, "nota": nota, "aprovado": aprovado, "reciclou": reciclou,
            "certificado": certificado,
            "restantes": max(0, curso.max_tentativas - tentativas(request.user, curso)),
            "etapa": 3,
        })

    return render(request, "avaliacoes/prova.html", {
        "curso": curso, "questoes": questoes, "etapa": 3,
        "tentativa": tentativas(request.user, curso) + 1,
        "marcadas": {},
    })


# --- Painel do RH: reciclagem solicitada (rota em core/urls.py) ---
@login_required
def rh_solicitar_reciclagem(request, usuario_id, curso_id):
    """RF-11, RN-29 - reciclagem solicitada pelo RH, com aviso ao colaborador."""
    if not request.user.e_rh:
        return redirect("treinamentos:inicio")
    if request.method != "POST":
        return redirect("core:rh_conformidade")

    usuario = get_object_or_404(Usuario, pk=usuario_id)
    curso = get_object_or_404(Curso, pk=curso_id)

    solicitar_reciclagem(usuario, curso, request.user)
    messages.success(request,
        f"{usuario.nome} foi notificado por e-mail, e o treinamento em {curso.nome} foi reiniciado.")
    return redirect("core:rh_conformidade")
