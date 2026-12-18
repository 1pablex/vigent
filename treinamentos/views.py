"""Fluxo do colaborador: lista de treinamentos e percurso do curso."""
from django.contrib.auth.decorators import login_required
from django.core.files.storage import default_storage
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render

from contas.limites import limitar
from treinamentos.models import Curso, SlideAula
from treinamentos.seguranca import tipo_da_imagem
from treinamentos.services import (
    aula_aberta,
    aula_concluida,
    aula_liberada,
    curso_concluido,
    cursos_do_usuario,
    etapa_atual,
    pode_ver_capa,
    pode_ver_slide,
    progresso,
    registrar_presenca,
    treinamentos_do_colaborador,
)


@login_required
def meus_treinamentos(request):
    return render(request, "treinamentos/inicio.html",
                  {"itens": treinamentos_do_colaborador(request.user)})


@login_required
def abrir_curso(request, curso_id):
    """Registra a presença (RN-05) e leva para a etapa correta do curso."""
    curso = get_object_or_404(Curso, pk=curso_id)
    if curso not in cursos_do_usuario(request.user):
        return redirect("treinamentos:inicio")      # RN-02

    registrar_presenca(request.user, curso)
    return redirect("treinamentos:curso", curso_id=curso.id)

#check-in para saber se o usuario ja deveria estar nessa etapa
@login_required
def curso(request, curso_id):
    curso = get_object_or_404(Curso, pk=curso_id)
    if curso not in cursos_do_usuario(request.user):
        return redirect("treinamentos:inicio")

    etapa = etapa_atual(request.user, curso)
    if etapa == 2:
        return redirect("avaliacoes:reacao", curso_id=curso.id)
    if etapa == 3:
        return redirect("avaliacoes:prova", curso_id=curso.id)

    aulas = list(curso.aulas.prefetch_related("slides"))
    atual = aula_aberta(request.user, aulas, request.GET.get("aula"))

    prog = progresso(request.user, atual)
    slides = list(atual.slides.all())
    indice = prog.abrir_slide(request.GET.get("slide"), len(slides))

    vistos = prog.slides_vistos or []
    proxima = curso.aulas.filter(ordem__gt=atual.ordem).order_by("ordem").first()

    navegacao = [{
        "aula": a,
        "atual": a.id == atual.id,
        "concluida": aula_concluida(request.user, a),
        "liberada": aula_liberada(request.user, a),
    } for a in aulas]

    marcadores = [{"ordem": n, "visto": n in vistos, "atual": n == indice}
                  for n in range(len(slides))]

    return render(request, "treinamentos/curso.html", {
        "curso": curso, "aula": atual, "total_aulas": len(aulas),
        "navegacao": navegacao, "marcadores": marcadores,
        "slide": slides[indice] if slides else None,
        "indice": indice, "posicao": indice + 1, "total_slides": len(slides),
        "anterior": indice - 1 if indice > 0 else None,
        "seguinte": indice + 1 if indice < len(slides) - 1 else None,
        "percentual": round(len(vistos) / len(slides) * 100) if slides else 0,
        "concluida": aula_concluida(request.user, atual),
        "curso_concluido": curso_concluido(request.user, curso),
        "proxima": proxima,
        "presenca": curso.presencas.filter(usuario=request.user).first(),
        "etapa": 1,
    })


# --- imagens dos cursos: só pelo Vigent, com login e permissão (a URL do arquivo não vai
# para o HTML; em produção o arquivo é privado no Cloudinary) ---
def _responder_imagem(campo):
    """Lê a imagem pelo default_storage (mídia local ou Cloudinary) e responde com o tipo
    real do conteúdo. Sem imagem, arquivo sumido ou conteúdo que não é imagem: 404."""
    if not campo:
        raise Http404
    try:
        with default_storage.open(campo.name, "rb") as arquivo:
            conteudo = arquivo.read()
    except OSError:
        raise Http404 from None
    tipo = tipo_da_imagem(conteudo)
    if tipo is None:
        raise Http404
    resposta = HttpResponse(conteudo, content_type=tipo)
    resposta["X-Content-Type-Options"] = "nosniff"
    resposta["Cache-Control"] = "private, max-age=3600"
    return resposta


@login_required
@limitar("midia", metodos=("GET",))
def capa_curso(request, curso_id):
    curso = get_object_or_404(Curso, pk=curso_id)
    if not pode_ver_capa(request.user, curso):
        raise Http404
    return _responder_imagem(curso.imagem_capa)


@login_required
@limitar("midia", metodos=("GET",))
def imagem_slide(request, slide_id):
    slide = get_object_or_404(SlideAula.objects.select_related("aula__curso"), pk=slide_id)
    if not pode_ver_slide(request.user, slide):
        raise Http404
    return _responder_imagem(slide.imagem)
