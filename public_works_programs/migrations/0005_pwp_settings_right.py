from django.db import migrations
from core.utils import insert_role_right_for_system, remove_role_right_for_system


def add_right(apps, schema_editor):
    insert_role_right_for_system(64, 215013, apps)


def remove_right(apps, schema_editor):
    remove_role_right_for_system(64, 215013, apps)


class Migration(migrations.Migration):
    dependencies = [('public_works_programs', '0004_decouple_work_settings')]
    operations = [migrations.RunPython(add_right, remove_right)]
