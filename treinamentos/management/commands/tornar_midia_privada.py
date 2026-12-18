"""Migração manual das imagens antigas dos cursos para o tipo de entrega privado.

Imagens enviadas antes da Fase 9 estão no Cloudinary como "upload" (públicas): quem tiver a
URL abre o arquivo. Este comando troca o tipo de cada imagem usada por um curso ou slide para
"authenticated", que só abre com URL assinada pelo servidor.

Nunca roda sozinho (não está nas rotinas). Sem --confirmar só lista o que faria:

    python manage.py tornar_midia_privada              # simulação
    python manage.py tornar_midia_privada --confirmar  # migra de verdade
"""
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError

from auditoria.models import LogSistema
from auditoria.services import registrar
from treinamentos.models import Curso, SlideAula


def imagens_em_uso():
    """Nomes de arquivo das capas e das imagens de slide cadastradas, sem repetição."""
    nomes = set(Curso.objects.exclude(imagem_capa="").exclude(imagem_capa__isnull=True)
                .values_list("imagem_capa", flat=True))
    nomes |= set(SlideAula.objects.exclude(imagem="").exclude(imagem__isnull=True)
                 .values_list("imagem", flat=True))
    return sorted(nomes)


class Command(BaseCommand):
    help = "Torna privadas no Cloudinary as imagens antigas dos cursos (só com --confirmar)."

    def add_arguments(self, parser):
        parser.add_argument("--confirmar", action="store_true",
                            help="Executa a migração. Sem ele, só mostra o que seria feito.")

    def handle(self, *args, confirmar=False, **options):
        if not hasattr(default_storage, "tornar_privado"):
            raise CommandError("As imagens não estão no Cloudinary (CLOUDINARY_URL vazio): "
                               "a mídia local já é servida só pelas rotas do Vigent.")

        nomes = imagens_em_uso()
        if not confirmar:
            for nome in nomes:
                self.stdout.write(f"  {nome}")
            self.stdout.write(self.style.WARNING(
                f"Simulação: {len(nomes)} imagem(ns) seriam tornadas privadas. "
                "Rode de novo com --confirmar para executar."))
            return

        contagem = {"migrado": 0, "ja_privado": 0, "nao_encontrado": 0}
        for nome in nomes:
            resultado = default_storage.tornar_privado(nome)
            contagem[resultado] += 1
            if resultado == "nao_encontrado":
                self.stdout.write(self.style.WARNING(f"  não encontrada no Cloudinary: {nome}"))

        resumo = (f"{contagem['migrado']} imagem(ns) tornadas privadas, "
                  f"{contagem['ja_privado']} já eram privadas, "
                  f"{contagem['nao_encontrado']} não encontradas")
        nivel = LogSistema.Nivel.WARN if contagem["nao_encontrado"] else LogSistema.Nivel.INFO
        registrar(nivel, "Imagens dos cursos tornadas privadas", resumo)
        self.stdout.write(self.style.SUCCESS(resumo + "."))
