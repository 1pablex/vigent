"""RN-26 - quem já está com senha provisória começa a contar o prazo a partir desta
migração, para não bloquear quem acabou de receber a senha."""
from django.db import migrations
from django.utils import timezone


def preencher(apps, schema_editor):
    Usuario = apps.get_model("contas", "Usuario")
    Usuario.objects.filter(senha_provisoria=True, senha_provisoria_gerada_em__isnull=True).update(
        senha_provisoria_gerada_em=timezone.now())


class Migration(migrations.Migration):

    dependencies = [
        ("contas", "0008_usuario_senha_provisoria_gerada_em"),
    ]

    operations = [
        migrations.RunPython(preencher, migrations.RunPython.noop),
    ]
