"""Regras de negócio de contas: cadastro e edição de colaboradores, trava de login,
códigos de verificação, termo de uso, desligamento e pseudonimização.

Dependências: auditoria.services (registro dos eventos) e core.correio (envio das
credenciais e dos códigos, que faz parte das regras RN-19 e RN-25). core.correio só
depende de auditoria.services, então não há ciclo. Nenhum outro service importa este
arquivo; quem o usa são as views e os management commands.
"""
import math
import secrets
import string
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.utils import timezone

from auditoria.models import EmailEnviado, LogSistema, RegistroAcesso
from auditoria.services import (
    mascarar_email,
    pseudonimizar_trilha,
    registrar,
    registrar_acesso,
)
from contas.autenticador import passo_do_codigo
from contas.cifra import CifraIndisponivelError, cifra_disponivel, cifrar, recifrar
from contas.models import (
    AceiteTermo,
    AutenticadorTOTP,
    CodigoVerificacao,
    Departamento,
    Reidentificacao,
    TermoUso,
    TrocaEmailPendente,
    Usuario,
    matricula_no_formato,
    normalizar_matricula,
)
from core.correio import (
    TIPO_SENHA_REENVIADA,
    enviar_codigo_redefinicao,
    enviar_codigo_troca_email,
    enviar_codigo_verificacao,
    enviar_nova_senha_provisoria,
    enviar_primeiro_acesso,
)


#RN-16 conta desativada, sem revelar quais e-mails existem
def conta_desativada(email, senha):
    """Diz se o login foi recusado por a conta estar desativada.

    Só responde sim com a senha certa: com a senha errada a tela mostra a mensagem
    genérica, e quem tenta adivinhar não descobre que o e-mail está cadastrado. A senha
    é conferida também quando a conta não existe, para o tempo de resposta não revelar.
    """
    conta = Usuario.objects.filter(email=email).first()
    if conta is None:
        Usuario().set_password(senha)
        return False
    return conta.check_password(senha) and not conta.is_active


#RN-22 trava contra força bruta
def bloqueado_por_forca_bruta(email, ip):
    """
    RN-22 - trava temporária contra força bruta.

    Conta tentativas malsucedidas de login para o e-mail informado e para o IP de origem. Basta um dos
    dois exceder o limite para bloquear temporariamente o acesso. O bloqueio é registrado no log de auditoria.
    """
    desde = timezone.now() - timezone.timedelta(
        minutes=settings.VIGENT["JANELA_BLOQUEIO_LOGIN_MIN"])
    limite = settings.VIGENT["MAX_TENTATIVAS_LOGIN"]
    negados = RegistroAcesso.objects.filter(
        data_hora__gte=desde, resultado__in=["Negado", "Conta desativada"])

    por_email = negados.filter(identificacao=email).count() if email else 0
    por_ip = negados.filter(ip=ip).count() if ip else 0
    return por_email >= limite or por_ip >= limite


#RF-17/RF-18/RN-15/RN-19/RN-20 cadastro de colaboradores
def gerar_senha_provisoria(tamanho=10):
    alfabeto = string.ascii_letters + string.digits
    return "".join(secrets.choice(alfabeto) for _ in range(tamanho))


def validar_matricula(bruta, ignorar=None):
    """Matrícula original informada pelo RH: obrigatória, no formato de
    VIGENT["MATRICULA_FORMATO"] e única. A de um desligado sai do cadastro na
    pseudonimização, mas fica reservada enquanto o cofre de reidentificação a guardar.

    Devolve (erro, matricula normalizada). `ignorar` é a conta que está sendo corrigida.
    """
    matricula = normalizar_matricula(bruta)
    if not matricula:
        return "Informe a matrícula do colaborador.", None
    if not matricula_no_formato(matricula):
        return ("Matrícula em formato inválido: use só letras, números e hífen, "
                "até 20 caracteres."), None
    dona = Usuario.objects.filter(matricula=matricula)
    if ignorar is not None:
        dona = dona.exclude(pk=ignorar.pk)
    if dona.exists():
        return f"Já existe colaborador com a matrícula {matricula}.", None
    if Reidentificacao.objects.filter(matricula=matricula).exists():
        return (f"A matrícula {matricula} pertence a um colaborador desligado e não pode ser "
                "reutilizada enquanto os dados originais estiverem no cofre de "
                "reidentificação."), None
    return None, matricula


def validar_colaborador(post, editando=None):
    """RN-17, RN-42 - regras comuns ao cadastro e à edição.

    Devolve (erro, dados). Na edição, o e-mail do próprio colaborador não conta como
    duplicado e a matrícula do POST é ignorada (imutável). Sem erro, dados traz os
    campos prontos para gravar no Usuario.
    """
    nome = (post.get("nome") or "").strip()
    email = (post.get("email") or "").strip().lower()
    cargo = (post.get("cargo") or "").strip()
    dep_id = post.get("departamento") or ""
    grupo = post.get("grupo") or Usuario.Grupo.COLABORADOR

    outras_contas = Usuario.objects.exclude(pk=editando.pk) if editando else Usuario.objects.all()
    if len(nome) < 3:
        return "Informe o nome completo.", None
    try:
        validate_email(email)
    except ValidationError:
        return "Endereço de correio eletrônico inválido.", None
    if outras_contas.filter(email=email).exists():
        return "Já existe conta com este endereço.", None
    pendentes = TrocaEmailPendente.objects.filter(novo_email=email)
    if editando is not None:
        pendentes = pendentes.exclude(usuario=editando)
    if pendentes.exists():
        return "Este endereço aguarda a confirmação de outra conta.", None
    if not cargo:
        return "Informe o cargo.", None
    if dep_id and not (dep_id.isdigit() and Departamento.objects.filter(pk=dep_id).exists()):
        return "Selecione um departamento válido.", None
    if grupo not in Usuario.Grupo.values:
        return "Selecione um grupo válido.", None
    dados = {"nome": nome, "email": email, "cargo": cargo,
             "departamento_id": int(dep_id) if dep_id else None, "grupo": grupo}
    if editando is None:
        erro, dados["matricula"] = validar_matricula(post.get("matricula"))
        if erro:
            return erro, None
    return None, dados


def tem_registro_de_treinamento(usuario):
    """Há algo do colaborador nos módulos de treinamento (atribuição, presença, progresso,
    avaliação ou certificado). Percorre as relações para não importar os outros apps."""
    apps_de_treinamento = {"treinamentos", "avaliacoes", "certificacao"}
    for relacao in Usuario._meta.related_objects:
        if (relacao.related_model._meta.app_label in apps_de_treinamento
                and relacao.field.name == "usuario"
                and relacao.related_model._default_manager.filter(usuario=usuario).exists()):
            return True
    return False


def pode_corrigir_matricula(usuario):
    """A matrícula é imutável; a única exceção é corrigir erro de digitação antes do
    primeiro acesso: conta ativa, senha provisória, nunca entrou e sem treinamento."""
    return (usuario.is_active and usuario.senha_provisoria and usuario.last_login is None
            and not tem_registro_de_treinamento(usuario))


def corrigir_matricula(usuario, nova, corrigido_por, ip=None):
    """Corrige a matrícula digitada errado no cadastro, só antes do primeiro acesso.

    Devolve a mensagem de erro, ou None quando corrigiu. Grava direto no banco (update),
    porque o save() do Usuario recusa qualquer mudança de matrícula.
    """
    with transaction.atomic():
        conta = Usuario.objects.select_for_update().get(pk=usuario.pk)
        if not pode_corrigir_matricula(conta):
            return ("A matrícula só pode ser corrigida antes do primeiro acesso do "
                    "colaborador.")
        erro, matricula = validar_matricula(nova, ignorar=conta)
        if erro:
            return erro
        if matricula == conta.matricula:
            return "A matrícula informada é igual à atual."
        anterior = conta.matricula
        Usuario.objects.filter(pk=conta.pk).update(matricula=matricula)
        registrar(LogSistema.Nivel.WARN, "Matrícula corrigida",
                  f"Matrícula {anterior} → {matricula} ({conta.email}); correção de "
                  "digitação antes do primeiro acesso", corrigido_por, ip)
    usuario.matricula = matricula
    return None


def criar_colaborador(dados, registrado_por):
    """Cria a conta com senha provisória e envia as credenciais só ao titular (RN-19).

    `dados` vem de validar_colaborador.
    """
    senha = gerar_senha_provisoria()
    novo = Usuario.objects.create_user(password=senha, senha_provisoria=True,
                                       senha_provisoria_gerada_em=timezone.now(), **dados)
    enviar_primeiro_acesso(novo, senha)     # RN-19
    registrar(LogSistema.Nivel.INFO, "Colaborador cadastrado",
              f"Matrícula {novo.matricula} - {dados['nome']} · {dados['email']} · "
              f"grupo {dados['grupo']} · credenciais enviadas ao titular", registrado_por)
    return novo


#RN-26 validade e reenvio da senha provisória
MENSAGEM_REENVIO_INDISPONIVEL = ("Não foi possível enviar uma nova senha provisória agora. "
                                 "Procure o setor de RH.")


def reenvios_nas_ultimas_24h(usuario):
    """Senhas provisórias reenviadas ao titular no último dia (pelo RH ou por ele mesmo)."""
    return EmailEnviado.objects.filter(
        tipo=TIPO_SENHA_REENVIADA, destinatario=usuario.email,
        data_hora__gte=timezone.now() - timedelta(days=1)).count()


def reenviar_senha_provisoria(usuario, solicitado_por=None, ip=None):
    """RN-26 - troca a senha provisória expirada por uma nova e envia ao titular.

    Só age em conta ativa, com senha provisória e expirada. A senha nova é gravada com
    set_password (a antiga deixa de valer na hora) e o prazo recomeça. Pedido do próprio
    colaborador (solicitado_por=None) respeita o teto diário; o RH não tem teto, porque é
    a ele que a tela orienta procurar.

    Devolve None quando enviou, ou o motivo de não enviar: "nao_elegivel" ou "teto".
    """
    with transaction.atomic():
        # trava a linha: dois pedidos simultâneos não geram duas senhas
        conta = Usuario.objects.select_for_update().get(pk=usuario.pk)
        if not (conta.is_active and conta.senha_provisoria_expirada):
            return "nao_elegivel"
        maximo = settings.VIGENT["MAX_REENVIOS_SENHA_PROVISORIA_DIA"]
        if solicitado_por is None and reenvios_nas_ultimas_24h(conta) >= maximo:
            registrar(LogSistema.Nivel.WARN, "Teto de reenvios de senha provisória",
                      f"Matrícula {conta.matricula}: {maximo} reenvios nas últimas 24 horas; "
                      "pedido recusado", conta, ip)
            return "teto"
        senha = gerar_senha_provisoria()
        conta.set_password(senha)
        conta.senha_provisoria_gerada_em = timezone.now()
        conta.save(update_fields=["password", "senha_provisoria_gerada_em"])

    enviar_nova_senha_provisoria(conta, senha)   # mascarada em EmailEnviado
    quem = "pelo RH" if solicitado_por else "pelo próprio colaborador"
    registrar(LogSistema.Nivel.INFO, "Senha provisória reenviada",
              f"Matrícula {conta.matricula} · pedido {quem} · nova senha enviada ao titular; "
              "a anterior deixou de valer", solicitado_por or conta, ip)
    return None


#RN-18/RN-28 senha
def senha_minima():
    """RN-28 - tamanho mínimo da senha, configurável em VIGENT["SENHA_MINIMA"] (RNF-10)."""
    return settings.VIGENT["SENHA_MINIMA"]


def validar_nova_senha(nova, repetida):
    """RN-28 - tamanho mínimo e confirmação. Devolve a mensagem de erro, ou None."""
    if len(nova) < senha_minima():
        return f"A senha deve ter ao menos {senha_minima()} caracteres."
    if nova != repetida:
        return "As senhas não coincidem."
    return None


def definir_senha_definitiva(usuario, nova, repetida):
    """RN-18 - troca obrigatória da senha provisória no primeiro acesso.

    Devolve a mensagem de erro, ou None quando gravou. A sessão (chave nova e sessão
    única) é atualizada pela view, que tem a requisição.
    """
    erro = validar_nova_senha(nova, repetida)
    if erro:
        return erro
    if usuario.check_password(nova):
        return "A nova senha deve ser diferente da provisória."
    usuario.set_password(nova)
    usuario.senha_provisoria = False
    usuario.save()
    registrar(LogSistema.Nivel.INFO, "Senha alterada", "Troca obrigatória concluída", usuario)
    return None


def redefinir_senha_com_codigo(email, codigo_digitado, nova, repetida, ip):
    """RF-23, RN-25, RN-28 - redefinição por código enviado ao e-mail.

    Devolve a mensagem de erro, ou None quando gravou. Um código errado conta como
    tentativa (erro_de_codigo).
    """
    usuario = Usuario.objects.filter(email=email, is_active=True).first()
    pendente = (codigo_pendente(usuario, CodigoVerificacao.Finalidade.REDEFINICAO)
                if usuario else None)

    erro = validar_nova_senha(nova, repetida)
    if erro:
        return erro
    if not usuario or not confirmar_codigo(pendente, codigo_digitado):
        return erro_de_codigo(pendente, usuario, ip,
                              'Clique em "Pedir um novo código" para receber outro.')
    usuario.set_password(nova)
    usuario.senha_provisoria = False
    usuario.save()
    registrar(LogSistema.Nivel.INFO, "Senha redefinida",
              "Redefinição via 'esqueci minha senha' concluída", usuario)
    return None


#RF-04/RN-02/RN-42 edição de colaboradores
# campo do Usuario -> rótulo usado na trilha de auditoria
CAMPOS_EDITAVEIS = {"nome": "Nome", "email": "E-mail", "cargo": "Cargo",
                    "departamento_id": "Departamento", "grupo": "Perfil"}


def valor_legivel(usuario, campo):
    if campo == "departamento_id":
        return usuario.departamento.nome if usuario.departamento else "Nenhum"
    if campo == "grupo":
        return usuario.get_grupo_display()
    return getattr(usuario, campo) or "-"


def pode_ser_editado(colaborador):
    """RN-34 - conta desligada não é editada: os dados pseudonimizados não podem voltar
    a identificar o titular."""
    return colaborador.is_active and not colaborador.pseudonimizado


def alterar_colaborador(colaborador, dados, alterado_por):
    """Grava os campos que mudaram e registra o antes/depois na auditoria.

    `dados` vem de validar_colaborador. O e-mail não é gravado aqui: um endereço novo vira
    troca pendente, aplicada só depois do código enviado a ele (solicitar_troca_email).
    Antes do primeiro acesso o e-mail é corrigido na hora (corrigir_email_antes_do_
    primeiro_acesso): com o endereço errado o colaborador nunca conseguiria entrar para
    confirmar a troca. Devolve (erro, alterados): erro quando a regra recusa a mudança;
    alterados vazio quando não havia nada a gravar; "email" em alterados quando a troca
    ficou pendente; "email_corrigido" quando o e-mail foi corrigido na hora.
    """
    if colaborador.pk == alterado_por.pk and dados["grupo"] != colaborador.grupo:
        return "Você não pode alterar o seu próprio perfil de acesso.", []

    email_mudou = dados["email"] != colaborador.email
    corrigir = email_mudou and pode_corrigir_email(colaborador)
    pedir_troca = email_mudou and not corrigir
    pendente = TrocaEmailPendente.objects.filter(usuario=colaborador).first()
    if pedir_troca and pendente is not None and pendente.novo_email == dados["email"]:
        pedir_troca = False   # mesmo endereço já aguardando: nada a refazer

    alterados = [campo for campo in CAMPOS_EDITAVEIS
                 if campo != "email" and dados[campo] != getattr(colaborador, campo)]
    marca_email = []
    if corrigir:
        erro = corrigir_email_antes_do_primeiro_acesso(colaborador, dados["email"], alterado_por)
        if erro:
            return erro, []
        marca_email = ["email_corrigido"]
    elif pedir_troca:
        solicitar_troca_email(colaborador, dados["email"], alterado_por)
        marca_email = ["email"]
    if not alterados:
        return None, marca_email

    antes = {campo: valor_legivel(colaborador, campo) for campo in alterados}
    for campo in alterados:
        setattr(colaborador, campo, dados[campo])
    colaborador.save(update_fields=[c.removesuffix("_id") for c in alterados])
    colaborador.refresh_from_db(fields=["departamento"])

    mudancas = " · ".join(
        f"{CAMPOS_EDITAVEIS[c]}: {antes[c]} → {valor_legivel(colaborador, c)}"
        for c in alterados)
    # mudar o perfil altera permissões: fica em destaque na auditoria
    nivel = LogSistema.Nivel.WARN if "grupo" in alterados else LogSistema.Nivel.INFO
    registrar(nivel, "Colaborador alterado",
              f"Matrícula {colaborador.matricula} · {mudancas}", alterado_por)
    return None, alterados + marca_email


#Troca de e-mail com confirmação no endereço novo (os endereços vão mascarados no log)
def _descartar_troca(troca, evento, motivo, usuario=None, ip=None):
    troca.delete()
    registrar(LogSistema.Nivel.WARN, evento,
              f"Matrícula {troca.usuario.matricula}: troca para {mascarar_email(troca.novo_email)} "
              f"{motivo}; o e-mail continua {mascarar_email(troca.usuario.email)}",
              usuario, ip)


def pode_corrigir_email(usuario):
    """O e-mail digitado errado no cadastro é corrigido na hora só antes do primeiro
    acesso: conta ativa, senha provisória e nunca entrou. Depois disso, só com a
    confirmação pelo código enviado ao endereço novo."""
    return usuario.is_active and usuario.senha_provisoria and usuario.last_login is None


def corrigir_email_antes_do_primeiro_acesso(usuario, novo_email, corrigido_por, ip=None):
    """Corrige o e-mail de quem ainda não acessou e manda novas credenciais ao endereço
    corrigido. `novo_email` já vem validado e normalizado (validar_colaborador).

    A senha provisória é trocada: a anterior foi para o endereço errado, que pode ser de
    outra pessoa, e deixa de valer na hora. Uma troca pendente da conta é descartada.
    Devolve a mensagem de erro, ou None quando corrigiu.
    """
    novo = (novo_email or "").strip().lower()   # RN-17
    try:
        with transaction.atomic():
            conta = Usuario.objects.select_for_update().get(pk=usuario.pk)
            if not pode_corrigir_email(conta):
                return "O colaborador já acessou o sistema: o e-mail não pode mais ser corrigido."
            if Usuario.objects.exclude(pk=conta.pk).filter(email=novo).exists():   # RN-42
                return "Já existe um colaborador com este e-mail."
            anterior = conta.email
            senha = gerar_senha_provisoria()
            conta.email = novo
            conta.set_password(senha)
            conta.senha_provisoria_gerada_em = timezone.now()
            conta.save(update_fields=["email", "password", "senha_provisoria_gerada_em"])
            TrocaEmailPendente.objects.filter(usuario=conta).delete()
    except IntegrityError:
        return "Já existe um colaborador com este e-mail."

    enviar_primeiro_acesso(conta, senha)   # RN-19, mascarada em EmailEnviado
    registrar(LogSistema.Nivel.WARN, "E-mail corrigido",
              f"Matrícula {conta.matricula}: {mascarar_email(anterior)} → "
              f"{mascarar_email(novo)}; correção antes do primeiro acesso, nova senha "
              "provisória enviada ao endereço corrigido e a anterior deixou de valer",
              corrigido_por, ip)
    usuario.email = novo
    return None


def troca_pendente(usuario):
    """A troca de e-mail aguardando confirmação, ou None. A que venceu junto com o código
    é descartada aqui (o e-mail atual continua valendo)."""
    troca = (TrocaEmailPendente.objects.select_related("codigo", "usuario")
             .filter(usuario=usuario).first())
    if troca is not None and troca.expirada:
        _descartar_troca(troca, "Troca de e-mail expirada", "não foi confirmada a tempo", usuario)
        return None
    return troca


def solicitar_troca_email(usuario, novo_email, solicitado_por, ip=None):
    """Grava a troca como pendente; o usuario.email não muda. `novo_email` já vem validado
    e normalizado (validar_colaborador). Uma troca anterior ainda pendente é substituída.

    Quando o próprio dono pediu, o código já vai para o endereço novo; quando o RH trocou
    o e-mail de outra pessoa, o código só é enviado quando ela pedir, no próximo acesso
    (senão venceria antes disso). Devolve a mensagem de erro do envio, ou None.
    """
    TrocaEmailPendente.objects.filter(usuario=usuario).delete()
    TrocaEmailPendente.objects.create(usuario=usuario, novo_email=novo_email,
                                      solicitado_por=solicitado_por)
    proprio = solicitado_por.pk == usuario.pk
    registrar(LogSistema.Nivel.INFO, "Troca de e-mail solicitada",
              f"Matrícula {usuario.matricula}: {mascarar_email(usuario.email)} → "
              f"{mascarar_email(novo_email)}; aguardando confirmação "
              f"{'do próprio solicitante' if proprio else 'do colaborador'} pelo código "
              "enviado ao novo endereço", solicitado_por, ip)
    return enviar_codigo_troca(usuario, ip) if proprio else None


def enviar_codigo_troca(usuario, ip=None):
    """Envia (ou reenvia) o código ao endereço novo, respeitando o teto de códigos. O
    primeiro envio de cada troca dispensa o intervalo mínimo (a pessoa pode ter acabado de
    receber o código do login); os reenvios respeitam. Devolve a mensagem de erro, ou None.
    """
    troca = troca_pendente(usuario)
    if troca is None:
        return "Não há troca de e-mail pendente."
    motivo, espera, codigo = gerar_codigo_se_permitido(
        usuario, respeitar_intervalo=troca.codigo_enviado,
        finalidade=CodigoVerificacao.Finalidade.TROCA_EMAIL)
    if motivo == "teto":
        _registrar_teto(usuario, ip, espera)
        return mensagem_teto(espera)
    if motivo == "intervalo":
        return f"Aguarde {espera} minuto{'s' if espera > 1 else ''} para pedir um novo código."
    troca.codigo = codigo_pendente(usuario, CodigoVerificacao.Finalidade.TROCA_EMAIL)
    troca.save(update_fields=["codigo"])
    enviar_codigo_troca_email(usuario, troca.novo_email, codigo)   # mascarado em EmailEnviado
    return None


def confirmar_troca_email(usuario, digitado, ip=None):
    """Aplica a troca com o código válido: revalida a unicidade (RN-42), normaliza
    (RN-17), grava o e-mail e apaga a pendência. Devolve a mensagem de erro, ou None.
    """
    troca = troca_pendente(usuario)
    if troca is None:
        return "Não há troca de e-mail pendente ou ela expirou."
    if not troca.codigo_enviado:
        return 'Clique em "Enviar código" para receber o código no novo endereço.'
    pendente = troca.codigo
    if not confirmar_codigo(pendente, (digitado or "").strip()):
        erro = erro_de_codigo(pendente, usuario, ip,
                              "A troca foi cancelada e precisa ser solicitada de novo.")
        pendente.refresh_from_db()
        if not pendente.valido:
            _descartar_troca(troca, "Troca de e-mail cancelada",
                             "bloqueada por código incorreto", usuario, ip)
        return erro

    novo = (troca.novo_email or "").strip().lower()   # RN-17
    try:
        with transaction.atomic():
            conta = Usuario.objects.select_for_update().get(pk=usuario.pk)
            if Usuario.objects.exclude(pk=conta.pk).filter(email=novo).exists():   # RN-42
                _descartar_troca(troca, "Troca de e-mail cancelada",
                                 "recusada: o endereço passou a ser de outra conta", usuario, ip)
                return "Este endereço passou a ser usado por outra conta. A troca foi cancelada."
            anterior = conta.email
            conta.email = novo
            conta.save(update_fields=["email"])
            troca.delete()
    except IntegrityError:   # outra conta gravou o mesmo e-mail ao mesmo tempo
        return "Este endereço passou a ser usado por outra conta. A troca foi cancelada."
    registrar(LogSistema.Nivel.WARN, "E-mail alterado",
              f"Matrícula {conta.matricula}: {mascarar_email(anterior)} → {mascarar_email(novo)}; "
              "confirmado pelo código enviado ao novo endereço", usuario, ip)
    usuario.email = novo
    return None


def cancelar_troca_email(colaborador, cancelado_por, ip=None):
    """O RH desiste de uma troca pendente. Devolve a mensagem de erro, ou None."""
    troca = TrocaEmailPendente.objects.filter(usuario=colaborador).first()
    if troca is None:
        return "Não há troca de e-mail pendente para este colaborador."
    troca.delete()
    registrar(LogSistema.Nivel.INFO, "Troca de e-mail cancelada",
              f"Matrícula {colaborador.matricula}: troca para {mascarar_email(troca.novo_email)} "
              f"cancelada; o e-mail continua {mascarar_email(colaborador.email)}",
              cancelado_por, ip)
    return None


#RN-25 códigos de verificação (2FA e redefinição de senha)
def gerar_codigo_verificacao(usuario, finalidade=CodigoVerificacao.Finalidade.LOGIN):
    """RN-25 - código de 6 dígitos, uso único, para uma finalidade só.

    Vale VALIDADE_CODIGO_2FA_MIN minutos (login e redefinição) ou
    VALIDADE_CODIGO_TROCA_EMAIL_MIN (troca de e-mail). Devolve (registro, codigo). O banco
    guarda só o HMAC; o código em texto existe apenas na memória, para ir por e-mail.
    """
    codigo = f"{secrets.randbelow(1_000_000):06d}"
    chave = ("VALIDADE_CODIGO_TROCA_EMAIL_MIN"
             if finalidade == CodigoVerificacao.Finalidade.TROCA_EMAIL
             else "VALIDADE_CODIGO_2FA_MIN")
    registro = CodigoVerificacao.objects.create(
        usuario=usuario, finalidade=finalidade,
        codigo_hash=CodigoVerificacao.calcular_hash(usuario.pk, codigo),
        data_expiracao=timezone.now() + timedelta(minutes=settings.VIGENT[chave]),
    )
    return registro, codigo


def espera_para_reenviar(usuario):
    """
    Minutos que faltam para o usuário poder pedir outro código (0 = pode pedir).
    Vale para o 2FA e para a redefinição de senha, que usam a mesma tabela de códigos.

    Sem esse intervalo, cada pedido disparava um e-mail novo
    (inundação da caixa do colaborador e gasto da cota do Brevo) e liberava mais
    tentativas de adivinhar o código.
    """
    ultimo = (CodigoVerificacao.objects.filter(usuario=usuario)
              .order_by("-data_geracao").values_list("data_geracao", flat=True).first())
    if ultimo is None:
        return 0
    intervalo = timedelta(minutes=settings.VIGENT["INTERVALO_REENVIO_CODIGO_MIN"])
    restante = ultimo + intervalo - timezone.now()
    return math.ceil(restante.total_seconds() / 60) if restante.total_seconds() > 0 else 0


def espera_por_teto(usuario):
    """Minutos até o usuário poder receber outro código pelo teto de envios (0 = pode).

    Protege a cota do Brevo: no máximo MAX_CODIGOS_POR_HORA códigos na última hora e
    MAX_CODIGOS_POR_DIA nas últimas 24 horas, somando 2FA e redefinição de senha. O
    histórico é a própria tabela de códigos, consultada antes de gerar.
    """
    agora = timezone.now()
    esperas = []
    for janela, maximo in ((timedelta(hours=1), settings.VIGENT["MAX_CODIGOS_POR_HORA"]),
                           (timedelta(days=1), settings.VIGENT["MAX_CODIGOS_POR_DIA"])):
        recentes = list(CodigoVerificacao.objects
                        .filter(usuario=usuario, data_geracao__gt=agora - janela)
                        .order_by("-data_geracao")
                        .values_list("data_geracao", flat=True)[:maximo])
        if len(recentes) >= maximo:
            # libera quando o mais antigo dos últimos `maximo` sair da janela
            restante = recentes[-1] + janela - agora
            esperas.append(max(1, math.ceil(restante.total_seconds() / 60)))
    return max(esperas, default=0)


def mensagem_teto(espera):
    """Texto da tela quando o teto de códigos foi atingido."""
    if espera >= 60:
        horas = math.ceil(espera / 60)
        prazo = f"{horas} hora{'s' if horas > 1 else ''}"
    else:
        prazo = f"{espera} minuto{'s' if espera > 1 else ''}"
    return ("Limite de códigos de verificação atingido. Por segurança, novos envios estão "
            f"bloqueados temporariamente. Tente novamente em {prazo}.")


def _registrar_teto(usuario, ip, espera):
    registrar(LogSistema.Nivel.WARN, "Teto de códigos atingido",
              f"Envio de código bloqueado para {usuario.email} por {espera} min "
              "(proteção da cota de e-mails)", usuario, ip)
    registrar_acesso(identificacao=usuario.email, evento="Teto de códigos de verificação",
                     grupo=usuario.get_grupo_display(), ip=ip,
                     resultado="Bloqueado temporariamente")


def gerar_codigo_se_permitido(usuario, respeitar_intervalo=True,
                              finalidade=CodigoVerificacao.Finalidade.LOGIN):
    """Gera um código novo se o teto (e, quando pedido, o intervalo mínimo) permitir.
    O teto e o intervalo somam todas as finalidades (cota de e-mails).

    Devolve (motivo, espera, codigo): motivo None quando gerou, "teto" ou "intervalo"
    quando não gerou; espera em minutos; o código em texto, ou None.
    """
    with transaction.atomic():
        # trava a linha do usuário: dois pedidos simultâneos não passam juntos pelo teto
        # nem geram dois códigos
        Usuario.objects.select_for_update().get(pk=usuario.pk)
        espera = espera_por_teto(usuario)
        if espera:
            return "teto", espera, None
        if respeitar_intervalo:
            espera = espera_para_reenviar(usuario)
            if espera:
                return "intervalo", espera, None
        _, codigo = gerar_codigo_verificacao(usuario, finalidade)
    return None, 0, codigo


def enviar_codigo_login(usuario, ip):
    """RN-25 - senha correta: gera o código do segundo fator e envia ao titular.

    Devolve os minutos de bloqueio pelo teto de envios (0 = enviou).
    """
    motivo, espera, codigo = gerar_codigo_se_permitido(usuario, respeitar_intervalo=False)
    if motivo:
        _registrar_teto(usuario, ip, espera)
        return espera
    enviar_codigo_verificacao(usuario, codigo)
    registrar(LogSistema.Nivel.INFO, "Código de verificação enviado",
              f"Senha correta para {usuario.email}; aguardando segundo fator", ip=ip)
    return 0


def reenviar_codigo_login(usuario, ip=None):
    """Reenvia o código do segundo fator se o teto e o intervalo mínimo permitirem.

    Devolve a mensagem de erro para a tela, ou None quando enviou.
    """
    motivo, espera, codigo = gerar_codigo_se_permitido(usuario)
    if motivo == "teto":
        _registrar_teto(usuario, ip, espera)
        return mensagem_teto(espera)
    if motivo == "intervalo":
        return f"Aguarde {espera} minuto{'s' if espera > 1 else ''} para pedir um novo código."
    enviar_codigo_verificacao(usuario, codigo)
    return None


def solicitar_redefinicao(usuario, ip):
    """RF-23 - envia o código de redefinição de senha, respeitando o teto e o intervalo mínimo.

    Não devolve nada: a tela responde igual em todos os casos (RN-27).
    """
    motivo, espera, codigo = gerar_codigo_se_permitido(
        usuario, finalidade=CodigoVerificacao.Finalidade.REDEFINICAO)
    if codigo:
        enviar_codigo_redefinicao(usuario, codigo)
        registrar(LogSistema.Nivel.INFO, "Código de redefinição enviado",
                  f"Solicitação de redefinição para {usuario.email}", ip=ip)
    elif motivo == "teto":
        _registrar_teto(usuario, ip, espera)
    else:
        registrar(LogSistema.Nivel.WARN, "Código de redefinição não enviado",
                  f"Novo pedido para {usuario.email} antes do intervalo mínimo", ip=ip)


def codigo_pendente(usuario, finalidade=CodigoVerificacao.Finalidade.LOGIN):
    """O código mais recente ainda não utilizado do usuário para a finalidade, ou None.
    Um código de redefinição não vale no login, e vice-versa."""
    return (CodigoVerificacao.objects
            .filter(usuario=usuario, utilizado=False, finalidade=finalidade)
            .order_by("-data_geracao").first())


def confirmar_codigo(pendente, digitado):
    """RN-25 - aceita o código se estiver válido e conferir; marca como utilizado (uso único)."""
    if pendente and pendente.valido and pendente.confere(digitado):
        pendente.utilizado = True
        pendente.save()
        return True
    return False


def erro_de_codigo(pendente, usuario, ip, como_pedir_outro):
    """
    Conta o erro no código pendente e devolve a mensagem para a tela.

    Ao atingir MAX_TENTATIVAS_CODIGO o código é invalidado: nem o valor certo é aceito
    depois disso, e o usuário precisa solicitar um novo código.
    """
    if pendente is None or pendente.utilizado or timezone.now() >= pendente.data_expiracao:
        return "Código inválido ou expirado."

    limite = settings.VIGENT["MAX_TENTATIVAS_CODIGO"]
    bloqueio = f"Código bloqueado após {limite} tentativas incorretas. {como_pedir_outro}"
    if pendente.bloqueado:
        return bloqueio

    pendente.registrar_erro()
    if pendente.bloqueado:
        registrar(LogSistema.Nivel.WARN, "Código de verificação bloqueado",
                  f"{limite} tentativas incorretas para {usuario.email}", usuario, ip)
        return bloqueio
    return f"Código incorreto. Tentativas restantes: {limite - pendente.tentativas_erradas}."


#2FA por aplicativo autenticador (TOTP)
def autenticador_de(usuario):
    """O aplicativo autenticador ativo da conta, ou None."""
    return AutenticadorTOTP.objects.filter(usuario=usuario).first()


def totp_disponivel():
    """A ativação depende das chaves de TOTP_CHAVES; sem elas, ninguém ativa."""
    return cifra_disponivel()


def usa_aplicativo(usuario):
    """Cada usuário escolhe um meio só: com o aplicativo ativo, o segundo fator do login
    vem dele e o código por e-mail não vale para a conta."""
    return autenticador_de(usuario) is not None


def ativar_autenticador(usuario, segredo, digitado, ip=None):
    """Grava o aplicativo depois que o usuário digita um código válido do segredo que
    acabou de escanear. Devolve a mensagem de erro, ou None quando ativou.

    O passo do código usado na ativação já conta como usado: o mesmo código não vale
    no login logo em seguida.
    """
    if autenticador_de(usuario) is not None:
        return "A autenticação em duas etapas já está ativa."
    passo = passo_do_codigo(segredo, digitado)
    if passo is None:
        return "Código incorreto. Confira o código mostrado no aplicativo e tente de novo."
    try:
        with transaction.atomic():
            AutenticadorTOTP.objects.create(usuario=usuario, segredo_cifrado=cifrar(segredo),
                                            ultimo_passo=passo)
    except IntegrityError:   # dois envios simultâneos: o primeiro já ativou
        return "A autenticação em duas etapas já está ativa."
    registrar(LogSistema.Nivel.INFO, "Autenticação em duas etapas ativada",
              f"Aplicativo autenticador ativado por {usuario.email}", usuario, ip)
    return None


def verificar_codigo_aplicativo(usuario, digitado, ip=None):
    """Confere o código do aplicativo no login. Devolve a mensagem de erro, ou None.

    Recusa código reutilizado (mesmo passo de tempo ou anterior ao último aceito) e, após
    TOTP_MAX_TENTATIVAS erros, bloqueia o aplicativo por TOTP_BLOQUEIO_MIN minutos.
    """
    autenticador = autenticador_de(usuario)
    if autenticador is None:
        return "A autenticação pelo aplicativo não está ativa."
    maximo = settings.VIGENT["TOTP_MAX_TENTATIVAS"]
    minutos = settings.VIGENT["TOTP_BLOQUEIO_MIN"]
    bloqueio = (f"Código do aplicativo bloqueado após {maximo} tentativas incorretas. Tente de "
                f"novo em até {minutos} minutos.")
    if autenticador.bloqueado:
        return bloqueio
    try:
        segredo = autenticador.segredo
    except CifraIndisponivelError:
        registrar(LogSistema.Nivel.ERRO, "Aplicativo autenticador indisponível",
                  f"Segredo de {usuario.email} não pôde ser decifrado: confira TOTP_CHAVES",
                  usuario, ip)
        return "Não foi possível conferir o código do aplicativo agora. Procure o setor de RH."

    passo = passo_do_codigo(segredo, digitado, ultimo_passo=autenticador.ultimo_passo)
    if passo is not None and autenticador.consumir_passo(passo):
        return None
    reutilizado = passo is not None or passo_do_codigo(segredo, digitado) is not None
    if autenticador.registrar_erro():
        registrar(LogSistema.Nivel.WARN, "Aplicativo autenticador bloqueado",
                  f"{maximo} códigos incorretos para {usuario.email}; bloqueado por "
                  f"{minutos} min", usuario, ip)
        return bloqueio
    restantes = f"Tentativas restantes: {autenticador.tentativas_restantes}."
    if reutilizado:
        return f"Este código já foi usado. Aguarde o próximo código no aplicativo. {restantes}"
    return f"Código incorreto. {restantes}"


def desativar_autenticador(usuario, senha="", codigo="", ip=None):
    """Desliga o aplicativo, confirmando com a senha atual ou com um código válido.

    Devolve a mensagem de erro, ou None quando desativou.
    """
    if autenticador_de(usuario) is None:
        return "A autenticação em duas etapas não está ativa."
    if senha:
        if not usuario.check_password(senha):
            registrar(LogSistema.Nivel.WARN, "Desativação do 2FA recusada",
                      f"Senha incorreta ao desativar o aplicativo de {usuario.email}", usuario, ip)
            return "Senha incorreta."
        confirmado_por = "senha"
    elif codigo:
        erro = verificar_codigo_aplicativo(usuario, codigo, ip)
        if erro:
            return erro
        confirmado_por = "código do aplicativo"
    else:
        return "Informe a senha atual ou um código do aplicativo."
    AutenticadorTOTP.objects.filter(usuario=usuario).delete()
    registrar(LogSistema.Nivel.WARN, "Autenticação em duas etapas desativada",
              f"Aplicativo autenticador desativado por {usuario.email}; confirmado por "
              f"{confirmado_por}", usuario, ip)
    return None


def resetar_autenticador(colaborador, resetado_por, ip=None):
    """O RH desliga o aplicativo de quem perdeu o acesso a ele (celular perdido ou trocado):
    o login da conta volta a usar o código por e-mail. Devolve a mensagem de erro, ou None.
    """
    if not AutenticadorTOTP.objects.filter(usuario=colaborador).delete()[0]:
        return "Este colaborador não usa o aplicativo autenticador."
    registrar(LogSistema.Nivel.WARN, "Autenticação em duas etapas resetada pelo RH",
              f"Matrícula {colaborador.matricula} ({colaborador.email}): aplicativo autenticador "
              "desligado; o login volta a usar o código por e-mail", resetado_por, ip)
    return None


def rotacionar_chaves_totp():
    """Cifra de novo todos os segredos com a chave atual (a primeira de TOTP_CHAVES).

    Depois disso a chave antiga pode sair da lista. Devolve (recifrados, falhas): falha é
    segredo que nenhuma chave da lista decifra (a conta passa a entrar pelo e-mail).
    """
    recifrados, falhas = 0, []
    for autenticador in AutenticadorTOTP.objects.select_related("usuario"):
        try:
            novo = recifrar(autenticador.segredo_cifrado)
        except CifraIndisponivelError:
            falhas.append(autenticador.usuario.email)
            continue
        AutenticadorTOTP.objects.filter(pk=autenticador.pk).update(segredo_cifrado=novo)
        recifrados += 1
    registrar(LogSistema.Nivel.WARN if falhas else LogSistema.Nivel.OK,
              "Chaves do aplicativo autenticador trocadas",
              f"{recifrados} segredo(s) cifrado(s) com a chave atual; {len(falhas)} sem chave "
              "válida", None)
    return recifrados, falhas


#RN-33 termo de uso versionado
def registrar_aceite(usuario, ip=None):
    """Grava o aceite da versão vigente. Devolve o aceite (o já existente, se houver)."""
    termo = TermoUso.vigente()
    if termo is None:
        return None
    anterior = usuario.ultimo_aceite
    try:
        with transaction.atomic():
            aceite = AceiteTermo.objects.create(usuario=usuario, termo=termo, ip=ip)
    except IntegrityError:   # dois envios simultâneos: o primeiro já registrou
        return AceiteTermo.objects.get(usuario=usuario, termo=termo)

    detalhe = f"Versão {termo.versao}"
    if anterior is not None:
        detalhe += f" (antes: versão {anterior.termo.versao})"
    registrar(LogSistema.Nivel.INFO, "Termo de uso aceito", detalhe, usuario, ip)
    return aceite


def publicar_termo(dados, publicado_por, ip):
    """Publica uma versão nova do termo. Quem publicou escreveu o texto: o aceite dele já
    fica registrado. Todos os outros precisam aceitar no próximo acesso."""
    with transaction.atomic():
        termo = TermoUso.objects.create(publicado_por=publicado_por, **dados)
        registrar(LogSistema.Nivel.WARN, "Nova versão do termo de uso publicada",
                  f"Versão {termo.versao}: todos precisam aceitar no próximo acesso",
                  publicado_por, ip)
    registrar_aceite(publicado_por, ip)
    return termo


#RN-34/RN-35 desligamento e pseudonimização
DIAS_COFRE_REIDENTIFICACAO = 90
DOMINIO_PSEUDONIMO = "pseudonimizado.invalid"
PREFIXO_PSEUDONIMO = "DESL-"


def gerar_pseudonimo():
    """Pseudônimo aleatório (DESL-3F9A2C1B), sem relação com a matrícula: quem conhece a
    matrícula não chega ao desligado. Vale como matrícula no formato padrão."""
    while True:
        pseudonimo = f"{PREFIXO_PSEUDONIMO}{secrets.token_hex(4).upper()}"
        if not (Usuario.objects.filter(matricula=pseudonimo).exists()
                or Reidentificacao.objects.filter(pseudonimo=pseudonimo).exists()):
            return pseudonimo


def email_pseudonimo(pseudonimo):
    return f"{pseudonimo.lower()}@{DOMINIO_PSEUDONIMO}"


def motivo_para_nao_remover(usuario, removido_por):
    """RN-36 - o RH não remove a própria conta. Devolve a mensagem, ou None se pode."""
    if usuario.pk == removido_por.pk:
        return "Você não pode remover a sua própria conta."
    return None


@transaction.atomic
def remover_colaborador(usuario, registrado_por):
    """
    Desliga o colaborador: substitui matrícula, nome e e-mail por um pseudônimo aleatório,
    apaga o cargo, guarda os originais no cofre de reidentificação (expurgo em 90 dias),
    pseudonimiza a trilha de auditoria e encerra o acesso. Nada é apagado: histórico de
    treinamento e certificados continuam vinculados ao mesmo registro (LGPD, art. 16, I).
    """
    usuario = Usuario.objects.select_for_update().get(pk=usuario.pk)
    if usuario.pseudonimizado:
        return usuario

    original = {"matricula": usuario.matricula, "nome": usuario.nome, "email": usuario.email,
                "primeiro_nome": usuario.get_short_name()}
    pseudonimo = gerar_pseudonimo()
    hoje = timezone.localdate()
    Reidentificacao.objects.create(
        usuario=usuario,
        matricula=usuario.matricula,
        pseudonimo=pseudonimo,
        nome_original=usuario.nome,
        email_original=usuario.email,
        cargo_original=usuario.cargo,
        data_desligamento=hoje,
        registrado_por=registrado_por,
        data_exclusao=hoje + timedelta(days=DIAS_COFRE_REIDENTIFICACAO),
    )

    # o save() recusa mudar a matrícula; a pseudonimização é a exceção prevista
    Usuario.objects.filter(pk=usuario.pk).update(matricula=pseudonimo)
    usuario.matricula = pseudonimo
    usuario.nome = pseudonimo
    usuario.email = email_pseudonimo(pseudonimo)
    usuario.cargo = ""
    usuario.is_active = False
    usuario.pseudonimizado = True
    usuario.set_unusable_password()
    usuario.save()
    CodigoVerificacao.objects.filter(usuario=usuario).delete()
    AutenticadorTOTP.objects.filter(usuario=usuario).delete()
    TrocaEmailPendente.objects.filter(usuario=usuario).delete()

    pseudonimizar_trilha(pseudonimo=pseudonimo, email_pseudonimo=usuario.email,
                         usuario_id=usuario.pk, **original)

    # O detalhe do log não leva nenhum dado original, senão a pseudonimização seria inócua.
    registrar(LogSistema.Nivel.WARN, "Colaborador removido",
              f"Colaborador desligado: matrícula, nome e e-mail substituídos por {pseudonimo} "
              "no cadastro e na trilha de auditoria; originais no cofre de reidentificação "
              f"até {hoje + timedelta(days=DIAS_COFRE_REIDENTIFICACAO):%d/%m/%Y}",
              registrado_por)
    return usuario


def expurgar_reidentificacoes(hoje=None):
    """
    Exclui do cofre os dados originais cujo prazo de 90 dias venceu. Depois disso o
    pseudônimo não pode mais ser revertido. Retorna (avaliados, expurgados).
    """
    hoje = hoje or timezone.localdate()
    avaliados = Reidentificacao.objects.count()
    vencidos = Reidentificacao.objects.filter(data_exclusao__lte=hoje)
    pseudonimos = list(vencidos.values_list("pseudonimo", flat=True))
    if pseudonimos:
        vencidos.delete()
        registrar(LogSistema.Nivel.OK, "Dados de reidentificação expurgados",
                  f"{len(pseudonimos)} registro(s): {', '.join(pseudonimos)}"[:500])
    return avaliados, len(pseudonimos)
