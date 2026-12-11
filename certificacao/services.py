"""Regras de negócio da certificação: situação, emissão e apoio à rotina de vencimentos.

Dependências: auditoria.services (registro dos eventos) e avaliacoes.services
(emitir_certificado exige a reação, RN-08). O sentido é sempre certificacao -> avaliacoes;
avaliacoes.services não importa este arquivo.
"""
from dateutil.relativedelta import relativedelta
from django.utils import timezone

from auditoria.models import LogSistema
from auditoria.services import registrar
from avaliacoes.services import tem_reacao
from certificacao.models import Certificado
from treinamentos.models import CursoDepartamento


#RN-13/RN-14 situação de conformidade
def certificado_vigente(usuario, curso):
    return (Certificado.objects
            .filter(usuario=usuario, curso=curso)
            .order_by("-data_emissao", "-id")
            .first())


def situacao(usuario, curso):
    cert = certificado_vigente(usuario, curso)
    if cert is None:
        return "PENDENTE", None
    return cert.situacao, cert


def emitir_certificado(usuario, curso, nota):
    """RN-08/RN-32 que exige reação registrada e nota mínima e grava a versão vigente do curso."""
    if not tem_reacao(usuario, curso):
        raise ValueError("Certificado exige avaliação de reação registrada (RN-08).")
    if nota < curso.nota_minima:
        raise ValueError("Nota inferior à mínima exigida pelo curso (RN-08).")
    hoje = timezone.localdate()
    cert = Certificado.objects.create(
        usuario=usuario, curso=curso, nota_prova=nota, versao_curso=curso.versao,
        data_emissao=hoje,
        data_validade=hoje + relativedelta(months=curso.validade_meses),
    )
    registrar(LogSistema.Nivel.INFO, "Certificado emitido",
              f"{curso.nome} · nota {nota} · válido até {cert.data_validade:%d/%m/%Y}",
              usuario)
    return cert


def certificados_monitorados():
    """RF-12, RN-02 - certificados que a rotina de vencimento acompanha.
        Só de contas ativas e de cursos exigidos pelo departamento atual do colaborador.
    """
    exigidos = set(CursoDepartamento.objects.values_list("departamento_id", "curso_id"))
    certificados = (Certificado.objects
                    .filter(usuario__is_active=True)
                    .select_related("usuario", "curso"))
    return [c for c in certificados if (c.usuario.departamento_id, c.curso_id) in exigidos]
