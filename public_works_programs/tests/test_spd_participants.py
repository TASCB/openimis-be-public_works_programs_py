"""Subproject participants: households inherited from the programme, members chosen per SPD, PAA then TMU approval."""
import datetime
from types import SimpleNamespace
from uuid import uuid4

import graphene
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from individual.models import Group, GroupIndividual, Individual
from location.models import Location

from public_works_programs.schema import Mutation, Query
from public_works_programs.tests import test_pwp_workflow as base
from public_works_programs.workflow import execute
from public_works_programs.workflow_models import PwpHousehold, PwpParticipant, PwpParticipantList, PwpSector, PwpSpd


@override_settings(ROW_SECURITY=False)
class SpdParticipantTest(TestCase):
    """Borrows the workflow fixture: one programme on a village, one registered household with an 18-65 head."""
    setUpTestData = base.PwpWorkflowTest.__dict__["setUpTestData"]
    setUp = base.PwpWorkflowTest.setUp
    register = base.PwpWorkflowTest.register

    def spd(self, **overrides):
        self.register()
        data = {"programme_id": self.programme.pk, "client_reference": str(uuid4()), "location_id": self.location.pk,
                "name": "Road repair", "sector": "Roads", "budget": "10000",
                "start_date": self.programme.start_date, "end_date": self.programme.end_date, **overrides}
        result = execute(self.paa, "capture_spd", data)
        execute(self.paa, "paa_spd", {"id": result["id"], "decision": "APPROVED"})
        execute(self.tmu, "tmu_spd", {"id": result["id"], "decision": "APPROVED"})
        return PwpSpd.objects.get(pk=result["id"])

    def member(self, first_name, dob=datetime.date(1995, 5, 5), json_ext=None):
        person = Individual(first_name=first_name, last_name="Member", dob=dob, location=self.location, json_ext=json_ext or {})
        person.save(user=self.paa)
        GroupIndividual(group=self.group, individual=person, role="SON").save(user=self.paa)
        return person

    def select(self, spd, *people):
        enrollment = PwpHousehold.objects.get(programme=self.programme, household=self.group)
        return execute(self.paa, "save_participants", {"spd_id": spd.pk, "selections": [
            {"enrollment_id": str(enrollment.pk), "member_ids": [str(person.pk) for person in people]}]})

    def approve_list(self, spd):
        execute(self.paa, "submit_participants", {"spd_id": spd.pk})
        execute(self.paa, "paa_participants", {"spd_id": spd.pk, "decision": "APPROVED"})
        execute(self.tmu, "tmu_participants", {"spd_id": spd.pk, "decision": "APPROVED"})

    def graphql(self, query, **variables):
        response = graphene.Schema(query=Query, mutation=Mutation).execute(
            query, variable_values=variables, context_value=SimpleNamespace(user=self.paa))
        self.assertIsNone(response.errors, response.errors)
        return response.data

    def test_spd_must_sit_inside_an_approved_working_paa(self):
        self.register()
        outside = Location.objects.create(code="PWP-OUT-V", name="Outside village", type="V",
                                          parent=self.location.parent, validity_from=self.day)
        with self.assertRaisesMessage(ValidationError, "approved working PAAs"):
            execute(self.paa, "capture_spd", {"programme_id": self.programme.pk, "client_reference": str(uuid4()),
                "location_id": outside.pk, "name": "X", "sector": "Roads", "budget": "1",
                "start_date": self.programme.start_date, "end_date": self.programme.end_date})

    def test_ward_spd_inherits_households_of_every_village_in_it(self):
        self.programme.operating_locations.set([self.location.parent])
        spd = self.spd(location_id=self.location.parent_id)
        data = self.graphql('query($id: UUID!) { pwpSpdCandidates(spdId: $id) }', id=str(spd.pk))["pwpSpdCandidates"]
        self.assertEqual([row["code"] for row in data["households"]], [self.group.code])

    def test_participants_are_saved_replaced_and_must_be_able_to_work(self):
        spd = self.spd()
        son = self.member("Son")
        self.select(spd, self.worker, son)
        self.assertEqual(PwpParticipant.objects.filter(participant_list__spd=spd).count(), 2)
        self.select(spd, son)
        self.assertEqual(list(PwpParticipant.objects.values_list("individual_id", flat=True)), [son.pk])
        child = self.member("Child", dob=self.day.replace(year=self.day.year - 10))
        with self.assertRaisesMessage(ValidationError, "aged 18-65"):
            self.select(spd, child)
        disabled = self.member("Disabled", json_ext={"disability_mobility": 2})
        with self.assertRaisesMessage(ValidationError, "no recorded disability"):
            self.select(spd, disabled)

    def test_only_programme_households_at_the_location_can_be_selected(self):
        spd = self.spd()
        stranger = Group(code="PWP-NOT-REG", location=self.location, json_ext={"pmt_score_household": 15})
        stranger.save(user=self.paa)
        with self.assertRaisesMessage(ValidationError, "programme households at this SPD's location"):
            execute(self.paa, "save_participants", {"spd_id": spd.pk, "selections": [
                {"enrollment_id": str(uuid4()), "member_ids": [str(self.worker.pk)]}]})

    def test_a_member_works_on_one_spd_per_period_but_a_household_may_send_others(self):
        first = self.spd()
        second = self.spd(name="Second site")
        son = self.member("Son")
        self.select(first, self.worker)
        with self.assertRaisesMessage(ValidationError, "already works on Road repair"):
            self.select(second, self.worker)
        self.select(second, son)
        candidates = self.graphql('query($id: UUID!) { pwpSpdCandidates(spdId: $id) }', id=str(second.pk))
        members = {m["first_name"]: m for m in candidates["pwpSpdCandidates"]["households"][0]["members"]}
        self.assertEqual(members["PWP"]["busy"], "Road repair")
        self.assertTrue(members["Son"]["listed"])

    def test_list_is_reviewed_then_locked_and_unlocks_musters(self):
        spd = self.spd()
        with self.assertRaisesMessage(ValidationError, "participant list"):
            execute(self.paa, "create_muster", {"spd_id": spd.pk, "year": self.day.year, "month": self.day.month})
        with self.assertRaisesMessage(ValidationError, "at least one participant"):
            execute(self.paa, "submit_participants", {"spd_id": spd.pk})
        self.select(spd, self.worker)
        execute(self.paa, "submit_participants", {"spd_id": spd.pk})
        with self.assertRaisesMessage(ValidationError, "under review or approved"):
            self.select(spd, self.worker)
        execute(self.paa, "paa_participants", {"spd_id": spd.pk, "decision": "APPROVED"})
        with self.assertRaisesMessage(ValidationError, "a different person must sign"):
            execute(self.paa, "tmu_participants", {"spd_id": spd.pk, "decision": "APPROVED"})
        execute(self.tmu, "tmu_participants", {"spd_id": spd.pk, "decision": "APPROVED"})
        self.assertEqual(PwpParticipantList.objects.get(spd=spd).status, "APPROVED")
        execute(self.paa, "create_muster", {"spd_id": spd.pk, "year": self.day.year, "month": self.day.month})

    def test_returned_list_can_be_corrected(self):
        spd = self.spd()
        self.select(spd, self.worker)
        execute(self.paa, "submit_participants", {"spd_id": spd.pk})
        with self.assertRaises(ValidationError):
            execute(self.paa, "paa_participants", {"spd_id": spd.pk, "decision": "RETURNED"})
        execute(self.paa, "paa_participants", {"spd_id": spd.pk, "decision": "RETURNED", "comment": "Add the son"})
        self.select(spd, self.worker, self.member("Son"))
        execute(self.paa, "submit_participants", {"spd_id": spd.pk})
        self.assertEqual(PwpParticipantList.objects.get(spd=spd).status, "IN_REVIEW")

    def test_only_listed_members_can_be_marked_present(self):
        spd = self.spd()
        son = self.member("Son")
        self.select(spd, son)
        self.approve_list(spd)
        result = execute(self.paa, "create_muster", {"spd_id": spd.pk, "year": self.day.year, "month": self.day.month})
        enrollment = PwpHousehold.objects.get()
        entry = {"enrollment_id": str(enrollment.pk), "present": True}
        with self.assertRaisesMessage(ValidationError, "not a registered participant"):
            execute(self.paa, "save_attendance", {"id": result["id"], "work_date": self.day,
                                                  "entries": [dict(entry, worker_id=str(self.worker.pk))]})
        execute(self.paa, "save_attendance", {"id": result["id"], "work_date": self.day,
                                              "entries": [dict(entry, worker_id=str(son.pk))]})

    def test_subproject_queries_show_the_steps(self):
        spd = self.spd()
        rows = self.graphql('query($p: UUID) { pwpSpds(programmeId: $p) }', p=str(self.programme.pk))["pwpSpds"]
        self.assertEqual(rows["total_count"], 1)
        self.assertEqual(rows["spds"][0]["step"], 2)
        self.select(spd, self.worker)
        detail = self.graphql('query($id: UUID!) { pwpSpd(spdId: $id) }', id=str(spd.pk))["pwpSpd"]
        self.assertEqual(detail["participant_list"]["status"], "DRAFT")
        self.assertEqual(detail["participant_list"]["households"][0]["members"][0]["id"], str(self.worker.pk))
        self.assertEqual(detail["available_households"], 1)
        self.approve_list(spd)
        detail = self.graphql('query($id: UUID!) { pwpSpd(spdId: $id) }', id=str(spd.pk))["pwpSpd"]
        self.assertEqual(detail["step"], 4)
        self.assertIn("review_list", [event["action"] for event in detail["events"]])
        filtered = self.graphql('{ pwpSpds(status: "ATTENDANCE") }')["pwpSpds"]
        self.assertEqual(filtered["total_count"], 1)
        locations = self.graphql('query($p: UUID!) { pwpSpdLocations(programmeId: $p) }', p=str(self.programme.pk))
        self.assertEqual(locations["pwpSpdLocations"]["locations"][0]["households"], 1)


    def propose(self, **values):
        return execute(self.paa, "propose_sector", values)

    def review(self, change, decision="APPROVED", user=None, comment=""):
        return execute(user or self.tmu, "review_sector_change", {"id": change["id"], "decision": decision,
                                                                  "comment": comment})

    def test_a_new_sector_exists_only_once_another_user_approves_it(self):
        change = self.propose(code="water", name="Water supply", note="Boreholes")
        self.assertFalse(PwpSector.objects.filter(code="WATER").exists())
        with self.assertRaisesMessage(ValidationError, "proposes this code or name"):
            self.propose(code="W2", name="water supply")
        with self.assertRaisesMessage(ValidationError, "another user must review it"):
            self.review(change, user=self.paa)
        with self.assertRaisesMessage(ValidationError, "Explain what must change"):
            self.review(change, "RETURNED")
        approved = self.review(change)
        sector = PwpSector.objects.get(pk=approved["sector_id"])
        self.assertEqual((sector.code, sector.name, sector.is_active), ("WATER", "Water supply", True))
        with self.assertRaisesMessage(ValidationError, "no longer awaiting review"):
            self.review(change)

    def test_edits_and_deactivation_wait_for_review_and_keep_existing_subprojects(self):
        spd = self.spd(sector_id=str(self.sector.pk), sector=None)
        change = self.propose(id=str(self.sector.pk), code="ROADS", name="Roads", is_active=False)
        with self.assertRaisesMessage(ValidationError, "already awaiting review"):
            self.propose(id=str(self.sector.pk), code="ROADS", name="Road works")
        self.assertTrue(PwpSector.objects.get(pk=self.sector.pk).is_active)
        self.review(change)
        with self.assertRaisesMessage(ValidationError, "Choose an active sector"):
            self.spd(sector_id=str(self.sector.pk), sector=None, name="Another")
        spd.refresh_from_db()
        self.assertEqual(spd.sector_id, self.sector.pk)
        with self.assertRaisesMessage(ValidationError, "Nothing was changed"):
            self.propose(id=str(self.sector.pk), code="ROADS", name="Roads", is_active=False)
        listed = self.graphql("{ pwpSectors }")["pwpSectors"]
        self.assertNotIn("Roads", [sector["name"] for sector in listed["sectors"]])
        everything = self.graphql("{ pwpSectors(includeInactive: true) }")["pwpSectors"]
        self.assertEqual({sector["name"]: sector["used"] for sector in everything["sectors"]}["Roads"], 1)
        self.assertEqual(everything["history"][0]["previous"]["is_active"], True)

    def test_returned_and_withdrawn_changes_leave_the_list_alone(self):
        change = self.propose(code="FOREST", name="Forestry")
        pending = self.graphql("{ pwpSectors(includeInactive: true) }")["pwpSectors"]["pending"]
        self.assertEqual([(item["kind"], item["own"]) for item in pending], [("NEW", True)])
        self.review(change, "RETURNED", comment="Use Environment")
        self.assertFalse(PwpSector.objects.filter(code="FOREST").exists())
        again = self.propose(code="ENV", name="Environment")
        with self.assertRaisesMessage(ValidationError, "Only the user who proposed"):
            execute(self.tmu, "withdraw_sector_change", {"id": again["id"]})
        execute(self.paa, "withdraw_sector_change", {"id": again["id"]})
        self.assertFalse(PwpSector.objects.filter(code="ENV").exists())

    def test_an_unused_sector_is_deleted_only_once_another_user_approves(self):
        new = self.review(self.propose(code="FOREST", name="Forestry"))
        sector_id = new["sector_id"]
        detail = self.graphql('query($id: UUID!) { pwpSector(sectorId: $id) }', id=sector_id)["pwpSector"]
        self.assertEqual((detail["sector"]["code"], detail["sector"]["used"], detail["pending"]), ("FOREST", 0, None))
        self.assertEqual([item["kind"] for item in detail["history"]], ["NEW"])
        removal = self.propose(id=sector_id, remove=True, note="Never used")
        detail = self.graphql('query($id: UUID!) { pwpSector(sectorId: $id) }', id=sector_id)["pwpSector"]
        self.assertEqual((detail["pending"]["kind"], detail["sector"]["pending"]), ("REMOVE", True))
        self.assertTrue(PwpSector.objects.filter(pk=sector_id).exists())
        self.review(removal)
        self.assertFalse(PwpSector.objects.filter(pk=sector_id).exists())
        history = self.graphql("{ pwpSectors(includeInactive: true) }")["pwpSectors"]["history"]
        self.assertEqual([item["kind"] for item in history[:2]], ["REMOVE", "NEW"])
        self.assertEqual(history[0]["previous"]["code"], "FOREST")

    def test_a_sector_with_subprojects_cannot_be_deleted(self):
        self.spd(sector_id=str(self.sector.pk), sector=None)
        with self.assertRaisesMessage(ValidationError, "Deactivate it instead"):
            self.propose(id=str(self.sector.pk), remove=True)
        detail = self.graphql('query($id: UUID!) { pwpSector(sectorId: $id) }', id=str(self.sector.pk))["pwpSector"]
        self.assertEqual(detail["sector"]["used"], 1)
        self.assertEqual(len(detail["subprojects"]), 1)

    def test_a_subproject_captured_after_a_deletion_is_proposed_blocks_it(self):
        removal = self.propose(id=str(self.sector.pk), remove=True)
        self.spd(sector_id=str(self.sector.pk), sector=None)
        with self.assertRaisesMessage(ValidationError, "deactivate the sector instead"):
            self.review(removal)
        self.assertTrue(PwpSector.objects.filter(pk=self.sector.pk).exists())

    def test_proposing_and_reviewing_need_their_own_rights(self):
        from unittest.mock import patch
        from django.core.exceptions import PermissionDenied
        from core.models import User
        with patch.object(User, "has_perms", side_effect=lambda perms: "215013" not in perms):
            with self.assertRaises(PermissionDenied):
                self.propose(code="X", name="X")
        change = self.propose(code="X", name="X")
        with patch.object(User, "has_perms", side_effect=lambda perms: "215009" not in perms):
            with self.assertRaises(PermissionDenied):
                self.review(change)

    def test_older_clients_may_name_the_sector(self):
        spd = self.spd(sector="roads")
        self.assertEqual(spd.sector, self.sector)
        with self.assertRaisesMessage(ValidationError, "Choose an active sector"):
            self.spd(sector="Unknown sector", name="Other")

    def test_resubmit_can_change_the_sector(self):
        other = PwpSector.objects.create(code="FOREST", name="Forestry", created_by=self.paa)
        self.register()
        result = execute(self.paa, "capture_spd", {"programme_id": self.programme.pk, "client_reference": str(uuid4()),
            "location_id": self.location.pk, "name": "Trees", "sector_id": str(self.sector.pk), "budget": "1",
            "start_date": self.programme.start_date, "end_date": self.programme.end_date})
        execute(self.paa, "paa_spd", {"id": result["id"], "decision": "RETURNED", "comment": "Wrong sector"})
        execute(self.paa, "resubmit_spd", {"id": result["id"], "sector_id": str(other.pk)})
        self.assertEqual(PwpSpd.objects.get(pk=result["id"]).sector, other)


    def capture_only(self, **overrides):
        self.register()
        data = {"programme_id": self.programme.pk, "client_reference": str(uuid4()), "location_id": self.location.pk,
                "name": "Road repair", "sector": "Roads", "budget": "10000",
                "start_date": self.programme.start_date, "end_date": self.programme.end_date, **overrides}
        return PwpSpd.objects.get(pk=execute(self.paa, "capture_spd", data)["id"])

    def test_an_unapproved_subproject_can_be_edited_and_goes_back_to_paa(self):
        spd = self.capture_only()
        execute(self.paa, "paa_spd", {"id": spd.pk, "decision": "APPROVED"})
        self.programme.operating_locations.set([self.location.parent])
        execute(self.paa, "update_spd", {"id": spd.pk, "name": "Road and drain", "budget": "20000",
                                         "location_id": self.location.parent_id})
        spd.refresh_from_db()
        self.assertEqual((spd.name, spd.budget, spd.location_id, spd.status, spd.paa_approved_by_id),
                         ("Road and drain", 20000, self.location.parent_id, "IN_REVIEW", None))
        detail = self.graphql('query($id: UUID!) { pwpSpd(spdId: $id) }', id=str(spd.pk))["pwpSpd"]
        self.assertTrue(detail["editable"] and detail["deletable"])

    def test_an_approved_subproject_can_be_neither_edited_nor_deleted(self):
        spd = self.spd()
        with self.assertRaisesMessage(ValidationError, "cannot be edited"):
            execute(self.paa, "update_spd", {"id": spd.pk, "name": "Other"})
        with self.assertRaisesMessage(ValidationError, "cannot be deleted"):
            execute(self.paa, "delete_spd", {"id": spd.pk})
        detail = self.graphql('query($id: UUID!) { pwpSpd(spdId: $id) }', id=str(spd.pk))["pwpSpd"]
        self.assertFalse(detail["editable"] or detail["deletable"])

    def test_an_unapproved_subproject_can_be_deleted_and_its_history_stays(self):
        from public_works_programs.workflow_models import PwpWorkflowEvent
        spd = self.capture_only()
        execute(self.paa, "paa_spd", {"id": spd.pk, "decision": "RETURNED", "comment": "Wrong village"})
        execute(self.paa, "delete_spd", {"id": spd.pk})
        self.assertFalse(PwpSpd.objects.filter(pk=spd.pk).exists())
        self.assertTrue(PwpWorkflowEvent.objects.filter(object_id=spd.pk, action="delete_spd").exists())


class SubprojectMenuMigrationTest(TestCase):
    def test_menu_follows_the_flow_and_reverses(self):
        import importlib
        migration = importlib.import_module("public_works_programs.migrations.0013_subprojects_menu_flow")
        config = {"menus": [{"id": "PublicWorksMainMenu", "submenus": [
            {"id": "socialProtection.benefitPlans", "name": "Programs", "position": 0.5},
            {"id": "publicWorksPrograms.programmeLocations", "name": "Programme locations", "position": 0.75},
            {"position": 1, "id": "publicWorksPrograms.projects"},
            {"position": 3, "id": "publicWorksPrograms.projectActivities"},
            {"position": 4, "id": "publicWorksPrograms.activityTypes"},
            {"position": 5, "id": "publicWorksPrograms.workAttendances"},
            {"id": "publicWorksPrograms.workspace", "position": 7},
            {"id": "publicWorksPrograms.settings", "position": 8}]}, {"id": "Other", "submenus": []}]}
        forward = migration.forwards(config)
        ids = [entry["id"] for entry in forward["menus"][0]["submenus"]]
        self.assertEqual(ids, ["socialProtection.benefitPlans", "publicWorksPrograms.programmeLocations",
                               "publicWorksPrograms.subprojects", "publicWorksPrograms.workspace",
                               "publicWorksPrograms.settings"])
        self.assertEqual(migration.forwards(forward), forward)
        self.assertEqual(forward["menus"][1], config["menus"][1])
        back = migration.backwards(forward)
        self.assertEqual(sorted(map(json_key, back["menus"][0]["submenus"])),
                         sorted(map(json_key, config["menus"][0]["submenus"])))


def json_key(entry):
    import json
    return json.dumps(entry, sort_keys=True)
