"""Attendance & payroll in the Public Works menu again, now the list of muster rolls (each opens its own page),
after Subprojects."""
import copy
import json
from django.db import migrations

MENU_ID = 'PublicWorksMainMenu'
ENTRY = {'id': 'publicWorksPrograms.musterRolls', 'name': 'Attendance & payroll', 'position': 2}


def forwards(config):
    result = copy.deepcopy(config)
    for menu in result.get('menus') or []:
        if menu.get('id') == MENU_ID and not any(entry.get('id') == ENTRY['id'] for entry in menu.get('submenus', [])):
            menu['submenus'] = sorted(menu.get('submenus', []) + [dict(ENTRY)], key=lambda entry: entry.get('position') or 0)
    return result


def backwards(config):
    result = copy.deepcopy(config)
    for menu in result.get('menus') or []:
        if menu.get('id') == MENU_ID:
            menu['submenus'] = [entry for entry in menu.get('submenus', []) if entry.get('id') != ENTRY['id']]
    return result


def apply(change):
    def run(apps, schema_editor):
        Configuration = apps.get_model('core', 'ModuleConfiguration')
        for record in Configuration.objects.using(schema_editor.connection.alias).filter(module='fe-core', layer='fe'):
            original = json.loads(record.config)
            updated = change(original)
            if updated != original:
                Configuration.objects.using(schema_editor.connection.alias).filter(pk=record.pk).update(
                    config=json.dumps(updated))
    return run


class Migration(migrations.Migration):
    dependencies = [('public_works_programs', '0017_muster_days')]
    operations = [migrations.RunPython(apply(forwards), apply(backwards))]
