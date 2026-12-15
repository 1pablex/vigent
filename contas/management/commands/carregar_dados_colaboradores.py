"""Popula o banco com dados de demonstração - cenário Nortex Soluções Ltda.

- Só roda com DEBUG=True, como o carregar_dados_demonstracao. Em produção exige pedir
  explicitamente: --permitir-producao.
- Em desenvolvimento as senhas são as fixas da lista, para facilitar os testes manuais.
- Em produção as senhas fixas estão no repositório público, então cada conta recebe uma
  senha aleatória e provisória (troca obrigatória no primeiro acesso, RN-26), mostrada
  uma única vez no terminal de quem rodou o comando.
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from contas.models import Departamento, Usuario
from contas.services import gerar_senha_provisoria


class Command(BaseCommand):
    help = "Cria departamentos e usuários de demonstração."

    def add_arguments(self, parser):
        parser.add_argument("--permitir-producao", action="store_true",
                            help="Roda mesmo com DEBUG=False. As senhas passam a ser "
                                 "aleatórias e provisórias.")

    def handle(self, *args, **options):
        if not settings.DEBUG and not options["permitir_producao"]:
            raise CommandError("Seed de colaboradores bloqueada: só roda com DEBUG=True, "
                               "porque as senhas fixas estão no repositório. Para rodar "
                               "em produção, use --permitir-producao.")
        senha_fixa = settings.DEBUG

        departamentos = ["Vendas", "Operações", "Sala Limpa", "Recursos Humanos"]
        deps = {}
        for nome in departamentos:
            dep, criado = Departamento.objects.get_or_create(nome=nome)
            deps[nome] = dep
            if criado:
                self.stdout.write(f"Departamento criado: {nome}")

        # (matrícula fictícia, email, nome, cargo, departamento, grupo, senha, senha_provisoria)
        usuarios = [
            ("NTX-0001", "ricardo.lima@nortex.com.br", "Ricardo Lima", "Coordenador de RH",
             "Recursos Humanos", Usuario.Grupo.RH, "123456", False),
            ("NTX-0002", "fernanda.lima@nortex.com.br", "Fernanda Lima", "Analista de Vendas",
             "Vendas", Usuario.Grupo.COLABORADOR, "123456", False),
            ("NTX-0003", "bruno.tavares@nortex.com.br", "Bruno Tavares", "Técnico de Sala Limpa",
             "Sala Limpa", Usuario.Grupo.COLABORADOR, "Nortex@2026", True),
        ]

        for matricula, email, nome, cargo, dep_nome, grupo, senha, provisoria in usuarios:
            if Usuario.objects.filter(email=email).exists() or Usuario.objects.filter(
                    matricula=matricula).exists():
                self.stdout.write(f"Já existe, pulando: {email}")
                continue
            if not senha_fixa:
                senha, provisoria = gerar_senha_provisoria(), True
            usuario = Usuario.objects.create_user(
                matricula=matricula, email=email, nome=nome, password=senha, cargo=cargo,
                departamento=deps[dep_nome], grupo=grupo,
                senha_provisoria=provisoria,
                senha_provisoria_gerada_em=timezone.now() if provisoria else None,
            )
            self.stdout.write(self.style.SUCCESS(
                f"Criado: {usuario.matricula} - {nome} ({email})"))
            if not senha_fixa:
                self.stdout.write(f"  senha provisória: {senha}")

        self.stdout.write(self.style.SUCCESS("Concluído."))
