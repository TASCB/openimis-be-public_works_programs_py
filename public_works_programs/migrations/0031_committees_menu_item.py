"""Committees (CMC) in the Public Works menu (SRS FR 3.1.5), before Local service providers."""
import copy
import json
from django.db import migrations

MENU_ID = 'PublicWorksMainMenu'
ENTRY = {'id': 'publicWorksPrograms.committees', 'name': 'Committees (CMC)', 'position': 3.4}


def forwards(config):
    result = copy.deepcopy(config)
    for menu in result.get('menus') or []:
        if menu.get('id') == MENU_ID and ENTRY['id'] not in {entry.get('id') for entry in menu.get('submenus', [])}:
            menu['submenus'] = sorted(menu.get('submenus', []) + [dict(ENTRY)],
                                      key=lambda entry: entry.get('position') or 0)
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
    dependencies = [('public_works_programs', '0030_household_targeting')]
    operations = [migrations.RunPython(apply(forwards), apply(backwards))]
