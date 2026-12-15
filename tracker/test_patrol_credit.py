from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase as DatabaseTestCase

from .layoffs.credit import credited_status, eligible_intervals, eligible_seconds
from .models import Layoff, Lot, PatrolEntry, Vehicle


def clock(hour, minute=0):
    return datetime(2026, 12, 14, hour, minute)


class PatrolCreditTests(TestCase):
    def test_user_example_credits_only_before_the_layoff(self):
        segments = eligible_intervals(clock(9, 50), clock(10, 20), [(clock(10), clock(11))])
        self.assertEqual(segments, [(clock(9, 50), clock(10))])
        self.assertEqual(eligible_seconds(segments), 600)
        self.assertEqual(
            credited_status(600, completion_seconds=900, verification_seconds=15),
            'partial',
        )

    def test_overlapping_exclusions_count_once_and_leave_separate_segments(self):
        segments = eligible_intervals(clock(9), clock(12), [
            (clock(10, 30), clock(11)),
            (clock(10), clock(10, 45)),
            (clock(10, 15), clock(10, 20)),
        ])
        self.assertEqual(segments, [(clock(9), clock(10)), (clock(11), clock(12))])
        self.assertEqual(eligible_seconds(segments), 7200)

    def test_cancellation_ends_exclusion_and_allows_credit_afterwards(self):
        segments = eligible_intervals(clock(10), clock(11), [(clock(9), clock(10, 30))])
        self.assertEqual(segments, [(clock(10, 30), clock(11))])
        self.assertEqual(eligible_seconds(segments), 1800)

    def test_adjacent_and_zero_duration_exclusions_do_not_reduce_credit(self):
        segments = eligible_intervals(clock(10), clock(11), [
            (clock(9), clock(10)), (clock(10, 30), clock(10, 30)), (clock(11), clock(12)),
        ])
        self.assertEqual(segments, [(clock(10), clock(11))])

    def test_fully_excluded_or_empty_visit_earns_no_credit(self):
        excluded = eligible_intervals(clock(10), clock(11), [(clock(9), clock(12))])
        self.assertEqual(excluded, [])
        self.assertEqual(eligible_intervals(clock(10), clock(10), []), [])
        self.assertIsNone(credited_status(0, completion_seconds=60, verification_seconds=15))

    def test_thresholds_include_exact_boundary_and_preserve_short_lot_rule(self):
        for seconds, expected in [(14.99, None), (15, 'partial'), (60, 'completed')]:
            with self.subTest(seconds=seconds):
                actual = credited_status(seconds, completion_seconds=60, verification_seconds=15)
                self.assertEqual(actual, expected)
        self.assertEqual(
            credited_status(10, completion_seconds=10, verification_seconds=15),
            'completed',
        )

    def test_credit_resumes_in_visit_continuing_past_midnight(self):
        midnight = clock(0) + timedelta(days=1)
        segments = eligible_intervals(clock(23, 50), midnight + timedelta(minutes=15), [
            (clock(20), midnight),
        ])
        self.assertEqual(eligible_seconds(segments), 900)


class PatrolCreditReportTests(DatabaseTestCase):
    def setUp(self):
        self.lot = Lot.objects.create(name='Lot 40', polygon_coords=[])
        self.vehicle = Vehicle.objects.create(vehicle_id='CREDIT-TEST')
        self.client.force_login(get_user_model().objects.create_user(username='credit-reviewer'))

    def record(self, start, end, *, vehicle=None, shift_name='Morning'):
        return PatrolEntry.objects.create(
            lot=self.lot, vehicle=vehicle or self.vehicle, enter_time=start, exit_time=end,
            duration_seconds=int((end - start).total_seconds()),
            shift_name=shift_name, shift_date=start.date(), status='completed',
        )

    def create_layoff(self, start, end, **kwargs):
        with patch('django.utils.timezone.now', return_value=start):
            return Layoff.objects.create(lot=self.lot, starts_at=start, ends_at=end, **kwargs)

    def get(self, now, route):
        with patch('django.utils.timezone.now', return_value=now):
            response = self.client.get(route)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_lot_and_vehicle_reports_agree_and_preserve_original_visit(self):
        visit = self.record(clock(8, 50), clock(9, 20))
        self.create_layoff(clock(9), clock(10))
        now = clock(10, 10)
        lot = self.get(now, '/api/completed_patrols/')['current_shift'][self.lot.name]
        vehicle = self.get(now, '/api/vehicle_summary/')[0]
        self.assertEqual((lot['total_seconds'], lot['status'], lot['daily_runs']), (600, 'partial', 0))
        self.assertEqual((vehicle['time_str'], vehicle['completed_lots']), ('10:00', 0))
        self.assertEqual(lot['entries'], [{'in': '08:50', 'out': '09:20'}])
        visit.refresh_from_db()
        self.assertEqual((visit.duration_seconds, visit.status), (1800, 'completed'))

    def test_finalized_visits_keep_existing_credit_when_unaffected(self):
        self.record(clock(8), clock(8, 20))
        self.create_layoff(clock(9), clock(10))
        now = clock(10, 10)
        lot = self.get(now, '/api/completed_patrols/')['current_shift'][self.lot.name]
        vehicle = self.get(now, '/api/vehicle_summary/')[0]
        self.assertEqual((lot['total_seconds'], lot['status'], lot['daily_runs']), (1200, 'completed', 1))
        self.assertEqual((vehicle['time_str'], vehicle['completed_lots']), ('20:00', 1))

    def test_overlapping_completed_visits_count_as_one_daily_lot_run(self):
        other_vehicle = Vehicle.objects.create(vehicle_id='CREDIT-OTHER')
        self.record(clock(9), clock(9, 20))
        self.record(clock(9, 5), clock(9, 25), vehicle=other_vehicle)

        now = clock(10)
        lot = self.get(now, '/api/completed_patrols/')['current_shift'][self.lot.name]
        self.assertEqual((lot['daily_runs'], lot['total_seconds']), (1, 1500))
        self.assertEqual(lot['entries'], [
            {'in': '09:00', 'out': '09:20'},
            {'in': '09:05', 'out': '09:25'},
        ])
        vehicles = self.get(now, '/api/vehicle_summary/')
        self.assertEqual(
            {vehicle['vehicle_id']: (vehicle['completed_lots'], vehicle['time_str']) for vehicle in vehicles},
            {self.vehicle.pk: (1, '20:00'), other_vehicle.pk: (1, '20:00')},
        )

        self.record(clock(9, 25), clock(9, 45))
        lot = self.get(now, '/api/completed_patrols/')['current_shift'][self.lot.name]
        self.assertEqual(lot['daily_runs'], 2)

    def test_overlapping_daily_run_counts_once_across_shift_change(self):
        second_vehicle = Vehicle.objects.create(vehicle_id='CREDIT-SECOND')
        third_vehicle = Vehicle.objects.create(vehicle_id='CREDIT-THIRD')
        self.record(clock(9, 45), clock(10, 8))
        self.record(clock(9, 48), clock(10, 3), vehicle=second_vehicle)
        self.record(clock(10, 5), clock(10, 25), vehicle=third_vehicle, shift_name='Afternoon')

        now = clock(10, 55)
        lot = self.get(now, '/api/completed_patrols/')['current_shift'][self.lot.name]
        self.assertEqual((lot['daily_runs'], lot['total_seconds']), (1, 1200))
        vehicles = self.get(now, '/api/vehicle_summary/')
        self.assertEqual([
            (vehicle['vehicle_id'], vehicle['completed_lots'], vehicle['time_str']) for vehicle in vehicles
        ], [(third_vehicle.pk, 1, '20:00')])

    def test_shift_details_list_recent_visits_only_for_signed_in_users(self):
        self.record(clock(8), clock(8, 20))
        self.record(clock(8, 25), clock(8, 42))
        self.record(clock(8, 50), clock(9, 10))
        self.record(clock(9, 20), clock(9, 42))
        self.create_layoff(clock(9, 5), clock(9, 15))

        def summary():
            return self.get(clock(10), '/api/vehicle_summary/')[0]

        details = summary()
        self.assertEqual(details['patrol_seconds'], 4440)
        self.assertEqual(details['recent_visits'], [
            {'lot': self.lot.name, 'seconds': 1320},
            {'lot': self.lot.name, 'seconds': 900},
            {'lot': self.lot.name, 'seconds': 1020},
        ])

        self.client.logout()
        public_summary = summary()
        self.assertEqual(public_summary['time_str'], details['time_str'])
        self.assertNotIn('patrol_seconds', public_summary)
        self.assertNotIn('recent_visits', public_summary)

    def test_fully_excluded_visit_remains_in_history_without_credit(self):
        self.record(clock(9, 10), clock(9, 30))
        self.create_layoff(clock(9), clock(10))
        lot = self.get(clock(10, 10), '/api/completed_patrols/')['current_shift'][self.lot.name]
        vehicle = self.get(clock(10, 10), '/api/vehicle_summary/')[0]
        self.assertEqual((lot['total_seconds'], lot['status'], lot['daily_runs']), (0, 'pending', 0))
        self.assertEqual((vehicle['time_str'], vehicle['completed_lots']), ('00:00', 0))
        self.assertEqual(vehicle['recent_visits'], [])
        self.assertEqual(lot['entries'], [{'in': '09:10', 'out': '09:30'}])

    def test_live_timers_stop_during_layoff_and_resume_after_cancellation(self):
        self.vehicle.current_lot = self.lot
        self.vehicle.lot_entry_time = clock(8, 50)
        self.vehicle.save()
        self.create_layoff(clock(9), clock(10), cancelled_at=clock(9, 20))
        for now, seconds, limit in [
            (clock(9) - timedelta(seconds=2), 598, 2),
            (clock(9, 15), 600, 0),
            (clock(9, 30), 1200, None),
        ]:
            with self.subTest(now=now):
                vehicle = self.get(now, '/api/vehicles/')[0]
                lot = self.get(now, '/api/completed_patrols/')['current_shift'][self.lot.name]
                self.assertEqual((vehicle['credit_seconds'], vehicle['credit_advances_for']), (seconds, limit))
                self.assertEqual((lot['total_seconds'], lot['credit_advances_for']), (seconds, limit))

    def test_food_stop_count_remains_available_after_panel_removal(self):
        self.lot = Lot.objects.create(name='CFA', polygon_coords=[], is_static_icon=True)
        visit = self.record(clock(8), clock(8, 3))
        report = self.get(clock(9), '/api/completed_patrols/')
        self.assertEqual(report['food_stop_count'], 1)
        self.assertTrue(PatrolEntry.objects.filter(pk=visit.pk).exists())
