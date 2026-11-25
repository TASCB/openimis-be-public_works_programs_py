"""The Public Works menu in the order of the work, opening on the hub: Hub, Subprojects, Attendance & payroll,
Wage & working days, Sectors, Programme locations. Programs (the benefit plan list) leaves it; it stays in the
Programs menu. The reverse puts back the previous entries and positions."""
import copy
import json
from django.db import migrations

MENU_ID = 'PublicWorksMainMenu'
ORDER = [
    {'id': 'publicWorksPrograms.hub', 'name': 'Hub', 'position': 1},
    {'id': 'publicWorksPrograms.subprojects', 'name': 'Subprojects', 'position': 2},
    {'id': 'publicWorksPrograms.musterRolls', 'name': 'Attendance & payroll', 'position': 3},
    {'id': 'publicWorksPrograms.settings', 'name': 'Wage & working days', 'position': 4},
    {'id': 'publicWorksPrograms.sectors', 'name': 'Sectors', 'position': 5},
    {'id': 'publicWorksPrograms.programmeLocations', 'name': 'Programme locations', 'position': 6},
]
PREVIOUS = [
    {'id': 'socialProtection.benefitPlans', 'name': 'Programs', 'position': 0.5},
    {'id': 'publicWorksPrograms.programmeLocations', 'name': 'Programme locations', 'position': 0.75},
    {'id': 'publicWorksPrograms.subprojects', 'name': 'Subprojects', 'position': 1},
    {'id': 'publicWorksPrograms.musterRolls', 'name': 'Attendance & payroll', 'position': 2},
    {'id': 'publicWorksPrograms.settings', 'position': 8},
    {'id': 'publicWorksPrograms.sectors', 'name': 'Sectors', 'position': 9},
]


def set_menu(entries):
    def change(config):
        result = copy.deepcopy(config)
        for menu in result.get('menus') or []:
            if menu.get('id') == MENU_ID:
                menu['submenus'] = [dict(entry) for entry in entries]
        return result
    return change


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
    dependencies = [('public_works_programs', '0018_muster_rolls_menu_item')]
    operations = [migrations.RunPython(apply(set_menu(ORDER)), apply(set_menu(PREVIOUS)))]
