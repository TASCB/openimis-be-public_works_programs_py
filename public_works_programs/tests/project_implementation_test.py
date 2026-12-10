import json

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from core.models.openimis_graphql_test_case import BaseTestContext
from core.test_helpers import create_test_interactive_user
from public_works_programs import project_implementation
from public_works_programs.tests.test_helpers import create_in_progress_project, get_admin_user
from social_protection.models import Project
from social_protection.tests.test_helpers import PatchedOpenIMISGraphQLTestCase


class ProjectImplementationCleanTest(SimpleTestCase):

    def test_empty_values_are_kept_as_none(self):
        record = project_implementation.clean({})
        self.assertEqual(set(record), set(project_implementation.FIELDS))
        self.assertTrue(all(value is None for value in record.values()))

    def test_values_are_normalised(self):
        record = project_implementation.clean({
            "implementation_start_date": "2026-01-05",
            "completion_date": "2026-06-30",
            "inauguration_date": "2026-07-15",
            "disbursement_type": "first",
            "disbursement_amount": "1500000.5",
        })
        self.assertEqual(record["implementation_start_date"], "2026-01-05")
        self.assertEqual(record["disbursement_type"], "FIRST")
        self.assertEqual(record["disbursement_amount"], "1500000.50")

    def test_invalid_values_are_refused(self):
        for data in (
            {"disbursement_type": "PARTIAL"},
            {"disbursement_amount": "-1"},
            {"disbursement_amount": "abc"},
            {"completion_date": "30/06/2026"},
            {"implementation_start_date": "2026-06-01", "completion_date": "2026-05-01"},
            {"completion_date": "2026-06-01", "inauguration_date": "2026-05-01"},
            {"budget": "1"},
        ):
            with self.subTest(data=data), self.assertRaises(ValidationError):
                project_implementation.clean(data)


class ProjectImplementationGQLTest(PatchedOpenIMISGraphQLTestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user = get_admin_user()
        cls.user_token = BaseTestContext(user=cls.user).get_jwt()
        cls.no_rights_user = create_test_interactive_user(username="pwpImplNoRight", roles=[1])
        cls.no_rights_token = BaseTestContext(user=cls.no_rights_user).get_jwt()
        cls.project = create_in_progress_project(cls.user.username)
        cls.project.json_ext = {"other": "kept"}
        cls.project.save(username=cls.user.username)

    def _set(self, variables, token=None):
        return self.query(
            """
            mutation M($input: SetProjectImplementationMutationInput!) {
              setProjectImplementation(input: $input) { clientMutationId internalId }
            }
            """,
            variables={"input": {"id": str(self.project.id), **variables}},
            headers={"HTTP_AUTHORIZATION": f"Bearer {token or self.user_token}"},
        )

    def test_saves_into_json_ext_and_keeps_other_keys(self):
        response = self._set({
            "implementationStartDate": "2026-01-05",
            "dateReviewedBySet": "2026-01-02",
            "disbursementType": "FULL",
            "disbursementDateReceived": "2026-01-10",
            "disbursementAmount": "2500000",
            "completionDate": "2026-06-30",
            "inaugurationDate": "2026-07-15",
        })
        self.assertResponseNoErrors(response)
        self.assert_mutation_success(
            json.loads(response.content)['data']['setProjectImplementation']['internalId'], self.user_token,
        )
        project = Project.objects.get(id=self.project.id)
        self.assertEqual(project.json_ext["other"], "kept")
        self.assertEqual(project.json_ext["implementation"]["disbursement_type"], "FULL")
        self.assertEqual(project.json_ext["implementation"]["disbursement_amount"], "2500000.00")
        self.assertEqual(project.json_ext["implementation"]["completion_date"], "2026-06-30")

        response = self.query(
            f'query {{ project(id: "{self.project.id}") {{ edges {{ node {{ jsonExt }} }} }} }}',
            headers={"HTTP_AUTHORIZATION": f"Bearer {self.user_token}"},
        )
        self.assertResponseNoErrors(response)
        node = json.loads(response.content)['data']['project']['edges'][0]['node']
        self.assertEqual(json.loads(node['jsonExt'])['implementation']['inauguration_date'], "2026-07-15")

    def test_invalid_values_are_not_saved(self):
        response = self._set({"completionDate": "2026-01-01", "inaugurationDate": "2025-12-01"})
        self.assertResponseNoErrors(response)
        self.assert_mutation_error(
            json.loads(response.content)['data']['setProjectImplementation']['internalId'], self.user_token,
            "inauguration date cannot be before",
        )
        self.assertNotIn("implementation", Project.objects.get(id=self.project.id).json_ext or {})

    def test_needs_project_rights(self):
        response = self._set({"disbursementType": "FULL"}, token=self.no_rights_token)
        content = json.loads(response.content)
        if 'errors' not in content:
            self.assert_mutation_error(
                content['data']['setProjectImplementation']['internalId'], self.user_token,
                "authentication_required",
            )
        self.assertNotIn("implementation", Project.objects.get(id=self.project.id).json_ext or {})
