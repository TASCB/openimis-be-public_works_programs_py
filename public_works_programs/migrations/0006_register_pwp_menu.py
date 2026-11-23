"""Register PWP in installations that use an explicit frontend menu allowlist."""
import copy
import json
from django.db import migrations

MENU_ID = 'PublicWorksMainMenu'
LEGACY_MENU_ID = 'PwpMainMenu'
LEGACY_ENTRIES = {'pwp.register_household', 'pwp.registed_households'}
ENTRIES = ['publicWorksPrograms.workspace', 'publicWorksPrograms.settings']


def register_pwp_menu(config):
    result = copy.deepcopy(config)
    menus = result.get('menus')
    # With no explicit allowlist, normal frontend contributions already render.
    if not menus:
        return result
    matching = [menu for menu in menus if menu.get('id') in (MENU_ID, LEGACY_MENU_ID)]
    if matching:
        target = next((menu for menu in matching if menu.get('id') == MENU_ID), matching[0])
        target['id'] = MENU_ID
        submenus = []
        seen = set()
        for menu in matching:
            for entry in menu.get('submenus', []):
                if entry.get('id') not in LEGACY_ENTRIES and entry.get('id') not in seen:
                    submenus.append(entry)
                    seen.add(entry.get('id'))
        menus[:] = [menu for menu in menus if menu not in matching or menu is target]
    else:
        target = {'id': MENU_ID, 'name': 'Public works', 'icon': 'Build',
                  'position': max((menu.get('position', 0) for menu in menus), default=0) + 1}
        menus.append(target)
        submenus, seen = [], set()
    for entry in ENTRIES:
        if entry not in seen:
            submenus.append({'id': entry, 'position': max((item.get('position', 0) for item in submenus), default=0) + 1})
            seen.add(entry)
    target['submenus'] = submenus
    return result


def configure_menu(apps, schema_editor):
    Configuration = apps.get_model('core', 'ModuleConfiguration')
    for record in Configuration.objects.using(schema_editor.connection.alias).filter(module='fe-core', layer='fe'):
        original = json.loads(record.config)
        updated = register_pwp_menu(original)
        if updated != original:
            Configuration.objects.using(schema_editor.connection.alias).filter(pk=record.pk).update(config=json.dumps(updated))


class Migration(migrations.Migration):
    dependencies = [('public_works_programs', '0005_pwp_settings_right')]
    operations = [migrations.RunPython(configure_menu, migrations.RunPython.noop)]
