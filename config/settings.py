import os
from pathlib import Path

import dotenv

dotenv.load_dotenv()

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent


# Quick-start development settings - unsuitable for production
# See https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = os.getenv('SECRET_KEY')
BREVO_API_KEY = os.getenv('BREVO_API_KEY')

# Chaves Fernet que cifram o segredo do aplicativo autenticador (TOTP), separadas por
# vírgula; a primeira cifra e todas decifram (troca de chave sem perder ninguém). Não
# derivam da SECRET_KEY: trocá-la num incidente não pode invalidar o TOTP de todos.
# Vazia = ativação do aplicativo indisponível; o login segue com o código por e-mail.
TOTP_CHAVES = [c.strip() for c in os.getenv("TOTP_CHAVES", "").split(",") if c.strip()]

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = os.getenv("DEBUG", "False").strip().lower() in ("1", "true", "yes")

ALLOWED_HOSTS = [h.strip() for h in os.getenv("ALLOWED_HOSTS", "").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = [o.strip() for o in os.getenv("CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()]

# O Render informa o domínio público do serviço; ele passa a valer sozinho.
RENDER_EXTERNAL_HOSTNAME = os.getenv("RENDER_EXTERNAL_HOSTNAME")
if RENDER_EXTERNAL_HOSTNAME:
    ALLOWED_HOSTS.append(RENDER_EXTERNAL_HOSTNAME)
    CSRF_TRUSTED_ORIGINS.append(f"https://{RENDER_EXTERNAL_HOSTNAME}")

# Endereço público usado nos links dos e-mails: sempre o endereço oficial de produção, mesmo
# quando o e-mail sai de outro ambiente. SITE_URL permite trocar (ex.: domínio próprio).
SITE_URL = os.getenv("SITE_URL", "https://vigent.onrender.com")

# Monitor externo das rotinas diárias (Healthchecks.io, ver core/monitor.py). Secreto:
# fica só no painel do Render. Vazio = nenhum aviso é enviado.
MONITOR_ROTINAS_URL = os.getenv("MONITOR_ROTINAS_URL", "")

# Produção atrás do HTTPS da hospedagem (RNF-03). Fica numa variável própria, e não no
# DEBUG, porque o Django roda os testes com DEBUG=False e eles não usam HTTPS.
HTTPS = os.getenv("HTTPS", "False").strip().lower() in ("1", "true", "yes")
if HTTPS:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    # HSTS: o navegador passa a recusar HTTP para o Vigent por 1 ano, inclusive nos
    # subdomínios. O preload só tem efeito com domínio próprio (a lista dos navegadores
    # não aceita subdomínios de onrender.com), mas o cabeçalho já sai pronto para isso.
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True


# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'contas',
    'treinamentos',
    'auditoria',
    'avaliacoes',
    'core',
    'certificacao',
    'rest_framework',
    'drf_spectacular',
    'drf_spectacular_sidecar',   # arquivos do Swagger servidos pelo Vigent, sem CDN (CSP)
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'core.middleware.CabecalhosSegurancaMiddleware',   # CSP e Permissions-Policy em toda resposta
    'whitenoise.middleware.WhiteNoiseMiddleware',   # serve o CSS/JS em produção
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    # Toda tela exige login por padrão; as de entrada são liberadas com @login_not_required.
    'django.contrib.auth.middleware.LoginRequiredMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'contas.middleware.SessaoUnicaMiddleware',
    'contas.middleware.SenhaProvisoriaMiddleware',
    'contas.middleware.TermoAceiteMiddleware',
]

# RNF-12 - sessão expira ao fechar o navegador e após 30 min sem uso. Cada acesso renova
# o prazo, então quem está fazendo o curso não cai no meio da aula.
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_AGE = 30 * 60
SESSION_SAVE_EVERY_REQUEST = True

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / "templates"],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'


# Database
# https://docs.djangoproject.com/en/5.2/ref/settings/#databases

DATABASE_URL = os.environ.get("DATABASE_URL", "")
if DATABASE_URL:
    from urllib.parse import parse_qs, unquote, urlparse

    u = urlparse(DATABASE_URL)
    # Parâmetros da URL viram opções da conexão (ex.: ?sslmode=require no Supabase).
    opcoes_banco = {chave: valores[-1] for chave, valores in parse_qs(u.query).items()}
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": u.path.lstrip("/"),
            "USER": unquote(u.username or ""),
            "PASSWORD": unquote(u.password or ""),
            "HOST": u.hostname or "",
            "PORT": str(u.port or ""),
            "CONN_MAX_AGE": 600,
            "CONN_HEALTH_CHECKS": True,
            "OPTIONS": opcoes_banco,
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }


# Password validation
# https://docs.djangoproject.com/en/5.2/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
    "django.contrib.auth.hashers.ScryptPasswordHasher",
]


# Internationalization
# https://docs.djangoproject.com/en/5.2/topics/i18n/

LANGUAGE_CODE = 'pt-br'

TIME_ZONE = 'America/Sao_Paulo'

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/5.2/howto/static-files/

STATIC_URL = 'static/'
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"   # destino do collectstatic, servido pelo WhiteNoise

# Default primary key field type
# https://docs.djangoproject.com/en/5.2/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

AUTH_USER_MODEL = "contas.Usuario"
AUTHENTICATION_BACKENDS = ["contas.backends.EmailBackend"]

LOGIN_URL = "contas:login"
LOGIN_REDIRECT_URL = "core:inicio"
LOGOUT_REDIRECT_URL = "contas:login"

VIGENT = {
    "MAX_TENTATIVAS_LOGIN": 5,
    "SENHA_MINIMA": 8,   # RN-28 - tamanho mínimo da senha definida pelo colaborador
    "JANELA_BLOQUEIO_LOGIN_MIN": 15,
    "VALIDADE_CODIGO_2FA_MIN": 5,
    "MAX_TENTATIVAS_CODIGO": 5,
    "INTERVALO_REENVIO_CODIGO_MIN": 5,   # tempo mínimo entre dois códigos de 2FA
    # Código enviado ao endereço novo na troca de e-mail: a pessoa precisa abrir outra caixa
    # de entrada, então vale mais que o do login. A troca pendente vence junto com ele.
    "VALIDADE_CODIGO_TROCA_EMAIL_MIN": 15,
    # Teto de códigos por usuário (2FA e redefinição), para proteger a cota do Brevo.
    "MAX_CODIGOS_POR_HORA": 5,
    "MAX_CODIGOS_POR_DIA": 10,
    # Senha provisória (RN-26): validade, teto de reenvios pedidos pelo próprio colaborador
    # e por quanto tempo vale a marca na sessão que libera a tela de reenvio.
    "VALIDADE_SENHA_PROVISORIA_HORAS": 24,
    "MAX_REENVIOS_SENHA_PROVISORIA_DIA": 3,
    "VALIDADE_MARCA_REENVIO_MIN": 10,
    # Matrícula original informada pelo RH (até 20 caracteres, o tamanho do campo). Ela
    # forma o pseudônimo colab<matrícula> e o e-mail do desligamento: só letras
    # maiúsculas, números e hífen.
    "MATRICULA_FORMATO": r"^[A-Z0-9-]{1,20}$",
    # 2FA por aplicativo autenticador (TOTP, códigos de 6 dígitos a cada 30 s): janelas
    # aceitas antes e depois da atual (relógio do celular adiantado ou atrasado), erros
    # seguidos até bloquear o aplicativo, duração do bloqueio e validade do QR Code gerado
    # na ativação enquanto o usuário não confirma.
    "TOTP_JANELAS_TOLERANCIA": 1,
    "TOTP_MAX_TENTATIVAS": 5,
    "TOTP_BLOQUEIO_MIN": 15,
    "TOTP_VALIDADE_ATIVACAO_MIN": 10,
    # Rate limit das rotas críticas (contas/limites.py), uma camada além da trava de força
    # bruta: requisições aceitas por IP e por identificador (e-mail ou usuário) na janela.
    "LIMITES_REQUISICAO": {
        "login": {"por_ip": 30, "por_identificador": 10, "janela_min": 10},
        "verificar_codigo": {"por_ip": 30, "por_identificador": 15, "janela_min": 10},
        "esqueci_senha": {"por_ip": 20, "por_identificador": 10, "janela_min": 15},
        "redefinir_senha": {"por_ip": 20, "por_identificador": 10, "janela_min": 15},
        "reenviar_senha_provisoria": {"por_ip": 10, "por_identificador": 5, "janela_min": 15},
        "totp_ativar": {"por_ip": 20, "por_identificador": 10, "janela_min": 15},
        "totp_desativar": {"por_ip": 20, "por_identificador": 10, "janela_min": 15},
        "confirmar_email": {"por_ip": 20, "por_identificador": 10, "janela_min": 15},
        # "Ver completo" da auditoria e da lista de colaboradores e exportação dos dados
        # do titular (LGPD)
        "revelar_auditoria": {"por_ip": 60, "por_identificador": 30, "janela_min": 10},
        "revelar_colaborador": {"por_ip": 60, "por_identificador": 30, "janela_min": 10},
        "exportar_dados": {"por_ip": 10, "por_identificador": 5, "janela_min": 60},
        # imagens dos cursos (GET): folgado porque a lista carrega várias capas de uma vez
        # e o navegador guarda cada imagem por 1 hora
        "midia": {"por_ip": 600, "por_identificador": 300, "janela_min": 10},
    },
    "META_CONFORMIDADE": 90,   # RN-38 - meta interna do índice de conformidade (%)
    # RN-13, RN-39, RF-13 - a partir de quantos dias para o vencimento o certificado fica
    # "VENCENDO", tamanho das faixas do dashboard e primeiro marco do aviso por e-mail.
    "DIAS_ALERTA_VENCIMENTO": 30,
    # Rotina diária sem execução bem-sucedida há mais que isso: alerta no painel do RH.
    # 24 h do ciclo + 2 h de folga para atrasos do agendador.
    "HORAS_ALERTA_ROTINAS": 26,
    # Quantos proxies confiáveis ficam na frente da aplicação (ex.: 1 atrás do proxy da
    # hospedagem). Com 0, o X-Forwarded-For é ignorado e vale o IP da conexão.
    "PROXIES_CONFIAVEIS": int(os.getenv("PROXIES_CONFIAVEIS", "0")),
}

EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = "smtp-relay.brevo.com"
EMAIL_PORT = 587
EMAIL_USE_TLS = True
EMAIL_HOST_USER = os.environ.get("BREVO_SMTP_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("BREVO_SMTP_PASSWORD", "")
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "")

MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

# Imagens dos cursos: no Cloudinary quando CLOUDINARY_URL existir (produção), porque o disco
# do Render é apagado a cada nova publicação; senão, na pasta media/ (desenvolvimento e testes).
# Nos dois casos o arquivo não é servido direto: só pelas rotas autenticadas dos treinamentos.
# No Cloudinary o tipo de entrega é "authenticated" (privado), ver treinamentos/armazenamento.py.
STORAGES = {
    "default": {
        "BACKEND": ("treinamentos.armazenamento.MidiaPrivadaCloudinary" if os.getenv("CLOUDINARY_URL")
                    else "django.core.files.storage.FileSystemStorage"),
    },
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

# Cache compartilhado no próprio banco (tabela criada por "manage.py createcachetable"):
# os 2 workers do Gunicorn enxergam os mesmos contadores do rate limit e do throttle da
# API, e eles não zeram a cada reinício. Sem infraestrutura nova.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "vigent_cache",
    },
}

# API REST (Django REST Framework) - só endpoints de dados em JSON, em /api/v1/.
# As telas continuam renderizadas pelo Django (arquitetura híbrida, ver README).
REST_FRAMEWORK = {
    # Mesma sessão do login com 2FA: a API não abre uma segunda porta de autenticação.
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    # Padrão seguro: todo endpoint exige RH, salvo declaração explícita em contrário.
    "DEFAULT_PERMISSION_CLASSES": ["core.api.permissions.SomenteRH"],
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
        *(["rest_framework.renderers.BrowsableAPIRenderer"] if DEBUG else []),
    ],
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.UserRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {"user": "120/min"},
    # 429 (e os demais erros) no formato padronizado do Vigent
    "EXCEPTION_HANDLER": "core.api.excecoes.tratar_excecao",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Vigent - API de indicadores",
    "DESCRIPTION": "Indicadores de conformidade e qualidade percebida consumidos pelo "
                   "dashboard do RH. Autenticação pela sessão do login (com 2FA).",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "SERVE_PERMISSIONS": ["core.api.permissions.SomenteRH"],
    # Swagger com arquivos locais (pacote sidecar) em vez do CDN, compatível com a CSP
    "SWAGGER_UI_DIST": "SIDECAR",
    "SWAGGER_UI_FAVICON_HREF": "SIDECAR",
    "REDOC_DIST": "SIDECAR",
}
