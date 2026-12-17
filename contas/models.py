"""Identidade, organização e credenciais de acesso."""
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from contas.cifra import decifrar


class Departamento(models.Model):
    nome = models.CharField(max_length=80, unique=True)

    class Meta:
        ordering = ["nome"]
        verbose_name_plural = "departamentos"

    def __str__(self):
        return self.nome

def normalizar_matricula(valor):
    """Matrícula sem espaços e em maiúsculas (" ab 12 " vira "AB12")."""
    return re.sub(r"\s+", "", str(valor or "")).upper()


def matricula_no_formato(valor):
    """Confere o formato de VIGENT["MATRICULA_FORMATO"]. A matrícula compõe o pseudônimo
    colab<matrícula> e o e-mail do desligamento, por isso o formato é restrito."""
    return re.fullmatch(settings.VIGENT["MATRICULA_FORMATO"], valor or "") is not None


def validar_formato_matricula(valor):
    """Validador do campo (Django Admin e full_clean)."""
    if not matricula_no_formato(normalizar_matricula(valor)):
        raise ValidationError("Matrícula em formato inválido: use letras, números e hífen, "
                              "até 20 caracteres.")


class UsuarioManager(BaseUserManager):
    """RN-17 - o endereço é sempre normalizado antes de gravar."""

    """normaliza o email para minusculo e remove espaços em branco antes de gravar no banco de dados."""
    def normalize_email(self, email):
        return (email or "").strip().lower()

    @transaction.atomic
    def create_user(self, email, nome, password=None, aceite_termo_vigente=False, **extra):
        """Com aceite_termo_vigente=True, a conta já nasce com o aceite da versão vigente do
        termo de uso (usado pela carga de demonstração e pelos testes)."""
        if not email:
            raise ValueError("O endereço de correio eletrônico é obrigatório.")
        email = self.normalize_email(email)
        usuario = self.model(email=email, nome=nome, **extra)
        usuario.set_password(password)
        usuario.save(using=self._db)
        if aceite_termo_vigente:
            termo = TermoUso.vigente()
            if termo is not None:
                AceiteTermo.objects.create(usuario=usuario, termo=termo)
        return usuario

    def create_superuser(self, email, nome, password=None, **extra):
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        extra.setdefault("grupo", Usuario.Grupo.RH)
        extra.setdefault("senha_provisoria", False)
        return self.create_user(email, nome, password, **extra)


class Usuario(AbstractBaseUser, PermissionsMixin):
    class Grupo(models.TextChoices):
        COLABORADOR = "COLABORADOR", "Colaborador"
        RH = "RH", "RH"

    # Matrícula original do colaborador na empresa, informada pelo RH no cadastro. Única e
    # imutável depois de gravada. No desligamento vira o pseudônimo (DESL-...), e a original
    # fica só no cofre de reidentificação.
    matricula = models.CharField(max_length=20, unique=True, validators=[validar_formato_matricula])
    nome = models.CharField(max_length=120)
    email = models.EmailField(unique=True)
    cargo = models.CharField(max_length=80, blank=True)
    departamento = models.ForeignKey(
        Departamento, on_delete=models.PROTECT, related_name="colaboradores",
        null=True, blank=True,
    )
    grupo = models.CharField(max_length=12, choices=Grupo.choices, default=Grupo.COLABORADOR)

    senha_provisoria = models.BooleanField(default=True)
    # RN-26 - quando a senha provisória atual foi gerada; vazia sem senha provisória.
    senha_provisoria_gerada_em = models.DateTimeField(null=True, blank=True, editable=False)
    pseudonimizado = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    data_cadastro = models.DateTimeField(default=timezone.now, editable=False)
    # Sessão única: só a sessão do último login vale; as outras são encerradas no próximo acesso.
    sessao_ativa = models.CharField(max_length=40, blank=True, editable=False)
    # O aceite do termo de uso fica em AceiteTermo, um registro por versão aceita (RN-33).

    objects = UsuarioManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["nome", "matricula"]

    class Meta:
        ordering = ["nome"]
        verbose_name_plural = "usuários"

    def __str__(self):
        return f"{self.matricula} - {self.nome}"

    def save(self, *args, **kwargs):
        self.email = (self.email or "").strip().lower()
        self._conferir_matricula(kwargs.get("update_fields"))
        # Rede de segurança: quem grava uma senha provisória sem informar a data (ex.: o
        # Admin) começa a contar o prazo agora. Nunca estende um prazo já em curso.
        if not self.senha_provisoria:
            self.senha_provisoria_gerada_em = None
        elif self.senha_provisoria_gerada_em is None:
            self.senha_provisoria_gerada_em = timezone.now()
        super().save(*args, **kwargs)

    def _conferir_matricula(self, update_fields):
        """Matrícula obrigatória, no formato configurado e imutável depois de gravada.

        A única correção possível (erro de digitação antes do primeiro acesso) é feita
        por contas.services.corrigir_matricula, com auditoria, e não passa por aqui.
        """
        if update_fields is not None and "matricula" not in update_fields:
            return
        if self.pseudonimizado:   # a matrícula já é o pseudônimo, gravado pelo desligamento
            return
        self.matricula = normalizar_matricula(self.matricula)
        if not matricula_no_formato(self.matricula):
            raise ValueError("Matrícula ausente ou em formato inválido.")
        if self._state.adding:
            return
        gravada = (Usuario.objects.filter(pk=self.pk)
                   .values_list("matricula", flat=True).first())
        if gravada is not None and gravada != self.matricula:
            raise ValueError("A matrícula não pode ser alterada.")

    @property
    def e_rh(self):
        return self.grupo == self.Grupo.RH

    @property
    def senha_provisoria_expirada(self):
        """RN-26 - a senha provisória passou de VIGENT["VALIDADE_SENHA_PROVISORIA_HORAS"].

        Sem data registrada conta como expirada: na dúvida, a porta fica fechada.
        """
        if not self.senha_provisoria:
            return False
        if self.senha_provisoria_gerada_em is None:
            return True
        validade = timezone.timedelta(hours=settings.VIGENT["VALIDADE_SENHA_PROVISORIA_HORAS"])
        return timezone.now() >= self.senha_provisoria_gerada_em + validade

    def get_short_name(self):
        return self.nome.split(" ")[0]

    @property
    def aceite_vigente(self):
        """Aceite da versão vigente do termo, ou None se ainda falta aceitar (RN-33)."""
        termo = TermoUso.vigente()
        if termo is None:
            return None
        return self.aceites_termo.filter(termo=termo).select_related("termo").first()

    @property
    def precisa_aceitar_termo(self):
        """Há termo publicado e a pessoa ainda não aceitou a versão vigente."""
        return TermoUso.vigente() is not None and self.aceite_vigente is None

    @property
    def ultimo_aceite(self):
        return self.aceites_termo.select_related("termo").order_by("-data_hora").first()


class TermoUso(models.Model):
    """RN-33 - cada versão publicada do termo de uso e política de privacidade.

    Vigente é a versão publicada mais recente. Uma versão publicada não é editada nem apagada:
    para mudar o texto, publica-se uma versão nova (Django Admin), e todos precisam aceitá-la
    no próximo acesso. Assim fica comprovado qual texto cada pessoa aceitou.
    """

    versao = models.CharField(max_length=10, unique=True, help_text="Ex.: 1.1")
    conteudo = models.TextField(
        help_text="Texto completo em HTML simples: títulos (h3), parágrafos, listas e tabelas.")
    resumo_alteracoes = models.TextField(
        blank=True, help_text="O que mudou em relação à versão anterior. Aparece para quem "
                              "precisa aceitar de novo.")
    publicado_em = models.DateTimeField(default=timezone.now, editable=False)
    publicado_por = models.ForeignKey(
        Usuario, on_delete=models.PROTECT, null=True, blank=True, editable=False,
        related_name="termos_publicados")

    class Meta:
        ordering = ["-publicado_em", "-id"]
        verbose_name = "termo de uso"
        verbose_name_plural = "termos de uso"

    def __str__(self):
        return f"Versão {self.versao} ({timezone.localtime(self.publicado_em):%d/%m/%Y})"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("Versão publicada não pode ser alterada: publique uma versão nova.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Versão publicada não pode ser apagada.")

    @classmethod
    def vigente(cls):
        return cls.objects.order_by("-publicado_em", "-id").first()


class AceiteTermo(models.Model):
    """RN-33 - registro de que a pessoa aceitou uma versão do termo (prova do aceite, LGPD)."""

    usuario = models.ForeignKey(Usuario, on_delete=models.CASCADE, related_name="aceites_termo")
    termo = models.ForeignKey(TermoUso, on_delete=models.PROTECT, related_name="aceites")
    data_hora = models.DateTimeField(default=timezone.now, editable=False)
    ip = models.GenericIPAddressField(null=True, blank=True, editable=False)

    class Meta:
        unique_together = [("usuario", "termo")]
        ordering = ["-data_hora"]
        verbose_name = "aceite do termo"
        verbose_name_plural = "aceites do termo"

    def __str__(self):
        return f"{self.usuario} - versão {self.termo.versao}"

class Reidentificacao(models.Model):
    """Cofre de dados originais de colaboradores desligados (RN-35)."""

    usuario = models.OneToOneField(Usuario, on_delete=models.CASCADE, related_name="reidentificacao")
    matricula = models.CharField(max_length=20)
    pseudonimo = models.CharField(max_length=25)   # DESL- + 8 caracteres aleatórios
    nome_original = models.CharField(max_length=120)
    email_original = models.EmailField()
    cargo_original = models.CharField(max_length=80, blank=True)
    data_desligamento = models.DateField(default=timezone.localdate)
    registrado_por = models.ForeignKey(
        Usuario, on_delete=models.PROTECT, related_name="desligamentos_registrados"
    )
    data_exclusao = models.DateField()

    class Meta:
        verbose_name = "reidentificação"
        verbose_name_plural = "reidentificações"

    def __str__(self):
        return f"{self.pseudonimo} (expurgo em {self.data_exclusao:%d/%m/%Y})"


class CodigoVerificacao(models.Model):
    """Código de 6 dígitos enviado por e-mail pela API do Brevo (RN-25).

    O código não é gravado: fica só o HMAC-SHA256 dele, com chave derivada da SECRET_KEY
    Sem a SECRET_KEY, que não fica no banco, não dá para ficar testando n codigos.
    A finalidade separa os usos: um código só vale para aquilo que o gerou.
    """

    SAL_HMAC = "vigent.contas.CodigoVerificacao"

    class Finalidade(models.TextChoices):
        LOGIN = "LOGIN", "Segundo fator do login"
        REDEFINICAO = "REDEFINICAO", "Redefinição de senha"
        TROCA_EMAIL = "TROCA_EMAIL", "Confirmação de troca de e-mail"

    usuario = models.ForeignKey(Usuario, on_delete=models.CASCADE, related_name="codigos")
    finalidade = models.CharField(max_length=12, choices=Finalidade.choices,
                                  default=Finalidade.LOGIN)
    codigo_hash = models.CharField(max_length=64, editable=False)
    data_geracao = models.DateTimeField(auto_now_add=True)
    data_expiracao = models.DateTimeField()
    utilizado = models.BooleanField(default=False)
    tentativas_erradas = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["-data_geracao"]
        verbose_name = "código de verificação"
        verbose_name_plural = "códigos de verificação"

    def __str__(self):
        # O código em si não aparece: é o segundo fator do login.
        return f"Código de verificação de {self.usuario}"

    @property
    def bloqueado(self):
        return self.tentativas_erradas >= settings.VIGENT["MAX_TENTATIVAS_CODIGO"]

    @property
    def valido(self):
        return (not self.utilizado and not self.bloqueado
                and timezone.now() < self.data_expiracao)

    @classmethod
    def calcular_hash(cls, usuario_id, codigo):
        # O id do usuário entra na mensagem: o mesmo código para duas pessoas gera hashes diferentes.
        return salted_hmac(cls.SAL_HMAC, f"{usuario_id}:{codigo}", algorithm="sha256").hexdigest()

    def confere(self, digitado):
        """Compara os HMACs em tempo constante; o código digitado nunca é comparado em texto."""
        return secrets.compare_digest(self.calcular_hash(self.usuario_id, digitado or ""),
                                      self.codigo_hash)

    def registrar_erro(self):
        """Conta um erro de forma atômica; ao atingir o limite o código deixa de valer."""
        (CodigoVerificacao.objects
         .filter(pk=self.pk, tentativas_erradas__lt=settings.VIGENT["MAX_TENTATIVAS_CODIGO"])
         .update(tentativas_erradas=models.F("tentativas_erradas") + 1))
        self.refresh_from_db(fields=["tentativas_erradas"])


class AutenticadorTOTP(models.Model):
    """Segundo fator por aplicativo autenticador (TOTP).

    O segredo fica cifrado com as chaves de TOTP_CHAVES (contas/cifra.py). O código de 6
    dígitos não é gravado: é calculado na hora a partir do segredo e do relógio. Do último
    código aceito fica só o número do passo de tempo, para o mesmo código não valer de novo.
    """

    usuario = models.OneToOneField(Usuario, on_delete=models.CASCADE, related_name="autenticador")
    segredo_cifrado = models.TextField(editable=False)
    ativado_em = models.DateTimeField(auto_now_add=True)
    ultimo_passo = models.BigIntegerField(null=True, blank=True, editable=False)
    tentativas_erradas = models.PositiveSmallIntegerField(default=0)
    bloqueado_ate = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "aplicativo autenticador"
        verbose_name_plural = "aplicativos autenticadores"

    def __str__(self):
        return f"Aplicativo autenticador de {self.usuario}"

    @property
    def segredo(self):
        """Segredo em texto, só na memória. Levanta CifraIndisponivelError sem a chave."""
        return decifrar(self.segredo_cifrado)

    @property
    def bloqueado(self):
        return self.bloqueado_ate is not None and timezone.now() < self.bloqueado_ate

    @property
    def tentativas_restantes(self):
        return max(0, settings.VIGENT["TOTP_MAX_TENTATIVAS"] - self.tentativas_erradas)

    def consumir_passo(self, passo):
        """Marca o passo como usado, zerando os erros. Devolve False se outro pedido já
        usou este passo ou um posterior (o UPDATE condicional resolve a corrida)."""
        usou = (AutenticadorTOTP.objects
                .filter(pk=self.pk)
                .filter(models.Q(ultimo_passo__isnull=True) | models.Q(ultimo_passo__lt=passo))
                .update(ultimo_passo=passo, tentativas_erradas=0, bloqueado_ate=None))
        if usou:
            self.ultimo_passo, self.tentativas_erradas, self.bloqueado_ate = passo, 0, None
        return bool(usou)

    def registrar_erro(self):
        """Conta um código errado. Ao atingir TOTP_MAX_TENTATIVAS, bloqueia o aplicativo por
        TOTP_BLOQUEIO_MIN minutos e zera a contagem. Devolve True quando bloqueou agora."""
        with transaction.atomic():
            atual = AutenticadorTOTP.objects.select_for_update().get(pk=self.pk)
            atual.tentativas_erradas += 1
            bloqueou = atual.tentativas_erradas >= settings.VIGENT["TOTP_MAX_TENTATIVAS"]
            if bloqueou:
                atual.tentativas_erradas = 0
                atual.bloqueado_ate = timezone.now() + timedelta(
                    minutes=settings.VIGENT["TOTP_BLOQUEIO_MIN"])
            atual.save(update_fields=["tentativas_erradas", "bloqueado_ate"])
        self.tentativas_erradas, self.bloqueado_ate = atual.tentativas_erradas, atual.bloqueado_ate
        return bloqueou


class TrocaEmailPendente(models.Model):
    """Troca de e-mail aguardando o código enviado ao endereço novo.

    O usuario.email só muda depois do código válido. Quem confirma é sempre o dono da
    conta: o próprio RH, quando trocou o seu, ou o colaborador, no próximo acesso. A
    pendência vence junto com o código mais recente; antes do primeiro envio ela aguarda.
    """

    usuario = models.OneToOneField(Usuario, on_delete=models.CASCADE, related_name="troca_email")
    novo_email = models.EmailField(max_length=254)
    solicitado_por = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True,
                                       related_name="+")
    solicitado_em = models.DateTimeField(auto_now_add=True)
    codigo = models.ForeignKey(CodigoVerificacao, on_delete=models.SET_NULL, null=True,
                               blank=True, related_name="+")

    class Meta:
        verbose_name = "troca de e-mail pendente"
        verbose_name_plural = "trocas de e-mail pendentes"

    def __str__(self):
        return f"Troca de e-mail pendente de {self.usuario}"

    @property
    def pelo_proprio(self):
        return self.solicitado_por_id == self.usuario_id

    @property
    def codigo_enviado(self):
        return self.codigo_id is not None

    @property
    def expirada(self):
        """O código enviado venceu ou foi bloqueado sem confirmação."""
        return self.codigo is not None and not self.codigo.valido

    @property
    def vence_em(self):
        return self.codigo.data_expiracao if self.codigo is not None else None
