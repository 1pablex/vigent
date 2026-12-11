"""Regras de negócio das avaliações: reação, correção da prova, tentativas e reciclagem.

Dependências: auditoria.services (registro dos eventos). Usa os models de treinamentos,
mas não o service: treinamentos.services e certificacao.services é que dependem deste.
"""
from django.db import transaction

from auditoria.models import LogSistema
from auditoria.services import registrar
from avaliacoes.models import AvaliacaoReacao, RespostaProva
from treinamentos.models import ProgressoAula


#RN-07 reação obrigatória antes da prova
def tem_reacao(usuario, curso):
    """Só a reação do ciclo atual libera a prova; as arquivadas na reciclagem não contam."""
    return AvaliacaoReacao.objects.filter(
        usuario=usuario, curso=curso, arquivada=False).exists()


#tentativas e reciclagem
def tentativas(usuario, curso):
    return RespostaProva.objects.filter(usuario=usuario, prova__curso=curso).count()


@transaction.atomic
def reciclar(usuario, curso):
    """RN-29/RN-30 - reinicia o ciclo do curso para o colaborador.
    Remove progresso e respostas de prova, mas mantém a reação arquivada
    """
    ProgressoAula.objects.filter(usuario=usuario, aula__curso=curso).delete()
    AvaliacaoReacao.objects.filter(usuario=usuario, curso=curso,
                                   arquivada=False).update(arquivada=True)
    RespostaProva.objects.filter(usuario=usuario, prova__curso=curso).delete()


def corrigir_prova(usuario, curso, marcadas):
    """RN-09/RN-29/RN-31 que corrige, grava a tentativa e devolve (nota, aprovado, reciclou)."""
    prova = curso.prova
    questoes = list(prova.questoes.prefetch_related("alternativas"))
    acertos = 0
    for q in questoes:
        escolhida = marcadas.get(str(q.id)) or marcadas.get(q.id)
        correta = next((a for a in q.alternativas.all() if a.correta), None)
        if correta and escolhida and int(escolhida) == correta.id:
            acertos += 1
    nota = round(acertos / len(questoes) * 10, 1) if questoes else 0

    tentativa = tentativas(usuario, curso) + 1
    RespostaProva.objects.create(usuario=usuario, prova=prova,
                                 numero_tentativa=tentativa, nota_obtida=nota)

    aprovado = nota >= float(curso.nota_minima)
    reciclou = False
    if not aprovado and tentativa >= curso.max_tentativas:
        reciclar(usuario, curso)
        reciclou = True
        registrar(LogSistema.Nivel.WARN, "Tentativas esgotadas",
                  f"{curso.nome} - curso reiniciado para reciclagem", usuario)
    return nota, aprovado, reciclou
