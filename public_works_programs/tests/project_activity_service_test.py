import datetime

from django.test import TestCase

from public_works_programs.dates import local_today
from public_works_programs.models import ProjectActivity, ProjectActivityStatus, WorkAttendanceStatus
from public_works_programs.services import (
    ActivityTypeService,
    ProjectActivityService,
    WorkAttendanceService,
)
from public_works_programs.tests.test_helpers import (
    create_in_progress_project,
    enroll_worker,
    get_admin_user,
)
from social_protection.models import Activity, ProjectStatus


class ProjectActivityServiceTest(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user = get_admin_user()
        cls.service = ProjectActivityService(cls.user)
        cls.project = create_in_progress_project(cls.user.username)
        cls.worker = enroll_worker(cls.project, cls.user.username)
        cls.yesterday = local_today() - datetime.timedelta(days=1)

    def _payload(self, **override):
        return {
            'project_id': self.project.id,
            'name': 'Clear drainage km 0-3',
            'start_date': self.yesterday - datetime.timedelta(days=10),
            'end_date': self.yesterday + datetime.timedelta(days=30),
            'status': ProjectActivityStatus.IN_PROGRESS,
            **override,
        }

    def _create(self, **override):
        result = self.service.create(self._payload(**override))
        self.assertTrue(result['success'], result)
        return ProjectActivity.objects.get(id=result['data']['id'])

    def _attend(self, activity, **override):
        return WorkAttendanceService(self.user).create({
            'project_id': self.project.id,
            'beneficiary_id': self.worker.id,
            'activity_id': activity.id,
            'work_date': self.yesterday,
            'status': WorkAttendanceStatus.PRESENT,
            **override,
        })

    def test_create(self):
        activity = self._create(name='  Clear drainage km 0-3  ')
        self.assertEqual(activity.name, 'Clear drainage km 0-3')
        self.assertEqual(activity.project_id, self.project.id)
        self.assertEqual(activity.status, ProjectActivityStatus.IN_PROGRESS)

    def test_create_duplicate_name_in_project_rejected(self):
        self._create()
        result = self.service.create(self._payload(name='CLEAR DRAINAGE KM 0-3'))
        self.assertFalse(result['success'])
        self.assertIn('already has an activity named', result['detail'])

    def test_create_same_name_after_delete_allowed(self):
        activity = self._create()
        self.assertTrue(self.service.delete({'id': activity.id})['success'])
        self._create()

    def test_end_before_start_rejected(self):
        result = self.service.create(self._payload(
            start_date=datetime.date(2026, 5, 2), end_date=datetime.date(2026, 5, 1),
        ))
        self.assertFalse(result['success'])
        self.assertIn('End date cannot be before start date', result['detail'])

    def test_location_outside_project_rejected(self):
        # the project sits in a test village; its parent ward is outside (above) it
        result = self.service.create(self._payload(location_id=self.project.location.parent_id))
        self.assertFalse(result['success'])
        self.assertIn('activity location', result['detail'])

    def test_location_equal_to_project_location_allowed(self):
        activity = self._create(location_id=self.project.location_id)
        self.assertEqual(activity.location_id, self.project.location_id)

    def test_completed_project_rejected(self):
        project = create_in_progress_project(self.user.username, name="PWP Completed Project")
        project.status = ProjectStatus.COMPLETED
        project.save(username=self.user.username)
        result = self.service.create(self._payload(project_id=project.id))
        self.assertFalse(result['success'])
        self.assertIn('status COMPLETED', result['detail'])

    def test_update_keeps_project(self):
        activity = self._create()
        other = create_in_progress_project(self.user.username, name="PWP Other Project")
        result = self.service.update({
            'id': activity.id, 'project_id': other.id, 'status': ProjectActivityStatus.COMPLETED,
        })
        self.assertTrue(result['success'], result)
        activity.refresh_from_db()
        self.assertEqual(activity.project_id, self.project.id)
        self.assertEqual(activity.status, ProjectActivityStatus.COMPLETED)

    def test_attendance_linked_to_activity(self):
        activity = self._create()
        result = self._attend(activity)
        self.assertTrue(result['success'], result)
        self.assertEqual(activity.work_attendances.filter(is_deleted=False).count(), 1)

    def test_attendance_activity_of_other_project_rejected(self):
        other = create_in_progress_project(self.user.username, name="PWP Other Project")
        foreign = self._create(project_id=other.id)
        result = self._attend(foreign)
        self.assertFalse(result['success'])
        self.assertIn('does not belong to this project', result['detail'])

    def test_attendance_outside_activity_dates_rejected(self):
        activity = self._create(start_date=self.yesterday + datetime.timedelta(days=1), end_date=None)
        result = self._attend(activity)
        self.assertFalse(result['success'])
        self.assertIn('outside the dates of activity', result['detail'])

    def test_attendance_on_cancelled_activity_rejected(self):
        activity = self._create(status=ProjectActivityStatus.CANCELLED)
        result = self._attend(activity)
        self.assertFalse(result['success'])
        self.assertIn('cancelled activity', result['detail'])

    def test_attendance_activity_can_be_unlinked(self):
        activity = self._create()
        attendance_id = self._attend(activity)['data']['id']
        result = WorkAttendanceService(self.user).update({'id': attendance_id, 'activity_id': None})
        self.assertTrue(result['success'], result)
        self.assertEqual(activity.work_attendances.filter(is_deleted=False).count(), 0)

    def test_delete_with_attendance_rejected(self):
        activity = self._create()
        self.assertTrue(self._attend(activity)['success'])
        result = self.service.delete({'id': activity.id})
        self.assertFalse(result['success'])
        self.assertIn('attendance record(s) are linked', result['detail'])


class ActivityTypeServiceTest(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.user = get_admin_user()
        cls.service = ActivityTypeService(cls.user)

    def _create(self, name):
        result = self.service.create({'name': name})
        self.assertTrue(result['success'], result)
        return Activity.objects.get(id=result['data']['id'])

    def test_create_and_rename(self):
        activity_type = self._create(' Road rehabilitation ')
        self.assertEqual(activity_type.name, 'Road rehabilitation')
        result = self.service.update({'id': activity_type.id, 'name': 'Feeder road rehabilitation'})
        self.assertTrue(result['success'], result)
        activity_type.refresh_from_db()
        self.assertEqual(activity_type.name, 'Feeder road rehabilitation')

    def test_duplicate_name_rejected(self):
        self._create('Tree planting')
        result = self.service.create({'name': 'tree planting'})
        self.assertFalse(result['success'])
        self.assertIn('already exists', result['detail'])

    def test_delete_unused(self):
        activity_type = self._create('Water harvesting')
        self.assertTrue(self.service.delete({'id': activity_type.id})['success'])
        self.assertTrue(Activity.objects.get(id=activity_type.id).is_deleted)

    def test_deleted_name_points_to_restore(self):
        activity_type = self._create('Gully control')
        self.assertTrue(self.service.delete({'id': activity_type.id})['success'])
        result = self.service.create({'name': 'gully control'})
        self.assertFalse(result['success'])
        self.assertIn('restore it instead', result['detail'])

    def test_restore(self):
        activity_type = self._create('Terrace building')
        self.assertTrue(self.service.delete({'id': activity_type.id})['success'])
        result = self.service.restore({'id': activity_type.id})
        self.assertTrue(result['success'], result)
        activity_type.refresh_from_db()
        self.assertFalse(activity_type.is_deleted)
        self.assertEqual(activity_type.name, 'Terrace building')

    def test_restore_not_deleted_rejected(self):
        activity_type = self._create('Fish ponds')
        result = self.service.restore({'id': activity_type.id})
        self.assertFalse(result['success'])
        self.assertIn('is not deleted', result['detail'])

    def test_delete_in_use_rejected(self):
        # create_project classifies the project with the "Community Outreach" type
        project = create_in_progress_project(self.user.username, name="PWP Type In Use")
        result = self.service.delete({'id': project.activity_id})
        self.assertFalse(result['success'])
        self.assertIn('used by 1 project(s)', result['detail'])
