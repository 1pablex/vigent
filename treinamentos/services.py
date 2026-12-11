"""Regras de negócio dos treinamentos: cursos por departamento, presença e progresso.

Dependências: auditoria.services (registro dos eventos) e avaliacoes.services
(etapa_atual consulta a reação). O sentido é sempre treinamentos -> avaliacoes;
avaliacoes.services não importa este arquivo.
"""
from auditoria.models import LogSistema
from auditoria.services import registrar
from avaliacoes.services import tem_reacao
from treinamentos.models import Curso, Presenca, ProgressoAula


#RN-02/RN-04 visibilidade de cursos
def cursos_do_usuario(usuario):
    """RN-02 - os cursos do colaborador derivam exclusivamente do departamento.

    A obrigatoriedade não é gravada por pessoa: é calculada na consulta a partir de
    CursoDepartamento. Assim, quando o colaborador muda de setor, passa a ver os
    cursos do novo departamento sem nenhuma ação manual do RH.

    A atribuição individual (AtribuicaoManual) está desativada nesta versão e
    reservada para uma feature futura de exceções (onboarding, reciclagem pontual).
    """
    return (Curso.objects
            .filter(departamentos__departamento=usuario.departamento_id)
            .distinct())


def cursos_publicados_do_usuario(usuario):
    return [c for c in cursos_do_usuario(usuario) if c.publicado]


#RN-05 presença
def registrar_presenca(usuario, curso):
    presenca, criada = Presenca.objects.get_or_create(usuario=usuario, curso=curso)
    if criada:
        registrar(LogSistema.Nivel.INFO, "Presença registrada",
                  f"Curso: {curso.nome}", usuario)
    return presenca, criada


#RN-06 progresso do conteudo
def progresso(usuario, aula):
    obj, _ = ProgressoAula.objects.get_or_create(usuario=usuario, aula=aula)
    return obj


def aula_concluida(usuario, aula):
    p = ProgressoAula.objects.filter(usuario=usuario, aula=aula).first()
    return bool(p and p.concluida)


def curso_concluido(usuario, curso):
    aulas = list(curso.aulas.all())
    return bool(aulas) and all(aula_concluida(usuario, a) for a in aulas)


def aula_liberada(usuario, aula):
    anterior = aula.curso.aulas.filter(ordem__lt=aula.ordem).order_by("-ordem").first()
    return anterior is None or aula_concluida(usuario, anterior)


def etapa_atual(usuario, curso):
    """1 conteúdo - 2 avaliação de reação - 3 prova."""
    if not curso_concluido(usuario, curso):
        return 1
    if not tem_reacao(usuario, curso):
        return 2
    return 3
