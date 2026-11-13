import datetime
import json

from core.models.openimis_graphql_test_case import BaseTestContext
from core.test_helpers import create_test_interactive_user
from public_works_programs.dates import local_today
from public_works_programs.models import WorkAttendance, WorkAttendanceStatus
from public_works_programs.tests.test_helpers import (
    create_in_progress_project,
    enroll_worker,
    get_admin_user,
)
from social_protection.tests.test_helpers import PatchedOpenIMISGraphQLTestCase


class WorkAttendanceGQLTest(PatchedOpenIMISGraphQLTestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user = get_admin_user()
        cls.user_token = BaseTestContext(user=cls.user).get_jwt()
        # role 1 carries no public works rights
        cls.no_rights_user = create_test_interactive_user(username="pwpUserNoRight", roles=[1])
        cls.no_rights_token = BaseTestContext(user=cls.no_rights_user).get_jwt()

        username = cls.user.username
        cls.project = create_in_progress_project(username)
        cls.worker = enroll_worker(cls.project, username)
        cls.yesterday = local_today() - datetime.timedelta(days=1)

        cls.attendance = WorkAttendance(
            project=cls.project,
            beneficiary=cls.worker,
            work_date=cls.yesterday,
            status=WorkAttendanceStatus.PRESENT,
            hours_worked=8,
        )
        cls.attendance.save(username=username)

    def _auth(self, token=None):
        return {"HTTP_AUTHORIZATION": f"Bearer {token or self.user_token}"}

    def test_query(self):
        response = self.query(
            f"""
            query {{
              workAttendance(project_Id: "{self.project.id}", isDeleted: false) {{
                totalCount
                edges {{ node {{ id workDate status hoursWorked beneficiary {{ id }} }} }}
              }}
            }}
            """,
            headers=self._auth(),
        )
        self.assertResponseNoErrors(response)
        data = json.loads(response.content)['data']['workAttendance']
        self.assertEqual(data['totalCount'], 1)
        self.assertEqual(data['edges'][0]['node']['status'], 'PRESENT')
        self.assertEqual(data['edges'][0]['node']['workDate'], self.yesterday.isoformat())

    def test_query_permission(self):
        query_str = "query { workAttendance(first: 10) { totalCount } }"

        content = json.loads(self.query(query_str).content)
        self.assertEqual(content['errors'][0]['message'], 'Unauthorized')

        content = json.loads(self.query(query_str, headers=self._auth(self.no_rights_token)).content)
        self.assertEqual(content['errors'][0]['message'], 'Unauthorized')

    def test_create_mutation(self):
        two_days_ago = self.yesterday - datetime.timedelta(days=1)
        response = self.query(
            """
            mutation CreateWorkAttendance($input: CreateWorkAttendanceMutationInput!) {
              createWorkAttendance(input: $input) { clientMutationId internalId }
            }
            """,
            variables={"input": {
                "projectId": str(self.project.id),
                "beneficiaryId": str(self.worker.id),
                "workDate": two_days_ago.isoformat(),
                "status": "ABSENT",
                "remarks": "Sick leave",
                "clientMutationId": "pwp-create-1",
            }},
            headers=self._auth(),
        )
        self.assertResponseNoErrors(response)
        data = json.loads(response.content)['data']['createWorkAttendance']
        self.assert_mutation_success(data['internalId'], self.user_token)

        attendance = WorkAttendance.objects.get(
            beneficiary=self.worker, work_date=two_days_ago, is_deleted=False,
        )
        self.assertEqual(attendance.status, WorkAttendanceStatus.ABSENT)
        self.assertTrue(attendance.mutations.filter(mutation__client_mutation_id="pwp-create-1").exists())

    def test_create_mutation_duplicate_day_fails(self):
        response = self.query(
            """
            mutation CreateWorkAttendance($input: CreateWorkAttendanceMutationInput!) {
              createWorkAttendance(input: $input) { clientMutationId internalId }
            }
            """,
            variables={"input": {
                "projectId": str(self.project.id),
                "beneficiaryId": str(self.worker.id),
                "workDate": self.yesterday.isoformat(),
            }},
            headers=self._auth(),
        )
        self.assertResponseNoErrors(response)
        data = json.loads(response.content)['data']['createWorkAttendance']
        self.assert_mutation_error(data['internalId'], self.user_token, 'is already recorded')

    def test_create_mutation_without_rights_fails(self):
        response = self.query(
            """
            mutation CreateWorkAttendance($input: CreateWorkAttendanceMutationInput!) {
              createWorkAttendance(input: $input) { clientMutationId internalId }
            }
            """,
            variables={"input": {
                "projectId": str(self.project.id),
                "beneficiaryId": str(self.worker.id),
                "workDate": (self.yesterday - datetime.timedelta(days=5)).isoformat(),
            }},
            headers=self._auth(self.no_rights_token),
        )
        self.assertResponseNoErrors(response)
        data = json.loads(response.content)['data']['createWorkAttendance']
        self.assert_mutation_error(data['internalId'], self.no_rights_token, 'authentication_required')

    def test_update_and_delete_mutations(self):
        attendance = WorkAttendance(
            project=self.project,
            beneficiary=self.worker,
            work_date=self.yesterday - datetime.timedelta(days=3),
            hours_worked=4,
        )
        attendance.save(username=self.user.username)

        response = self.query(
            """
            mutation UpdateWorkAttendance($input: UpdateWorkAttendanceMutationInput!) {
              updateWorkAttendance(input: $input) { internalId }
            }
            """,
            variables={"input": {"id": str(attendance.id), "status": "EXCUSED", "hoursWorked": "0"}},
            headers=self._auth(),
        )
        self.assertResponseNoErrors(response)
        self.assert_mutation_success(
            json.loads(response.content)['data']['updateWorkAttendance']['internalId'], self.user_token,
        )
        attendance.refresh_from_db()
        self.assertEqual(attendance.status, WorkAttendanceStatus.EXCUSED)

        response = self.query(
            """
            mutation DeleteWorkAttendance($input: DeleteWorkAttendanceMutationInput!) {
              deleteWorkAttendance(input: $input) { internalId }
            }
            """,
            variables={"input": {"ids": [str(attendance.id)]}},
            headers=self._auth(),
        )
        self.assertResponseNoErrors(response)
        self.assert_mutation_success(
            json.loads(response.content)['data']['deleteWorkAttendance']['internalId'], self.user_token,
        )
        attendance.refresh_from_db()
        self.assertTrue(attendance.is_deleted)
