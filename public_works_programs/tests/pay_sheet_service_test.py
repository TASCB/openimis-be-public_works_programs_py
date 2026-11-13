import datetime
from decimal import Decimal

from django.test import TestCase

from public_works_programs.dates import local_today
from public_works_programs.models import PaySheet, PaySheetLine, PaySheetStatus, WorkAttendanceStatus
from public_works_programs.pay_sheets import PaySheetService
from public_works_programs.services import WorkAttendanceService
from public_works_programs.tests.test_helpers import (
    create_in_progress_project,
    create_user,
    enroll_worker,
    get_admin_user,
)


class PaySheetServiceTest(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.maker = get_admin_user()
        cls.checker = create_user('pwpchecker')
        cls.service = PaySheetService(cls.maker)
        cls.today = local_today()
        cls.start = cls.today - datetime.timedelta(days=13)
        cls.end = cls.today - datetime.timedelta(days=1)

    def setUp(self):
        self.project = create_in_progress_project(self.maker.username, name=f"PWP Pay {self._testMethodName}"[:50])
        self.project.working_days = 10
        self.project.save(username=self.maker.username)
        self.worker = enroll_worker(self.project, self.maker.username)

    def _attend(self, days_ago, worker=None, status=WorkAttendanceStatus.PRESENT, hours=None):
        result = WorkAttendanceService(self.maker).create({
            'project_id': self.project.id,
            'beneficiary_id': (worker or self.worker).id,
            'work_date': self.today - datetime.timedelta(days=days_ago),
            'status': status,
            'hours_worked': hours,
        })
        self.assertTrue(result['success'], result)
        return result['data']['id']

    def _prepare(self, start=None, end=None, rate=5000, **kwargs):
        return self.service.prepare(self.project.id, start or self.start, end or self.end, rate, **kwargs)

    def _sheet(self, result):
        self.assertTrue(result['success'], result)
        return PaySheet.objects.get(id=result['data']['id'])

    def _submitted(self):
        sheet = self._sheet(self._prepare())
        self.assertTrue(self.service.submit(sheet.id)['success'])
        return sheet

    # --- calculation

    def test_only_present_days_are_paid(self):
        self._attend(1)
        self._attend(2)
        self._attend(3, status=WorkAttendanceStatus.ABSENT)
        self._attend(4, status=WorkAttendanceStatus.EXCUSED)
        sheet = self._sheet(self._prepare())
        line = PaySheetLine.objects.get(pay_sheet=sheet)
        self.assertEqual(line.days_worked, Decimal("2"))
        self.assertEqual(line.amount, Decimal("10000"))
        self.assertEqual((sheet.status, sheet.worker_count, sheet.total_days, sheet.total_amount),
                         (PaySheetStatus.DRAFT, 1, Decimal("2"), Decimal("10000")))

    def test_hours_prorate_a_day_but_never_exceed_it(self):
        self._attend(1, hours=4)    # half a day
        self._attend(2, hours=12)   # still one day
        line = PaySheetLine.objects.get(pay_sheet=self._sheet(self._prepare()))
        self.assertEqual(line.days_worked, Decimal("1.5"))
        self.assertEqual(line.amount, Decimal("7500"))

    def test_days_outside_the_period_are_ignored(self):
        self._attend(1)
        self._attend(20)
        line = PaySheetLine.objects.get(pay_sheet=self._sheet(self._prepare()))
        self.assertEqual(line.days_worked, Decimal("1"))

    def test_each_worker_gets_a_line(self):
        other = enroll_worker(self.project, self.maker.username)
        self._attend(1)
        self._attend(1, worker=other)
        self._attend(2, worker=other)
        sheet = self._sheet(self._prepare())
        self.assertEqual(sheet.worker_count, 2)
        self.assertEqual(sheet.total_amount, Decimal("15000"))

    def test_pay_stops_at_the_projects_working_days(self):
        self.project.working_days = 3
        self.project.save(username=self.maker.username)
        for days_ago in (10, 9):
            self._attend(days_ago)
        first = self._sheet(self._prepare(start=self.today - datetime.timedelta(days=10),
                                          end=self.today - datetime.timedelta(days=8)))
        self.assertEqual(first.total_days, Decimal("2"))
        for days_ago in (3, 2, 1):
            self._attend(days_ago)
        second = self._sheet(self._prepare(start=self.today - datetime.timedelta(days=5), end=self.end))
        line = PaySheetLine.objects.get(pay_sheet=second)
        self.assertEqual((line.days_worked, line.days_paid, line.amount), (Decimal("3"), Decimal("1"), Decimal("5000")))

    def test_nobody_present_rejected(self):
        self._attend(1, status=WorkAttendanceStatus.ABSENT)
        result = self._prepare()
        self.assertFalse(result['success'])
        self.assertIn('nothing to pay', result['detail'])
        self.assertFalse(PaySheet.objects.filter(project=self.project).exists())

    # --- periods

    def test_bad_periods_and_rates_rejected(self):
        self._attend(1)
        for kwargs, expected in [
            ({'start': self.end, 'end': self.start}, 'cannot end before it starts'),
            ({'end': self.today + datetime.timedelta(days=1)}, 'cannot end in the future'),
            ({'rate': 0}, 'more than zero'),
            ({'hours_per_day': 0}, 'between 0 and 24'),
        ]:
            result = self._prepare(**kwargs)
            self.assertFalse(result['success'], kwargs)
            self.assertIn(expected, result['detail'])

    def test_overlapping_period_rejected_until_the_first_is_rejected_or_deleted(self):
        self._attend(1)
        sheet = self._sheet(self._prepare())
        overlap = self._prepare(start=self.end, end=self.end)
        self.assertFalse(overlap['success'])
        self.assertIn('overlaps this period', overlap['detail'])
        self.assertTrue(self.service.delete(sheet.id)['success'])
        self._sheet(self._prepare(start=self.end, end=self.end))

    # --- approval

    def test_submit_recalculates(self):
        self._attend(1)
        sheet = self._sheet(self._prepare())
        self._attend(2)
        self.assertTrue(self.service.submit(sheet.id)['success'])
        sheet.refresh_from_db()
        self.assertEqual((sheet.status, sheet.total_days), (PaySheetStatus.SUBMITTED, Decimal("2")))
        self.assertIsNotNone(sheet.submitted_at)

    def test_recalculate_without_changes_succeeds(self):
        self._attend(1)
        sheet = self._sheet(self._prepare())
        self.assertTrue(self.service.recalculate(sheet.id)['success'])

    def test_maker_cannot_approve_own_sheet(self):
        self._attend(1)
        sheet = self._submitted()
        result = self.service.approve(sheet.id)
        self.assertFalse(result['success'])
        self.assertIn('someone other than the person who prepared it', result['detail'])

    def test_approve_then_mark_paid(self):
        self._attend(1)
        sheet = self._submitted()
        self.assertTrue(PaySheetService(self.checker).approve(sheet.id)['success'])
        sheet.refresh_from_db()
        self.assertEqual((sheet.status, sheet.approved_by_id), (PaySheetStatus.APPROVED, self.checker.id))

        self.assertIn('payment reference', self.service.mark_paid(sheet.id, ' ', self.today)['detail'])
        future = self.service.mark_paid(sheet.id, 'NMB-1', self.today + datetime.timedelta(days=1))
        self.assertIn('cannot be in the future', future['detail'])
        self.assertTrue(self.service.mark_paid(sheet.id, ' NMB-1 ', self.today)['success'])
        sheet.refresh_from_db()
        self.assertEqual((sheet.status, sheet.payment_reference, sheet.paid_at), (PaySheetStatus.PAID, 'NMB-1', self.today))

    def test_reject_needs_a_reason_and_frees_the_period(self):
        self._attend(1)
        sheet = self._submitted()
        checker = PaySheetService(self.checker)
        self.assertIn('Say why', checker.reject(sheet.id, '  ')['detail'])
        self.assertTrue(checker.reject(sheet.id, 'Rate is wrong')['success'])
        sheet.refresh_from_db()
        self.assertEqual((sheet.status, sheet.rejection_reason), (PaySheetStatus.REJECTED, 'Rate is wrong'))
        self._sheet(self._prepare(rate=6000))

    def test_steps_out_of_order_rejected(self):
        self._attend(1)
        sheet = self._sheet(self._prepare())
        checker = PaySheetService(self.checker)
        for result in (checker.approve(sheet.id), checker.reject(sheet.id, 'x'),
                       self.service.mark_paid(sheet.id, 'R', self.today)):
            self.assertFalse(result['success'])
            self.assertIn('status DRAFT', result['detail'])
        self.assertTrue(self.service.submit(sheet.id)['success'])
        for result in (self.service.submit(sheet.id), self.service.recalculate(sheet.id), self.service.delete(sheet.id)):
            self.assertFalse(result['success'])
            self.assertIn('status SUBMITTED', result['detail'])

    # --- attendance lock

    def test_attendance_is_locked_once_submitted(self):
        attendance_id = self._attend(1)
        draft = self._sheet(self._prepare())
        attendance = WorkAttendanceService(self.maker)
        # a draft locks nothing
        self.assertTrue(attendance.update({'id': attendance_id, 'hours_worked': 6})['success'])
        self.assertTrue(self.service.submit(draft.id)['success'])

        for result in (
            attendance.update({'id': attendance_id, 'status': WorkAttendanceStatus.ABSENT}),
            attendance.delete({'id': attendance_id}),
            attendance.create({'project_id': self.project.id, 'beneficiary_id': self.worker.id,
                               'work_date': self.today - datetime.timedelta(days=2),
                               'status': WorkAttendanceStatus.PRESENT}),
        ):
            self.assertFalse(result['success'])
            self.assertIn('is locked', result['detail'])

        # outside the period, and after a rejection, attendance is open again
        self.assertTrue(attendance.create({'project_id': self.project.id, 'beneficiary_id': self.worker.id,
                                           'work_date': self.today, 'status': WorkAttendanceStatus.PRESENT})['success'])
        self.assertTrue(PaySheetService(self.checker).reject(draft.id, 'Fix day 1')['success'])
        self.assertTrue(attendance.update({'id': attendance_id, 'status': WorkAttendanceStatus.ABSENT})['success'])
