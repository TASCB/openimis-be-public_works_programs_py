from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("public_works_programs", "0006_register_pwp_menu"),
    ]

    operations = [
        migrations.AlterField(
            model_name="pwpprogramme",
            name="location",
            field=models.ForeignKey(null=True, on_delete=models.PROTECT, to="location.location"),
        ),
        migrations.AlterField(
            model_name="pwpprogramme",
            name="pmt_cutoff",
            field=models.DecimalField(decimal_places=4, max_digits=8, null=True),
        ),
        migrations.AddField(
            model_name="pwpprogramme",
            name="registration_districts",
            field=models.ManyToManyField(blank=True, related_name="+", to="location.location"),
        ),
    ]
