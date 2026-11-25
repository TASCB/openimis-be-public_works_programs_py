"""Sectors (the list subprojects are captured under) in the Public Works menu, after the wage and working-day
settings."""
import copy
import json
from django.db import migrations

MENU_ID = 'PublicWorksMainMenu'
ENTRY = {'id': 'publicWorksPrograms.sectors', 'name': 'Sectors', 'position': 9}


def forwards(config):
    result = copy.deepcopy(config)
    for menu in result.get('menus') or []:
        if menu.get('id') == MENU_ID and not any(entry.get('id') == ENTRY['id'] for entry in menu.get('submenus', [])):
            menu.setdefault('submenus', []).append(dict(ENTRY))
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
    dependencies = [('public_works_programs', '0014_pwp_sectors')]
    operations = [migrations.RunPython(apply(forwards), apply(backwards))]
