from django.db import migrations
from core.utils import insert_role_right_for_system, remove_role_right_for_system

RIGHTS = [215001, 215002, 215003, 215004, 215005, 215006, 215010, 215011, 215012]


def add_rights(apps, schema_editor):
    for right in RIGHTS:
        insert_role_right_for_system(64, right, apps)


def remove_rights(apps, schema_editor):
    for right in RIGHTS:
        remove_role_right_for_system(64, right, apps)


class Migration(migrations.Migration):
    dependencies = [("public_works_programs", "0002_pwpprogramme_pwpworkflowevent_pwpspd_pwpmuster_and_more")]
    # Existing attendance rights may have been granted before this migration;
    # leave those grants intact on rollback.
    operations = [migrations.RunPython(add_rights, migrations.RunPython.noop)]
