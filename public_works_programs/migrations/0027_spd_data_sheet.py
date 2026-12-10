"""Extra data (`json_ext`) on subprojects, sectors and sector changes: a subproject's data sheet (SPDS) financial
year, sections and supporting documents, and a sector's asset list. Existing subprojects take the financial year their
start date falls in."""
from django.db import migrations, models


def financial_year_of(day):
    first = day.year if day.month >= 7 else day.year - 1
    return f"{first}/{(first + 1) % 100:02d}"


def backfill(apps, schema_editor):
    PwpSpd = apps.get_model("public_works_programs", "PwpSpd")
    for spd in PwpSpd.objects.only("pk", "start_date"):
        PwpSpd.objects.filter(pk=spd.pk).update(json_ext={"financial_year": financial_year_of(spd.start_date)})


class Migration(migrations.Migration):
    dependencies = [("public_works_programs", "0026_lsps_reports_menu_items")]

    operations = [
        migrations.AddField(model_name="pwpspd", name="json_ext", field=models.JSONField(blank=True, default=dict)),
        migrations.AddField(model_name="pwpsector", name="json_ext", field=models.JSONField(blank=True, default=dict)),
        migrations.AddField(model_name="pwpsectorchange", name="json_ext",
                            field=models.JSONField(blank=True, default=dict)),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
