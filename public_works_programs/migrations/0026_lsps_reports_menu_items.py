"""Local service providers and Reports in the Public Works menu (CS-PW SRS FR 3.1.9, RPT-01 to RPT-11), after
Attendance & payroll."""
import copy
import json
from django.db import migrations

MENU_ID = 'PublicWorksMainMenu'
ENTRIES = [
    {'id': 'publicWorksPrograms.lsps', 'name': 'Local service providers', 'position': 3.5},
    {'id': 'publicWorksPrograms.reports', 'name': 'Reports', 'position': 3.75},
]
IDS = {entry['id'] for entry in ENTRIES}


def forwards(config):
    result = copy.deepcopy(config)
    for menu in result.get('menus') or []:
        if menu.get('id') == MENU_ID:
            present = {entry.get('id') for entry in menu.get('submenus', [])}
            added = [dict(entry) for entry in ENTRIES if entry['id'] not in present]
            menu['submenus'] = sorted(menu.get('submenus', []) + added, key=lambda entry: entry.get('position') or 0)
    return result


def backwards(config):
    result = copy.deepcopy(config)
    for menu in result.get('menus') or []:
        if menu.get('id') == MENU_ID:
            menu['submenus'] = [entry for entry in menu.get('submenus', []) if entry.get('id') not in IDS]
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
    dependencies = [('public_works_programs', '0025_progress_completion')]
    operations = [migrations.RunPython(apply(forwards), apply(backwards))]
