"""Autenticação, definição de senha e cadastro de colaboradores.

As regras ficam em contas/services.py; aqui ficam a requisição, a sessão, as mensagens
da tela.
"""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.utils.safestring import mark_safe

from auditoria.models import LogSistema
from auditoria.services import registrar, registrar_acesso
from contas.models import Departamento, TermoUso, Usuario
from contas.rede import ip_do_cliente
from contas.services import (
    alterar_colaborador,
    bloqueado_por_forca_bruta,
    codigo_pendente,
    confirmar_codigo,
    criar_colaborador,
    enviar_codigo_login,
    erro_de_codigo,
    pode_ser_editado,
    reenviar_codigo_login,
    registrar_aceite,
    solicitar_redefinicao,
    validar_colaborador,
    valor_legivel,
)
from contas.sessao import marcar_sessao_ativa
from contas.termos import formatar_termo


def _ip(request):
    return ip_do_cliente(request)


def _destino_seguro(request, destino):
    """Endereço para onde voltar depois do login, só se for deste mesmo site (evita o
    redirecionamento aberto: ?next=https://site-malicioso não é seguido)."""
    if destino and destino.startswith("/") and url_has_allowed_host_and_scheme(
            destino, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return destino
    return None


def login_admin(request):
    """O login do Django Admin passa pelo login do Vigent, com a verificação em duas etapas.

    O formulário padrão do Admin aceitaria só e-mail e senha; com isto, a única porta de
    entrada é a do Vigent. Depois do código, a pessoa volta para a página do Admin pedida.
    GET e POST são redirecionados: um POST direto com e-mail e senha não autentica ninguém.
    """
    destino = _destino_seguro(request, request.GET.get("next")) or reverse("admin:index")
    return redirect(f"{reverse('contas:login')}?{urlencode({'next': destino})}")


def senha_minima():
    """RN-28 - tamanho mínimo da senha, configurável em VIGENT["SENHA_MINIMA"] (RNF-10)."""
    return settings.VIGENT["SENHA_MINIMA"]


def tela_login(request):
    if request.user.is_authenticated:
        return redirect("core:inicio")

    erro = None
    if request.method == "POST":
        email = (request.POST.get("email") or "").strip().lower()   # RN-17
        senha = request.POST.get("senha") or ""
        ip = _ip(request)

        if bloqueado_por_forca_bruta(email, ip):
            erro = ("Muitas tentativas de acesso em pouco tempo. Aguarde alguns "
                    "minutos antes de tentar novamente.")
            registrar_acesso(
                identificacao=email or "-", evento="Bloqueio por força bruta",
                grupo="-", ip=ip, resultado="Bloqueado temporariamente")
            registrar(LogSistema.Nivel.WARN, "Login bloqueado",
                      f"Limite de {settings.VIGENT['MAX_TENTATIVAS_LOGIN']} tentativas "
                      f"excedido para {email or ip}")
            return render(request, "contas/login.html", {"erro": erro})

        usuario = authenticate(request, username=email, password=senha)

        if usuario is None:
            existente = Usuario.objects.filter(email=email).first()
            if existente and not existente.is_active:
                erro = "Conta desativada. Procure o setor de RH."   # RN-16
                registrar_acesso(
                    identificacao=email, evento="Tentativa de login",
                    grupo="-", ip=ip, resultado="Conta desativada")
                registrar(LogSistema.Nivel.WARN, "Login recusado",
                          f"Conta desativada - {email}")
            else:
                erro = "E-mail ou senha inválidos."
                registrar_acesso(
                    identificacao=email or "-", evento="Credencial inválida",
                    grupo="-", ip=ip, resultado="Negado")
        elif usuario.senha_provisoria:   # RN-26 - 2FA dispensado no primeiro acesso
            login(request, usuario)
            registrar_acesso(
                identificacao=usuario.email, evento="Login realizado",
                grupo=usuario.get_grupo_display(), ip=ip, resultado="Autorizado")
            registrar(LogSistema.Nivel.INFO, "Login realizado (senha provisória)",
                      f"{usuario.nome} - grupo {usuario.get_grupo_display()}; "
                      f"2FA dispensado no primeiro acesso", usuario, ip)
            return redirect("contas:definir_senha")
        else:
            enviar_codigo_login(usuario, ip)
            request.session["pre_2fa_usuario_id"] = usuario.id
            # para onde voltar depois do código (ex.: o Django Admin); só destino interno
            destino = _destino_seguro(request, request.GET.get("next"))
            if destino:
                request.session["destino_pos_login"] = destino
            else:
                request.session.pop("destino_pos_login", None)
            return redirect("contas:verificar_codigo")

    return render(request, "contas/login.html", {"erro": erro})

def sair(request):
    logout(request)
    return redirect("contas:login")


def ver_politica_privacidade(request):
    """RF-24 - política de privacidade disponível ao colaborador (versão vigente)."""
    termo = TermoUso.vigente()
    return render(request, "contas/politica_privacidade.html", {
        "termo": termo,
        "conteudo": mark_safe(formatar_termo(termo.conteudo)) if termo else "",
    })

#obrigatorio apos o login, para que o usuario troque a senha provisoria
@login_required
def definir_senha(request):
    """RN-18 - troca obrigatória no primeiro acesso."""
    if not request.user.senha_provisoria:
        return redirect("core:inicio")

    erro = None
    if request.method == "POST":
        nova = request.POST.get("nova1") or ""
        repetida = request.POST.get("nova2") or ""
        if len(nova) < senha_minima():
            erro = f"A senha deve ter ao menos {senha_minima()} caracteres."
        elif nova != repetida:
            erro = "As senhas não coincidem."
        elif request.user.check_password(nova):
            erro = "A nova senha deve ser diferente da provisória."
        else:
            request.user.set_password(nova)
            request.user.senha_provisoria = False
            request.user.save()
            update_session_auth_hash(request, request.user)
            marcar_sessao_ativa(request, request.user)   # a chave da sessão mudou acima
            registrar(LogSistema.Nivel.INFO, "Senha alterada",
                      "Troca obrigatória concluída", request.user)
            messages.success(request, "Senha definida com sucesso.")
            return redirect("core:inicio")

    return render(request, "contas/definir_senha.html", {"erro": erro, "senha_minima": senha_minima()})

@login_required
def cadastrar_colaborador(request):
    """RF-17, RF-18, RN-15, RN-19, RN-20."""
    if not request.user.e_rh:
        return redirect("core:inicio")

    erro = None
    if request.method == "POST":
        erro, dados = validar_colaborador(request.POST)
        if not erro:
            novo = criar_colaborador(dados, request.user)
            messages.success(
                request,
                f"Matrícula {novo.matricula} atribuída. "
                f"As credenciais foram enviadas para {dados['email']}.")
            return redirect("core:rh_colaboradores")

    return render(request, "contas/cadastrar.html", {
        "erro": erro,
        "departamentos": Departamento.objects.all(),
        "grupos": Usuario.Grupo.choices,
        "valores": request.POST,
    })


@login_required
def editar_colaborador(request, usuario_id):
    """RF-04, RN-02, RN-42 - o RH corrige o cadastro ou muda o colaborador de departamento.

    Os treinamentos exigidos passam a ser os do novo departamento na hora (RN-02);
    certificados já emitidos continuam valendo. Conta desligada não é editada: os
    dados pseudonimizados não podem voltar a identificar o titular (RN-34).
    """
    if not request.user.e_rh:
        return redirect("core:inicio")

    colaborador = get_object_or_404(Usuario.objects.select_related("departamento"), pk=usuario_id)
    if not pode_ser_editado(colaborador):
        messages.error(request, "Conta desligada não pode ser editada.")
        return redirect("core:rh_colaboradores")
    propria_conta = colaborador.pk == request.user.pk

    erro = None
    if request.method == "POST":
        erro, dados = validar_colaborador(request.POST, editando=colaborador)
        if not erro:
            erro, alterados = alterar_colaborador(colaborador, dados, request.user)
        if not erro:
            if not alterados:
                messages.info(request, "Nenhuma alteração para salvar.")
                return redirect("core:rh_colaboradores")

            aviso = f"Dados da matrícula {colaborador.matricula} atualizados."
            if "departamento_id" in alterados:
                aviso += (" Os treinamentos exigidos passam a ser os do departamento "
                          f"{valor_legivel(colaborador, 'departamento_id')}.")
            messages.success(request, aviso)
            return redirect("core:rh_colaboradores")
        valores = request.POST
    else:
        valores = {"nome": colaborador.nome, "email": colaborador.email, "cargo": colaborador.cargo,
                   "departamento": str(colaborador.departamento_id or ""), "grupo": colaborador.grupo}

    return render(request, "contas/cadastrar.html", {
        "erro": erro,
        "colaborador": colaborador,
        "propria_conta": propria_conta,
        "departamentos": Departamento.objects.all(),
        "grupos": Usuario.Grupo.choices,
        "valores": valores,
    })

def verificar_codigo(request):
    """RF-21, RN-25 - segundo fator por código enviado por e-mail."""
    usuario_id = request.session.get("pre_2fa_usuario_id")
    if not usuario_id:
        return redirect("contas:login")
    usuario = Usuario.objects.filter(pk=usuario_id).first()
    if usuario is None:
        del request.session["pre_2fa_usuario_id"]
        return redirect("contas:login")

    erro = None
    if request.method == "POST":
        if "reenviar" in request.POST:
            espera = reenviar_codigo_login(usuario)
            if espera:
                erro = (f"Aguarde {espera} minuto{'s' if espera > 1 else ''} "
                        f"para pedir um novo código.")
            else:
                messages.success(request, "Um novo código foi enviado.")
        else:
            digitado = (request.POST.get("codigo") or "").strip()
            pendente = codigo_pendente(usuario)
            if confirmar_codigo(pendente, digitado):
                del request.session["pre_2fa_usuario_id"]
                destino = request.session.pop("destino_pos_login", None)
                login(request, usuario)
                ip = _ip(request)
                registrar_acesso(
                    identificacao=usuario.email, evento="Login realizado",
                    grupo=usuario.get_grupo_display(), ip=ip, resultado="Autorizado")
                registrar(LogSistema.Nivel.INFO, "Login realizado",
                          f"{usuario.nome} - grupo {usuario.get_grupo_display()}",
                          usuario, ip)
                if usuario.senha_provisoria:
                    return redirect("contas:definir_senha")
                return redirect(destino or "core:inicio")
            else:
                erro = erro_de_codigo(pendente, usuario, _ip(request),
                                      'Clique em "Reenviar código" para receber outro.')

    return render(request, "contas/verificar_codigo.html", {"erro": erro, "email": usuario.email})

def esqueci_senha(request):
    """RF-23, RN-27 - a resposta não revela se o e-mail está cadastrado."""
    erro = None
    if request.method == "POST":
        email = (request.POST.get("email") or "").strip().lower()
        if not email:
            erro = "Informe seu e-mail corporativo."
        else:
            usuario = Usuario.objects.filter(email=email, is_active=True).first()
            if usuario:
                solicitar_redefinicao(usuario, _ip(request))
            # RN-27: a mesma resposta em todos os casos (cadastrado, não cadastrado ou dentro
            # do intervalo), para a tela não revelar quais e-mails existem no sistema.
            request.session["reset_email"] = email
            intervalo = settings.VIGENT["INTERVALO_REENVIO_CODIGO_MIN"]
            messages.success(request, "Se o e-mail informado estiver cadastrado, um código foi "
                                      f"enviado. Um novo código só pode ser pedido {intervalo} "
                                      "minutos depois do anterior.")
            return redirect("contas:redefinir_senha")

    return render(request, "contas/esqueci_senha.html", {"erro": erro})


def redefinir_senha(request):
    """RF-23, RN-25, RN-28 - redefinição por código, senha com o tamanho mínimo configurado."""
    email = request.session.get("reset_email")
    if not email:
        return redirect("contas:esqueci_senha")

    erro = None
    if request.method == "POST":
        codigo_digitado = (request.POST.get("codigo") or "").strip()
        nova = request.POST.get("nova1") or ""
        repetida = request.POST.get("nova2") or ""

        usuario = Usuario.objects.filter(email=email, is_active=True).first()
        pendente = codigo_pendente(usuario) if usuario else None

        if len(nova) < senha_minima():
            erro = f"A senha deve ter ao menos {senha_minima()} caracteres."
        elif nova != repetida:
            erro = "As senhas não coincidem."
        elif not usuario or not confirmar_codigo(pendente, codigo_digitado):
            erro = erro_de_codigo(pendente, usuario, _ip(request),
                                  'Clique em "Pedir um novo código" para receber outro.')
        else:
            usuario.set_password(nova)
            usuario.senha_provisoria = False
            usuario.save()
            del request.session["reset_email"]
            registrar(LogSistema.Nivel.INFO, "Senha redefinida",
                      "Redefinição via 'esqueci minha senha' concluída", usuario)
            messages.success(request, "Senha redefinida com sucesso. Faça login com a nova senha.")
            return redirect("contas:login")

    return render(request, "contas/redefinir_senha.html",
                  {"erro": erro, "email": email, "senha_minima": senha_minima()})
@login_required
def aceitar_termo(request):
    """RF-24, RN-33 - aceite obrigatório da versão vigente do termo de uso.

    Quem já aceitou uma versão anterior vê o aviso de atualização e o resumo das mudanças.
    """
    termo = TermoUso.vigente()
    if termo is None or not request.user.precisa_aceitar_termo:
        return redirect("core:inicio")

    erro = None
    if request.method == "POST":
        # O formulário informa a versão lida: se outra foi publicada nesse meio tempo,
        # o aceite não vale para ela e a tela é mostrada de novo com o texto novo.
        if request.POST.get("versao") != termo.versao:
            erro = "O termo foi atualizado enquanto você lia. Leia a versão atual para continuar."
        elif request.POST.get("aceito") == "on":
            registrar_aceite(request.user, _ip(request))
            return redirect("core:inicio")
        else:
            erro = "É necessário marcar a caixa de aceite para continuar."

    return render(request, "contas/aceitar_termo.html", {
        "erro": erro,
        "termo": termo,
        "conteudo": mark_safe(formatar_termo(termo.conteudo)),
        "aceite_anterior": request.user.ultimo_aceite,
    })

@login_required
def meus_dados(request):
    """Dados cadastrais do próprio usuário, somente leitura (RF-25, RN-37, LGPD, art. 18, II - acesso aos dados)."""
    usuario = (Usuario.objects
               .select_related("departamento")
               .only("nome", "matricula", "cargo", "data_cadastro", "departamento__nome")
               .get(pk=request.user.pk))
    return render(request, "contas/meus_dados.html",
                  {"usuario": usuario, "aceite": request.user.ultimo_aceite})
