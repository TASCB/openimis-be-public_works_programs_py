import datetime

from django.test import TestCase

from public_works_programs.dates import local_today
from public_works_programs.models import WorkAttendance, WorkAttendanceStatus
from public_works_programs.services import WorkAttendanceService
from public_works_programs.tests.test_helpers import (
    create_in_progress_project,
    enroll_worker,
    get_admin_user,
)
from social_protection.models import ProjectStatus


class WorkAttendanceServiceTest(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user = get_admin_user()
        cls.service = WorkAttendanceService(cls.user)
        cls.project = create_in_progress_project(cls.user.username)
        cls.worker = enroll_worker(cls.project, cls.user.username)
        cls.yesterday = local_today() - datetime.timedelta(days=1)

    def _payload(self, **override):
        return {
            'project_id': self.project.id,
            'beneficiary_id': self.worker.id,
            'work_date': self.yesterday,
            'status': WorkAttendanceStatus.PRESENT,
            'hours_worked': 8,
            **override,
        }

    def test_create(self):
        result = self.service.create(self._payload())
        self.assertTrue(result['success'], result)
        attendance = WorkAttendance.objects.get(id=result['data']['id'])
        self.assertEqual(attendance.work_date, self.yesterday)
        self.assertEqual(attendance.status, WorkAttendanceStatus.PRESENT)

    def test_create_duplicate_day_rejected(self):
        self.assertTrue(self.service.create(self._payload())['success'])
        result = self.service.create(self._payload())
        self.assertFalse(result['success'])
        self.assertIn('is already recorded', result['detail'])

    def test_create_after_soft_delete_allowed(self):
        first = self.service.create(self._payload())
        self.assertTrue(self.service.delete({'id': first['data']['id']})['success'])
        self.assertTrue(self.service.create(self._payload())['success'])

    def test_create_future_date_rejected(self):
        result = self.service.create(self._payload(work_date=local_today() + datetime.timedelta(days=1)))
        self.assertFalse(result['success'])
        self.assertIn('cannot be in the future', result['detail'])

    def test_create_worker_not_enrolled_rejected(self):
        outsider = enroll_worker(self.project, self.user.username, enroll=False)
        result = self.service.create(self._payload(beneficiary_id=outsider.id))
        self.assertFalse(result['success'])
        self.assertIn('not an active worker enrolled', result['detail'])

    def test_create_project_not_in_progress_rejected(self):
        project = create_in_progress_project(self.user.username, name="PWP Preparation Project")
        project.status = ProjectStatus.PREPARATION
        project.save(username=self.user.username)
        worker = enroll_worker(project, self.user.username)
        result = self.service.create(self._payload(project_id=project.id, beneficiary_id=worker.id))
        self.assertFalse(result['success'])
        self.assertIn('status PREPARATION', result['detail'])

    def test_create_hours_out_of_range_rejected(self):
        result = self.service.create(self._payload(hours_worked=25))
        self.assertFalse(result['success'])
        self.assertIn('between 0 and 24', result['detail'])

    def test_update(self):
        created = self.service.create(self._payload())
        result = self.service.update({
            'id': created['data']['id'],
            'status': WorkAttendanceStatus.ABSENT,
            'hours_worked': 0,
        })
        self.assertTrue(result['success'], result)
        attendance = WorkAttendance.objects.get(id=created['data']['id'])
        self.assertEqual(attendance.status, WorkAttendanceStatus.ABSENT)
        self.assertEqual(attendance.work_date, self.yesterday)

    def test_update_onto_existing_day_rejected(self):
        day_before = self.yesterday - datetime.timedelta(days=1)
        self.assertTrue(self.service.create(self._payload())['success'])
        other = self.service.create(self._payload(work_date=day_before))
        result = self.service.update({'id': other['data']['id'], 'work_date': self.yesterday})
        self.assertFalse(result['success'])
        self.assertIn('is already recorded', result['detail'])

    def test_delete_is_soft(self):
        created = self.service.create(self._payload())
        self.assertTrue(self.service.delete({'id': created['data']['id']})['success'])
        self.assertTrue(WorkAttendance.objects.get(id=created['data']['id']).is_deleted)
