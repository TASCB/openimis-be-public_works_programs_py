"""Drop "Create Project" and "Record Attendance" from the Public Works menu: projects are created from the project
list's + button and attendance from the attendance list's + button."""
import copy
import json
from django.db import migrations

MENU_ID = 'PublicWorksMainMenu'
REMOVED = {
    'publicWorksPrograms.createProject': 2,
    'publicWorksPrograms.recordAttendance': 9,
}


def remove_entries(config):
    result = copy.deepcopy(config)
    for menu in result.get('menus') or []:
        if menu.get('id') == MENU_ID:
            menu['submenus'] = [entry for entry in menu.get('submenus', []) if entry.get('id') not in REMOVED]
    return result


def restore_entries(config):
    result = copy.deepcopy(config)
    for menu in result.get('menus') or []:
        if menu.get('id') == MENU_ID:
            present = {entry.get('id') for entry in menu.get('submenus', [])}
            for entry_id, position in REMOVED.items():
                if entry_id not in present:
                    menu.setdefault('submenus', []).append({'id': entry_id, 'position': position})
    return result


def change_menus(change):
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
    dependencies = [('public_works_programs', '0010_programme_operating_locations')]
    operations = [migrations.RunPython(change_menus(remove_entries), change_menus(restore_entries))]
