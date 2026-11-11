import json

from core.models.openimis_graphql_test_case import BaseTestContext
from core.test_helpers import create_test_interactive_user
from public_works_programs.models import ProjectActivity, ProjectActivityStatus
from public_works_programs.tests.test_helpers import create_in_progress_project, get_admin_user
from social_protection.models import Activity
from social_protection.tests.test_helpers import PatchedOpenIMISGraphQLTestCase


class ProjectActivityGQLTest(PatchedOpenIMISGraphQLTestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user = get_admin_user()
        cls.user_token = BaseTestContext(user=cls.user).get_jwt()
        cls.no_rights_user = create_test_interactive_user(username="pwpActivityNoRight", roles=[1])
        cls.no_rights_token = BaseTestContext(user=cls.no_rights_user).get_jwt()

        cls.project = create_in_progress_project(cls.user.username)
        cls.activity = ProjectActivity(project=cls.project, name="Dig trenches", status=ProjectActivityStatus.PLANNED)
        cls.activity.save(username=cls.user.username)

    def _auth(self, token=None):
        return {"HTTP_AUTHORIZATION": f"Bearer {token or self.user_token}"}

    def _mutate(self, name, input_type, variables, token=None):
        return self.query(
            f"""
            mutation M($input: {input_type}!) {{
              {name}(input: $input) {{ clientMutationId internalId }}
            }}
            """,
            variables={"input": variables},
            headers=self._auth(token),
        )

    def test_query(self):
        response = self.query(
            f"""
            query {{
              projectActivity(project_Id: "{self.project.id}", isDeleted: false) {{
                totalCount
                edges {{ node {{ id name status workAttendanceCount project {{ id }} }} }}
              }}
            }}
            """,
            headers=self._auth(),
        )
        self.assertResponseNoErrors(response)
        data = json.loads(response.content)['data']['projectActivity']
        self.assertEqual(data['totalCount'], 1)
        self.assertEqual(data['edges'][0]['node']['name'], 'Dig trenches')
        self.assertEqual(data['edges'][0]['node']['workAttendanceCount'], 0)

    def test_query_permission(self):
        content = json.loads(self.query(
            "query { projectActivity(first: 10) { totalCount } }", headers=self._auth(self.no_rights_token),
        ).content)
        self.assertEqual(content['errors'][0]['message'], 'Unauthorized')

    def test_create_update_delete(self):
        response = self._mutate("createProjectActivity", "CreateProjectActivityMutationInput", {
            "projectId": str(self.project.id),
            "name": "Plant trees",
            "startDate": "2026-01-05",
            "endDate": "2026-02-05",
            "status": "IN_PROGRESS",
            "locationId": str(self.project.location.uuid),
            "clientMutationId": "pwp-activity-create-1",
        })
        self.assertResponseNoErrors(response)
        self.assert_mutation_success(
            json.loads(response.content)['data']['createProjectActivity']['internalId'], self.user_token,
        )
        created = ProjectActivity.objects.get(project=self.project, name="Plant trees", is_deleted=False)
        self.assertEqual(created.location_id, self.project.location_id)
        self.assertTrue(created.mutations.filter(mutation__client_mutation_id="pwp-activity-create-1").exists())

        response = self._mutate("updateProjectActivity", "UpdateProjectActivityMutationInput", {
            "id": str(created.id), "name": "Plant trees", "status": "COMPLETED", "description": "Done",
            "locationId": None,
        })
        self.assertResponseNoErrors(response)
        self.assert_mutation_success(
            json.loads(response.content)['data']['updateProjectActivity']['internalId'], self.user_token,
        )
        created.refresh_from_db()
        self.assertEqual(created.status, ProjectActivityStatus.COMPLETED)
        self.assertIsNone(created.location_id)

        response = self._mutate("deleteProjectActivity", "DeleteProjectActivityMutationInput", {
            "ids": [str(created.id)],
        })
        self.assertResponseNoErrors(response)
        self.assert_mutation_success(
            json.loads(response.content)['data']['deleteProjectActivity']['internalId'], self.user_token,
        )
        created.refresh_from_db()
        self.assertTrue(created.is_deleted)

    def test_activity_type_mutations(self):
        response = self._mutate("createActivityType", "CreateActivityTypeMutationInput", {"name": "Terracing"})
        self.assertResponseNoErrors(response)
        self.assert_mutation_success(
            json.loads(response.content)['data']['createActivityType']['internalId'], self.user_token,
        )
        activity_type = Activity.objects.get(name="Terracing")

        response = self._mutate("updateActivityType", "UpdateActivityTypeMutationInput", {
            "id": str(activity_type.id), "name": "Hillside terracing",
        })
        self.assertResponseNoErrors(response)
        self.assert_mutation_success(
            json.loads(response.content)['data']['updateActivityType']['internalId'], self.user_token,
        )
        activity_type.refresh_from_db()
        self.assertEqual(activity_type.name, "Hillside terracing")

    def test_restore_activity_type_mutation(self):
        activity_type = Activity(name="Spring protection")
        activity_type.save(username=self.user.username)
        activity_type.delete(username=self.user.username)

        response = self._mutate("restoreActivityType", "RestoreActivityTypeMutationInput", {"id": str(activity_type.id)})
        self.assertResponseNoErrors(response)
        self.assert_mutation_success(
            json.loads(response.content)['data']['restoreActivityType']['internalId'], self.user_token,
        )
        activity_type.refresh_from_db()
        self.assertFalse(activity_type.is_deleted)

    def test_activity_type_mutation_without_rights_fails(self):
        response = self._mutate(
            "createActivityType", "CreateActivityTypeMutationInput", {"name": "Not allowed"}, token=self.no_rights_token,
        )
        self.assertResponseNoErrors(response)
        data = json.loads(response.content)['data']['createActivityType']
        self.assert_mutation_error(data['internalId'], self.no_rights_token, 'authentication_required')
        self.assertFalse(Activity.objects.filter(name="Not allowed").exists())
