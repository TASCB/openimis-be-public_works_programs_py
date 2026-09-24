from core.models import User
from core.test_helpers import create_test_interactive_user
from social_protection.models import Beneficiary, BeneficiaryStatus, ProjectStatus
from social_protection.tests.test_helpers import create_individual, create_project, find_or_create_benefit_plan


def get_admin_user():
    user = User.objects.filter(username='admin', i_user__isnull=False).first()
    return user or create_test_interactive_user(username='admin')


def create_in_progress_project(username, name="PWP Road Rehabilitation"):
    benefit_plan = find_or_create_benefit_plan({"name": "PWPTESTPLAN"}, username)
    project = create_project(name, benefit_plan, username)
    project.status = ProjectStatus.IN_PROGRESS
    project.save(username=username)
    return project


def enroll_worker(project, username, status=BeneficiaryStatus.ACTIVE, enroll=True):
    individual = create_individual(username)
    beneficiary = Beneficiary(
        individual=individual,
        benefit_plan=project.benefit_plan,
        status=status,
        project=project if enroll else None,
        json_ext={},
    )
    beneficiary.save(username=username)
    return beneficiary
