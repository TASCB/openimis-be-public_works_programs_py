
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import uuid


def existing_batches(apps, schema_editor):
    """Payrolls generated before the PAA reviews existed were sent straight to acceptance."""
    apps.get_model("public_works_programs", "PwpPayrollBatch").objects.update(status="ACCEPTANCE")


def seed_flows(apps, schema_editor):
    from public_works_programs.approvals import seed_flows as seed
    seed(apps, schema_editor)


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('location', '0019_alter_location_code'),
        ('payroll', '0022_alter_csvreconciliationupload_user_created_and_more'),
        ('public_works_programs', '0032_subproject_role_rights'),
    ]

    operations = [
        migrations.AddField(
            model_name='pwppayrollbatch',
            name='status',
            field=models.CharField(default='PAA_REVIEW', max_length=20),
        ),
        migrations.CreateModel(
            name='PwpPayrollReview',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('status', models.CharField(default='IN_REVIEW', max_length=24)),
                ('approval_request', models.UUIDField(blank=True, null=True)),
                ('payees', models.PositiveIntegerField(default=0)),
                ('amount', models.DecimalField(decimal_places=2, default=0, max_digits=18)),
                ('batch', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='reviews', to='public_works_programs.pwppayrollbatch')),
                ('created_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('paa', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='location.location')),
            ],
        ),
        migrations.CreateModel(
            name='PwpPaymentReceipt',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('number', models.CharField(max_length=32, unique=True)),
                ('method', models.CharField(default='ELECTRONIC', max_length=12)),
                ('payee', models.CharField(max_length=255)),
                ('payee_type', models.CharField(max_length=16)),
                ('amount', models.DecimalField(decimal_places=2, max_digits=18)),
                ('paid_at', models.DateTimeField()),
                ('reference', models.CharField(blank=True, default='', max_length=100)),
                ('account', models.CharField(blank=True, default='', max_length=64)),
                ('channel', models.CharField(blank=True, default='', max_length=100)),
                ('paylist_item', models.UUIDField(blank=True, null=True)),
                ('details', models.JSONField(blank=True, default=dict)),
                ('batch', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='receipts', to='public_works_programs.pwppayrollbatch')),
                ('benefit', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='pwp_receipt', to='payroll.benefitconsumption')),
                ('created_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('paa', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='location.location')),
            ],
            options={
                'abstract': False,
            },
        ),
        migrations.CreateModel(
            name='PwpEpaymentList',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('status', models.CharField(default='IN_REVIEW', max_length=24)),
                ('approval_request', models.UUIDField(blank=True, null=True)),
                ('lines', models.JSONField(blank=True, default=list)),
                ('with_account', models.PositiveIntegerField(default=0)),
                ('with_account_amount', models.DecimalField(decimal_places=2, default=0, max_digits=18)),
                ('without_account', models.PositiveIntegerField(default=0)),
                ('without_account_amount', models.DecimalField(decimal_places=2, default=0, max_digits=18)),
                ('batch', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='epayment_lists', to='public_works_programs.pwppayrollbatch')),
                ('created_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('paa', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to='location.location')),
            ],
        ),
        migrations.AddConstraint(
            model_name='pwppayrollreview',
            constraint=models.UniqueConstraint(fields=('batch', 'paa'), name='pwp_one_payroll_review_per_paa'),
        ),
        migrations.AddConstraint(
            model_name='pwpepaymentlist',
            constraint=models.UniqueConstraint(fields=('batch', 'paa'), name='pwp_one_epayment_list_per_paa'),
        ),
        migrations.RunPython(existing_batches, migrations.RunPython.noop),
        migrations.RunPython(seed_flows, migrations.RunPython.noop),
    ]
