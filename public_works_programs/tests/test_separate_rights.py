"""Subproject, CMC and LSP rights (215040-215046) are separate: viewing each list, capturing and editing a data sheet,
registering CMCs and registering LSPs. Kept in its own module: a second class in one module meets the "admin" user
that core's redis user cache kept from the first class's rolled-back setup."""
from types import SimpleNamespace
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.test import TestCase, override_settings

from core.models import User
from public_works_programs.schema import Query
from public_works_programs.tests import test_muster_days as days
from public_works_programs.workflow import execute


@override_settings(ROW_SECURITY=False)
class SeparateRightsTest(TestCase):
    """Viewing subprojects, CMCs and LSPs, capturing and editing a data sheet, and registering CMCs and LSPs are
    each their own right (215040-215046): holding one gives none of the others."""
    setUpTestData = days.MusterDayTest.__dict__["setUpTestData"]
    setUp = days.MusterDayTest.setUp
    prepare = days.MusterDayTest.prepare
    register = days.MusterDayTest.register
    person = days.MusterDayTest.person
    date = days.MusterDayTest.date

    def only(self, *rights):
        allowed = set(rights)
        return patch.object(User, "has_perms", lambda user, perms: set(perms) <= allowed)

    def denied(self, action, data=None):
        with self.assertRaises(PermissionDenied):
            execute(self.paa, action, data or {})

    def allowed(self, action, data=None):
        """Past the rights check: whatever fails now is the data, not the right."""
        try:
            execute(self.paa, action, data or {})
        except PermissionDenied:
            self.fail(f"{action} was refused for lack of a right")
        except Exception:  # noqa: BLE001 - incomplete data is expected here
            pass

    def query(self, name, **kwargs):
        info = SimpleNamespace(context=SimpleNamespace(user=self.paa))
        return getattr(Query(), f"resolve_{name}")(info, **kwargs)

    def test_capture_and_edit_are_separate(self):
        self.prepare()
        with self.only("215041"):
            self.allowed("capture_spd")
            self.denied("update_spd", {"id": str(self.spd.pk)})
            self.denied("resubmit_spd", {"id": str(self.spd.pk)})
            self.allowed("upload_spd_attachment")
        with self.only("215042"):
            self.denied("capture_spd")
            self.denied("delete_spd", {"id": str(self.spd.pk)})
            self.allowed("update_spd")
            self.allowed("upload_spd_attachment")
            # the editor opens the subproject they edit, without the right to browse the list
            self.assertEqual(self.query("pwp_spd", spd_id=self.spd.pk)["id"], str(self.spd.pk))
        with self.only("215006", "215001"):
            self.denied("capture_spd")
            self.denied("update_spd", {"id": str(self.spd.pk)})

    def test_subproject_list_needs_its_own_right(self):
        self.prepare()
        with self.only("215041"):
            listed = self.query("pwp_spds")
            self.assertEqual(listed["total_count"], 0)  # programmes for the capture page, but no subprojects
            self.assertTrue(listed["programmes"])
            with self.assertRaises(PermissionDenied):
                self.query("pwp_spd", spd_id=self.spd.pk)
        with self.only("215040"):
            self.assertEqual(self.query("pwp_spds")["total_count"], 1)
            spd = self.query("pwp_spd", spd_id=self.spd.pk)
            self.assertFalse(spd["editable"] or spd["deletable"])
            self.assertEqual((spd["cmc"], spd["lsps"]), (None, []))  # no CMC or LSP right: neither is shown
        with self.only("215001", "215006"):
            # the old view and capture rights no longer show subprojects (215001 still lists the reports' programmes)
            self.assertEqual(self.query("pwp_spds")["total_count"], 0)
            with self.assertRaises(PermissionDenied):
                self.query("pwp_spd", spd_id=self.spd.pk)
        with self.only("215006"):
            with self.assertRaises(PermissionDenied):
                self.query("pwp_spds")

    def test_cmc_and_lsp_rights_are_separate(self):
        self.prepare()
        with self.only("215044"):
            self.allowed("save_cmc")
            self.allowed("submit_cmc")
            # the committee is registered on the subproject's page, which opens for it
            self.assertEqual(self.query("pwp_spd", spd_id=self.spd.pk)["lsps"], [])
            self.denied("save_lsp")
            self.denied("assign_lsp")
            with self.assertRaises(PermissionDenied):
                self.query("pwp_cmcs")
        with self.only("215046"):
            self.denied("save_cmc")
            self.allowed("save_lsp")
            self.allowed("deactivate_lsp")
            self.query("pwp_lsps")  # registering searches the existing LSPs first
        with self.only("215043"):
            self.assertEqual(self.query("pwp_cmcs")["total_count"], 0)
            self.denied("save_cmc")
            with self.assertRaises(PermissionDenied):
                self.query("pwp_lsps")
        with self.only("215045"):
            self.query("pwp_lsps")
            self.denied("save_lsp")
            with self.assertRaises(PermissionDenied):
                self.query("pwp_cmcs")
        with self.only("215018", "215001"):
            self.denied("save_cmc")
            self.denied("save_lsp")
