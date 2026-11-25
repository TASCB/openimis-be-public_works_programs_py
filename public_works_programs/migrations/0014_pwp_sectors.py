"""Sectors become a list kept by PWP settings administrators instead of free text on each subproject.

Every sector text already used by a subproject becomes a sector of that name, and the subproject points to it; the
reverse writes the names back as text.
"""
import re

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
import uuid


def _code(name, taken):
    base = (re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_") or "SECTOR")[:28]
    code, suffix = base, 1
    while code in taken:
        suffix += 1
        code = f"{base}_{suffix}"
    taken.add(code)
    return code


def texts_to_sectors(apps, schema_editor):
    Spd = apps.get_model("public_works_programs", "PwpSpd")
    Sector = apps.get_model("public_works_programs", "PwpSector")
    db = schema_editor.connection.alias
    by_name, taken = {}, set(Sector.objects.using(db).values_list("code", flat=True))
    for spd in Spd.objects.using(db).order_by("created_at"):
        name = (spd.sector or "").strip()[:100] or "Unspecified"
        key = name.lower()
        if key not in by_name:
            by_name[key] = Sector.objects.using(db).filter(name__iexact=name).first() or Sector.objects.using(db).create(
                code=_code(name, taken), name=name, created_by_id=spd.created_by_id)
        Spd.objects.using(db).filter(pk=spd.pk).update(sector_ref=by_name[key])


def sectors_to_texts(apps, schema_editor):
    Spd = apps.get_model("public_works_programs", "PwpSpd")
    db = schema_editor.connection.alias
    for spd in Spd.objects.using(db).select_related("sector_ref"):
        Spd.objects.using(db).filter(pk=spd.pk).update(sector=spd.sector_ref.name if spd.sector_ref_id else "")


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("public_works_programs", "0013_subprojects_menu_flow"),
    ]

    operations = [
        migrations.CreateModel(
            name="PwpSector",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("code", models.CharField(max_length=32, unique=True)),
                ("name", models.CharField(max_length=100, unique=True)),
                ("description", models.TextField(blank=True)),
                ("is_active", models.BooleanField(default=True)),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                                 to=settings.AUTH_USER_MODEL)),
            ],
            options={"abstract": False},
        ),
        migrations.AddField(
            model_name="pwpspd", name="sector_ref",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                    to="public_works_programs.pwpsector"),
        ),
        migrations.AlterField(model_name="pwpspd", name="sector", field=models.CharField(max_length=100, blank=True)),
        migrations.RunPython(texts_to_sectors, sectors_to_texts),
        migrations.RemoveField(model_name="pwpspd", name="sector"),
        migrations.RenameField(model_name="pwpspd", old_name="sector_ref", new_name="sector"),
        migrations.AlterField(
            model_name="pwpspd", name="sector",
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="spds",
                                    to="public_works_programs.pwpsector"),
        ),
    ]
