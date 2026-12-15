from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import close_old_connections, connection, connections, transaction
from django.test import Client, TestCase, TransactionTestCase, skipUnlessDBFeature

from .layoffs.services import create_layoff
from .models import Layoff, Lot


URL = '/api/layoffs/'
DAY = '2026-11-27'
NOW = datetime(2026, 11, 27, 14)


class LayoffApiTests(TestCase):
    def setUp(self):
        clock = patch('django.utils.timezone.now', return_value=NOW)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.lot = Lot.objects.create(name='Lot 9', polygon_coords=[])
        self.manager = get_user_model().objects.create_user(username='layoff-manager')
        self.viewer = get_user_model().objects.create_user(username='layoff-viewer', is_staff=True)
        self.permission = Permission.objects.get(
            content_type__app_label='tracker', content_type__model='layoff',
            codename='manage_layoffs',
        )
        self.manager.user_permissions.add(self.permission)
        self.client.force_login(self.manager)

    def create(self, **changes):
        payload = {'lot_id': self.lot.pk, 'business_date': DAY, 'all_day': True}
        payload.update(changes)
        return self.client.post(URL, payload, content_type='application/json')

    def test_save_is_shared_and_viewers_cannot_write(self):
        self.assertEqual(Client().get(URL).status_code, 401)
        response = self.create()
        self.assertEqual(response.status_code, 201, response.content)
        record = response.json()['layoff']
        self.assertEqual(record['starts_at'], '2026-11-27T14:00:00')
        self.assertEqual(record['ends_at'], '2026-11-28T00:00:00')

        viewer = Client()
        viewer.force_login(self.viewer)
        snapshot = viewer.get(URL)
        self.assertEqual(snapshot.status_code, 200)
        self.assertEqual(snapshot.json()['layoffs'], [record])
        self.assertFalse(snapshot.json()['can_manage_layoffs'])
        self.assertIn('private', snapshot['Cache-Control'])
        self.assertIn('no-store', snapshot['Cache-Control'])
        for route in [URL, f"{URL}{record['id']}/cancel/", f"{URL}{record['id']}/replace/"]:
            with self.subTest(route=route):
                denied = viewer.post(route, {}, content_type='application/json')
                self.assertEqual(denied.status_code, 403)
                self.assertEqual(denied.json()['message'], 'You lack permissions to alter lots.')
        self.assertEqual(Layoff.objects.get().created_by_id, self.manager.pk)

    def test_csrf_is_required_for_writes(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.manager)
        token = client.get(URL).cookies['csrftoken'].value
        payload = {'lot_id': self.lot.pk, 'business_date': DAY, 'all_day': True}
        response = client.post(URL, payload, content_type='application/json')
        self.assertEqual(response.status_code, 403)
        response = client.post(
            URL, payload, content_type='application/json', HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(response.status_code, 201, response.content)

    def test_replacement_preserves_elapsed_window_and_rejects_stale_edits(self):
        response = self.create(all_day=False, end='16:00')
        self.assertEqual(response.status_code, 201, response.content)
        original = response.json()['layoff']
        self.clock.return_value = datetime(2026, 11, 27, 14, 30)
        path = f"{URL}{original['id']}/replace/"
        payload = {'business_date': DAY, 'all_day': True, 'version': original['version']}
        result = self.client.post(path, payload, content_type='application/json')
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json()['layoff']['replaces_id'], original['id'])
        old = Layoff.objects.get(pk=original['id'])
        self.assertEqual(old.cancelled_at, self.clock.return_value)
        self.assertEqual(old.ends_at, datetime(2026, 11, 27, 16))
        stale = self.client.post(path, payload, content_type='application/json')
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(Layoff.objects.count(), 2)

    def test_midnight_expires_schedule_and_rejects_stale_day(self):
        self.assertEqual(self.create().status_code, 201)
        self.clock.return_value = datetime(2026, 11, 28)
        self.assertEqual(self.client.get(URL).json()['layoffs'], [])
        historic = self.client.get(URL, {'date': DAY}).json()['layoffs']
        self.assertEqual(historic[0]['state'], 'ended')
        self.assertEqual(self.create().status_code, 400)
        self.assertEqual(Layoff.objects.count(), 1)

    def test_revoked_permission_is_rechecked_and_invalid_dates_are_rejected(self):
        self.manager.user_permissions.remove(self.permission)
        self.assertFalse(self.client.get(URL).json()['can_manage_layoffs'])
        self.assertEqual(self.create().status_code, 403)
        for value in ['20261127', '9999-12-31', 'invalid']:
            with self.subTest(value=value):
                self.assertEqual(self.client.get(URL, {'date': value}).status_code, 400)


class LayoffConcurrencyTests(TransactionTestCase):
    @skipUnlessDBFeature('has_select_for_update')
    def test_simultaneous_overlapping_creates_save_only_one_record(self):
        lot = Lot.objects.create(name='Lot 9', polygon_coords=[])
        manager = get_user_model().objects.create_user(username='concurrent-manager')
        manager.user_permissions.add(Permission.objects.get(
            content_type__app_label='tracker', content_type__model='layoff',
            codename='manage_layoffs',
        ))
        start = Barrier(3, timeout=10)

        def write():
            close_old_connections()
            try:
                # Bound lock waits so a regression cannot hang the suite.
                with transaction.atomic(), connection.cursor() as cursor:
                    if connection.vendor == 'postgresql':
                        cursor.execute("SET LOCAL lock_timeout = '5s'")
                    actor = get_user_model().objects.get(pk=manager.pk)
                    start.wait()
                    try:
                        create_layoff(actor=actor, payload={
                            'lot_id': lot.pk, 'business_date': DAY, 'all_day': True,
                        })
                    except ValidationError as exc:
                        return exc.message_dict['start'][0]
                    return 'saved'
            finally:
                connections.close_all()

        with patch('django.utils.timezone.now', return_value=NOW):
            with ThreadPoolExecutor(max_workers=2) as pool:
                with transaction.atomic():
                    Lot.objects.select_for_update().get(pk=lot.pk)
                    attempts = [pool.submit(write) for _ in range(2)]
                    start.wait()
                results = [attempt.result(timeout=15) for attempt in attempts]

        self.assertCountEqual(results, ['saved', 'This lot already has an overlapping layoff.'])
        self.assertEqual(Layoff.objects.filter(lot=lot).count(), 1)
