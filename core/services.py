"""Regras transversais de agregação: matriz e índice de conformidade, indicadores do
painel e qualidade percebida (RF-14 a RF-16, RF-30, RN-38 a RN-40), e a exportação dos
dados do titular (LGPD, art. 18, II e V), que junta o que cada app guarda sobre ele.

As regras de cada domínio ficam nos services dos apps (contas, treinamentos, avaliacoes,
certificacao e auditoria). Dependências: só models; core.services fica no topo e nenhum
service de app importa este arquivo.
"""
from collections import defaultdict

from django.conf import settings
from django.db.models import Avg, Count
from django.utils import timezone

from avaliacoes.models import AvaliacaoReacao, RespostaProva
from certificacao.models import Certificado
from contas.models import AceiteTermo, Usuario
from treinamentos.models import Curso, CursoDepartamento, Presenca, ProgressoAula


def matriz_conformidade():
    """RF-14 - todos os pares colaborador ativo × curso publicado exigido, com a situação.

    Monta a matriz com um número fixo de consultas (colaboradores, cursos publicados,
    vínculos por departamento e certificados), em vez de consultar o banco a cada par.
    """
    colaboradores = list(Usuario.objects
                         .filter(is_active=True, grupo=Usuario.Grupo.COLABORADOR)
                         .select_related("departamento"))

    # RN-04 - publicado = ao menos uma aula e uma questão cadastradas
    cursos = {c.id: c for c in (Curso.objects
                                .filter(aulas__isnull=False, prova__questoes__isnull=False)
                                .distinct())}

    # RN-02 - cursos exigidos de cada departamento
    cursos_por_dep = defaultdict(list)
    for dep_id, curso_id in (CursoDepartamento.objects
                             .filter(curso_id__in=cursos)
                             .values_list("departamento_id", "curso_id")):
        cursos_por_dep[dep_id].append(cursos[curso_id])

    # RN-14 - vale o certificado mais recente de cada par
    vigentes = {}
    for cert in (Certificado.objects
                 .filter(usuario__in=colaboradores, curso_id__in=cursos)
                 .order_by("-data_emissao", "-id")):
        vigentes.setdefault((cert.usuario_id, cert.curso_id), cert)

    linhas = []
    for usuario in colaboradores:
        for curso in sorted(cursos_por_dep.get(usuario.departamento_id, []),
                            key=lambda c: c.nome):
            cert = vigentes.get((usuario.id, curso.id))
            linhas.append({"usuario": usuario, "curso": curso,
                           "situacao": cert.situacao if cert else "PENDENTE",
                           "certificado": cert})
    return linhas

def kpis_conformidade(linhas):
    """RF-15 - indicadores consolidados da organização."""
    return {
        "em_dia": sum(1 for linha in linhas if linha["situacao"] == "EM DIA"),
        "vencendo": sum(1 for linha in linhas if linha["situacao"] == "VENCENDO"),
        "vencido": sum(1 for linha in linhas if linha["situacao"] == "VENCIDO"),
        "pendente": sum(1 for linha in linhas if linha["situacao"] == "PENDENTE"),
    }


# RN-38 - um par está conforme enquanto o certificado vale (em dia ou vencendo)
SITUACOES_CONFORMES = ("EM DIA", "VENCENDO")


def percentual_conforme(linhas):
    """RN-38 - índice de conformidade: (em dia + vencendo) ÷ total de pares, em %."""
    total = len(linhas)
    conformes = sum(1 for linha in linhas if linha["situacao"] in SITUACOES_CONFORMES)
    return round(conformes / total * 100) if total else 0


def cor_do_percentual(pct):
    """Faixa de cor do painel: verde a partir da meta, âmbar a partir de 50%."""
    if pct >= settings.VIGENT["META_CONFORMIDADE"]:
        return "var(--teal)"
    if pct >= 50:
        return "var(--amber)"
    return "var(--red)"


def indice_conformidade(linhas):
    """RF-30 - índice geral comparado com a meta interna, mais a contagem por situação."""
    return {
        **kpis_conformidade(linhas),
        "total": len(linhas),
        "percentual": percentual_conforme(linhas),
        "meta": settings.VIGENT["META_CONFORMIDADE"],
    }


def _agrupar_conformidade(linhas, chave, rotulo):
    grupos = defaultdict(list)
    for linha in linhas:
        grupos[chave(linha)].append(linha)

    resultado = []
    for nome, itens in grupos.items():
        pct = percentual_conforme(itens)
        resultado.append({
            rotulo: nome, "percentual": pct, "cor": cor_do_percentual(pct),
            "total": len(itens),
            "conformes": sum(1 for linha in itens if linha["situacao"] in SITUACOES_CONFORMES),
        })
    return sorted(resultado, key=lambda x: (x["percentual"], x[rotulo]))


def conformidade_por_departamento(linhas):
    """RF-15/RN-38 - índice por setor, do pior para o melhor."""
    return _agrupar_conformidade(
        linhas,
        lambda linha: linha["usuario"].departamento.nome if linha["usuario"].departamento
        else "Sem departamento",
        "departamento")


def conformidade_por_curso(linhas):
    """RF-30/RN-38 - índice por treinamento, do pior para o melhor (gargalo primeiro)."""
    return _agrupar_conformidade(linhas, lambda linha: linha["curso"].nome, "curso")


def faixas_vencimento():
    """RN-39 - faixas de vencimento previstas, em dias a partir de hoje.

    Cada faixa tem o tamanho de VIGENT["DIAS_ALERTA_VENCIMENTO"]: com 30, são 0-30, 31-60
    e 61-90, e a primeira coincide com a situação VENCENDO.
    """
    alerta = settings.VIGENT["DIAS_ALERTA_VENCIMENTO"]
    return ((0, alerta), (alerta + 1, 2 * alerta), (2 * alerta + 1, 3 * alerta))


def vencimentos_por_faixa(linhas):
    """RF-30/RN-39 - certificados vigentes que vencem em cada faixa (padrão 0-30, 31-60 e 61-90).

    Usa só o certificado mais recente de cada par da matriz (colaborador ativo e
    curso ainda exigido pelo setor). Certificados já vencidos não entram.
    """
    faixas = faixas_vencimento()
    contagem = {faixa: 0 for faixa in faixas}
    for linha in linhas:
        cert = linha["certificado"]
        if cert is None:
            continue
        dias = cert.dias_para_vencer
        for inicio, fim in faixas:
            if inicio <= dias <= fim:
                contagem[(inicio, fim)] += 1
                break
    return [{"faixa": f"{inicio} a {fim} dias", "de_dias": inicio, "ate_dias": fim,
             "quantidade": qtd}
            for (inicio, fim), qtd in contagem.items()]


def reacao_por_curso():
    """RF-30 - médias de didática e de entendimento por curso, com todo o histórico.

    Inclui as reações arquivadas em reciclagens (RN-30) e as de colaboradores ja desligados.
    """
    dados = (AvaliacaoReacao.objects
             .values("curso_id", "curso__nome")
             .annotate(media_didatica=Avg("nota_didatica"),
                       media_entendimento=Avg("nota_entendimento"),
                       respostas=Count("id"))
             .order_by("curso__nome"))
    return [{"curso": d["curso__nome"],
             "media_didatica": round(d["media_didatica"], 1),
             "media_entendimento": round(d["media_entendimento"], 1),
             "respostas": d["respostas"]}
            for d in dados]


def qualidade_percebida(linhas):
    """RF-16 - MEDIA, SITUACAO, CONCLUSAO."""
    total = len(linhas)
    pendentes = sum(1 for linha in linhas if linha["situacao"] == "PENDENTE")
    taxa_conclusao = round((total - pendentes) / total * 100) if total else 0

    nota_media_prova = Certificado.objects.aggregate(media=Avg("nota_prova"))["media"] or 0

    # média das duas notas, sobre todo o histórico (inclui reações arquivadas, RN-30)
    medias = AvaliacaoReacao.objects.aggregate(
        didatica=Avg("nota_didatica"), entendimento=Avg("nota_entendimento"))
    if medias["didatica"] is not None:
        media_reacao = round((medias["didatica"] + medias["entendimento"]) / 2, 1)
    else:
        media_reacao = 0

    return {
        "taxa_conclusao": taxa_conclusao,
        "nota_media_prova": round(nota_media_prova, 1),
        "media_reacao": media_reacao,
    }


#LGPD art. 18, II e V - exportação dos dados do titular
def _quando(valor):
    """Data e hora no fuso do Vigent, em ISO 8601 (o JSON não tem tipo de data)."""
    if valor is None:
        return None
    if hasattr(valor, "tzinfo"):
        return timezone.localtime(valor).isoformat(timespec="seconds")
    return valor.isoformat()


def dados_do_titular(usuario):
    """Tudo o que o Vigent guarda sobre o titular, pronto para virar JSON.

    Fica de fora o que é segredo de segurança e não dado do titular: hash da senha,
    sessão, códigos de verificação e o segredo do aplicativo autenticador.
    """
    usuario = Usuario.objects.select_related("departamento").get(pk=usuario.pk)
    return {
        "gerado_em": _quando(timezone.now()),
        "base_legal": "LGPD (Lei 13.709/2018), art. 18, incisos II (acesso) e V (portabilidade)",
        "cadastro": {
            "matricula": usuario.matricula,
            "nome": usuario.nome,
            "email": usuario.email,
            "cargo": usuario.cargo,
            "departamento": usuario.departamento.nome if usuario.departamento else None,
            "perfil": usuario.get_grupo_display(),
            "data_cadastro": _quando(usuario.data_cadastro),
            "ultimo_acesso": _quando(usuario.last_login),
        },
        "aceites_politica_privacidade": [
            {"versao": a.termo.versao, "data_hora": _quando(a.data_hora), "ip": a.ip}
            for a in AceiteTermo.objects.filter(usuario=usuario).select_related("termo")
            .order_by("data_hora")
        ],
        "presencas": [
            {"curso": p.curso.nome, "primeiro_acesso": _quando(p.data_hora_acesso)}
            for p in Presenca.objects.filter(usuario=usuario).select_related("curso")
            .order_by("data_hora_acesso")
        ],
        "progresso_aulas": [
            {"curso": p.aula.curso.nome, "aula": p.aula.titulo, "slides_vistos": len(p.slides_vistos),
             "concluida": p.concluida, "data_conclusao": _quando(p.data_conclusao)}
            for p in ProgressoAula.objects.filter(usuario=usuario).select_related("aula__curso")
            .order_by("aula__curso__nome", "aula__ordem")
        ],
        "avaliacoes_reacao": [
            {"curso": a.curso.nome, "nota_didatica": a.nota_didatica,
             "nota_entendimento": a.nota_entendimento, "comentario": a.comentario,
             "data_resposta": _quando(a.data_resposta), "arquivada": a.arquivada}
            for a in AvaliacaoReacao.objects.filter(usuario=usuario).select_related("curso")
            .order_by("data_resposta")
        ],
        "provas": [
            {"curso": r.prova.curso.nome, "tentativa": r.numero_tentativa,
             "nota": str(r.nota_obtida), "data_realizacao": _quando(r.data_realizacao)}
            for r in RespostaProva.objects.filter(usuario=usuario).select_related("prova__curso")
            .order_by("data_realizacao")
        ],
        "certificados": [
            {"curso": c.curso.nome, "nota": str(c.nota_prova), "versao_curso": c.versao_curso,
             "emissao": _quando(c.data_emissao), "validade": _quando(c.data_validade),
             "situacao": c.situacao}
            for c in Certificado.objects.filter(usuario=usuario).select_related("curso")
            .order_by("data_emissao")
        ],
    }
