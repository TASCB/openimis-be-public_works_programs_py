"""Reviews run on the approval engine: the flow's steps decide who signs, and inbox decisions reach the records."""
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import graphene
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings

from approval.models import ApprovalFlow, ApprovalRequest
from approval.services import ApprovalService
from core.models import User
from public_works_programs.schema import Mutation, Query
from public_works_programs.tests import test_pwp_workflow as base
from public_works_programs.workflow import execute
from public_works_programs.workflow_models import PwpSpd


@override_settings(ROW_SECURITY=False)
class ReviewFlowTest(TestCase):
    setUpTestData = base.PwpWorkflowTest.__dict__["setUpTestData"]
    setUp = base.PwpWorkflowTest.setUp
    register = base.PwpWorkflowTest.register
    capture = base.PwpWorkflowTest.capture

    def flow(self, **config):
        flow = ApprovalFlow.objects.get(code="PWP_SPD_APPROVAL")
        flow.config = config
        flow.save(username=self.paa.username)
        return flow

    def detail(self, user, spd_id):
        response = graphene.Schema(query=Query, mutation=Mutation).execute(
            'query($id: UUID!) { pwpSpd(spdId: $id) }', variable_values={"id": str(spd_id)},
            context_value=SimpleNamespace(user=user))
        self.assertIsNone(response.errors, response.errors)
        return response.data["pwpSpd"]

    def test_the_seeded_flows_are_paa_then_tmu_by_different_people(self):
        for code in ("PWP_SPD_APPROVAL", "PWP_PARTICIPANT_LIST_APPROVAL", "PWP_MUSTER_APPROVAL",
                     "PWP_PARTICIPANT_CHANGE_APPROVAL"):
            config = ApprovalFlow.objects.get(code=code).config
            self.assertEqual([step["required_right"] for step in config["steps"]], ["215010", "215011"])
            self.assertTrue(config["enforce_distinct_approvers"])

    def test_a_reconfigured_flow_is_followed(self):
        self.flow(steps=[{"code": "DED", "label": "District engineer", "required_right": "215010"}],
                  enforce_requester_not_approver=True)
        spd = self.capture()
        review = self.detail(self.paa, spd["id"])["review"]
        self.assertEqual(review["current"]["label"], "District engineer")
        self.assertFalse(review["can_decide"])  # the requester may not sign
        with self.assertRaisesMessage(ValidationError, "someone else must sign the District engineer step"):
            execute(self.paa, "review_spd", {"id": spd["id"], "decision": "APPROVED"})
        execute(self.tmu, "review_spd", {"id": spd["id"], "decision": "APPROVED"})
        self.assertEqual(PwpSpd.objects.get(pk=spd["id"]).status, "APPROVED")  # one step was enough

    def test_a_step_needs_its_right(self):
        spd = self.capture()
        from approval.apps import ApprovalConfig
        withheld = {"215010", *ApprovalConfig.gql_override_perms}
        with patch.object(User, "has_perms", side_effect=lambda perms: not withheld & set(perms)):
            with self.assertRaisesMessage(ValidationError, "You may not sign the PAA review step"):
                execute(self.tmu, "review_spd", {"id": spd["id"], "decision": "APPROVED"})
            self.assertFalse(self.detail(self.tmu, spd["id"])["review"]["can_decide"])

    def test_decisions_taken_in_the_generic_inbox_reach_the_subproject(self):
        spd = PwpSpd.objects.get(pk=self.capture()["id"])
        request = ApprovalRequest.objects.get(pk=spd.approval_request)
        ApprovalService(self.paa).approve(request.pk, request.steps.get(order=1).pk)
        ApprovalService(self.tmu).return_for_correction(request.pk, request.steps.get(order=2).pk, comment="Budget")
        self.assertEqual(PwpSpd.objects.get(pk=spd.pk).status, "RETURNED")
        execute(self.paa, "update_spd", {"id": spd.pk, "budget": "9000"})
        spd.refresh_from_db()
        self.assertEqual(spd.status, "IN_REVIEW")
        self.assertEqual(ApprovalRequest.objects.get(pk=request.pk).status, "RETURNED")  # the new review is a new request
        fresh = ApprovalRequest.objects.get(pk=spd.approval_request)
        ApprovalService(self.paa).approve(fresh.pk, fresh.steps.get(order=1).pk)
        ApprovalService(self.tmu).approve(fresh.pk, fresh.steps.get(order=2).pk)
        self.assertEqual(PwpSpd.objects.get(pk=spd.pk).status, "APPROVED")

    def test_a_record_reviewed_before_the_engine_keeps_its_paa_signature(self):
        self.register()
        spd = PwpSpd.objects.create(created_by=self.paa, programme=self.programme, name="Old", location=self.location,
                                    sector=self.sector, start_date=self.programme.start_date,
                                    end_date=self.programme.end_date, budget="1", capture_source="WEB",
                                    status="IN_REVIEW", paa_approved_by=self.paa)
        review = self.detail(self.tmu, spd.pk)["review"]
        self.assertEqual([step["status"] for step in review["steps"]], ["APPROVED", "PENDING"])
        execute(self.tmu, "review_spd", {"id": spd.pk, "decision": "APPROVED"})
        self.assertEqual(PwpSpd.objects.get(pk=spd.pk).status, "APPROVED")

    def test_deleting_or_withdrawing_cancels_the_open_request(self):
        spd = PwpSpd.objects.get(pk=self.capture()["id"])
        request_id = spd.approval_request
        execute(self.paa, "delete_spd", {"id": spd.pk})
        self.assertEqual(ApprovalRequest.objects.get(pk=request_id).status, "CANCELLED")
