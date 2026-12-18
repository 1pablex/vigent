"""Regras de negócio dos treinamentos: cursos por departamento, presença e progresso.

Dependências: auditoria.services (registro dos eventos), avaliacoes.services
(etapa_atual consulta a reação) e certificacao.services (situação de cada curso na lista
do colaborador). O sentido é sempre treinamentos -> avaliacoes/certificacao; nenhum dos
dois importa este arquivo.
"""
from auditoria.models import LogSistema
from auditoria.services import registrar
from avaliacoes.services import tem_reacao
from certificacao.services import situacao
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


# ordem da lista do colaborador: o mais urgente primeiro
PRIORIDADE_SITUACAO = {"VENCIDO": 0, "VENCENDO": 1, "PENDENTE": 2, "EM DIA": 3}


def treinamentos_do_colaborador(usuario):
    """RF-05 - cursos publicados do colaborador com a situação de cada um, do mais urgente
    (vencido) ao em dia. Em andamento = já abriu o curso e ainda não tem certificado."""
    itens = []
    for curso in cursos_publicados_do_usuario(usuario):
        sit, cert = situacao(usuario, curso)
        iniciado = curso.presencas.filter(usuario=usuario).exists()
        itens.append({
            "curso": curso, "situacao": sit, "certificado": cert,
            "em_andamento": iniciado and sit == "PENDENTE",
        })
    itens.sort(key=lambda i: PRIORIDADE_SITUACAO[i["situacao"]])
    return itens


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


def pode_ver_capa(usuario, curso):
    """Capa do curso: o RH vê todas; o colaborador ativo só a dos cursos publicados do
    próprio departamento (RN-02). Rascunho só aparece para o RH."""
    if usuario.e_rh:
        return True
    return (usuario.is_active and curso.publicado
            and cursos_do_usuario(usuario).filter(pk=curso.pk).exists())


def pode_ver_slide(usuario, slide):
    """Imagem do slide: além da capa, a aula precisa estar liberada (RN-06)."""
    if usuario.e_rh:
        return True
    return pode_ver_capa(usuario, slide.aula.curso) and aula_liberada(usuario, slide.aula)


def aula_aberta(usuario, aulas, aula_pedida=None):
    """RN-06 - abre a primeira aula não concluída. Outra aula só abre se estiver liberada
    (a anterior concluída). `aula_pedida` é o id pedido na tela, em texto."""
    atual = next((a for a in aulas if not aula_concluida(usuario, a)), aulas[-1])
    if aula_pedida:
        pedida = next((a for a in aulas if str(a.id) == aula_pedida), None)
        if pedida and aula_liberada(usuario, pedida):
            atual = pedida
    return atual


def etapa_atual(usuario, curso):
    """1 conteúdo - 2 avaliação de reação - 3 prova."""
    if not curso_concluido(usuario, curso):
        return 1
    if not tem_reacao(usuario, curso):
        return 2
    return 3
