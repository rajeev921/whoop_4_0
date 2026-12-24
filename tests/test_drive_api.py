"""Simulated failures only. These tests never use the Mac's Drive account."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import drive_api as api


REFUSED = b'{"error":{"details":[{"reason":"RATE_LIMIT_EXCEEDED"}]}}'
UPLOAD_URL = 'https://www.googleapis.com/upload/drive/v3/files?upload_id='


class DriveTransport(unittest.TestCase):
    def setUp(self):
        self.drive = api.Drive(Path('.'))
        self.drive._folders = {'Mac': {'id': 'parent'}, 'Pixel': {'id': 'phone'}}
        self.item = dict(id='one', name='safe.slv', parents=['parent'], ownedByMe=True,
                         mimeType=api.BINARY, shared=False, trashed=False, size='3',
                         sha256Checksum=hashlib.sha256(b'abc').hexdigest())

    def test_app_folder_readback_uses_checked_parent_and_rejects_collisions(self):
        self.drive._my_drive = 'rootID'
        folder = dict(self.item, id='native', name=api.PHONE_ROOTS[0], parents=['rootID'], mimeType=api.FOLDER)
        # The retired helpers left a second folder. Neither place nor number matters.
        older = dict(folder, id='older', name=api.PHONE_ROOTS[1], parents=['moved'])
        found = lambda *roots: patch.object(self.drive, '_read', return_value=dict(files=list(roots)))
        item = dict(self.item, name='a'*32+'.slp', parents=['native'])
        with patch.object(self.drive, '_read', return_value={'user': {'permissionId': 'example'}}):
            self.assertEqual(self.drive.owner_stamp(),
                             hashlib.sha256(b'straplab-owner-v1:example').hexdigest())
        with patch.object(self.drive, '_list', side_effect=[[], [], [item]]) as listing, \
                found(older, folder) as search:
            self.assertEqual(self.drive.files('Pixel'), [item])
            self.assertEqual([c.args[0] for c in listing.call_args_list], ['phone', 'older', 'native'])
            for part in (*api.PHONE_ROOTS, 'trashed=false', "'me' in owners"):
                self.assertIn(part, search.call_args.kwargs['q'])
        with patch.object(self.drive, '_list', side_effect=[[], [item], []]), found(folder, dict(folder, id='again')):
            self.assertEqual(self.drive.files('Pixel'), [item])
        with patch.object(self.drive, '_read', return_value=item) as read, \
                patch.object(self.drive, '_request', return_value=(b'abc', {})):
            self.assertEqual(self.drive.get('Pixel', item['name']), b'abc')
            read.return_value = dict(item, shared=True)
            with self.assertRaises(api.DriveError):
                self.drive.get('Pixel', item['name'])
        for result, roots in ([[item], [item]], [folder]), ([[], [item], [item]], [folder, older]):
            with patch.object(self.drive, '_list', side_effect=result), found(*roots), \
                    self.assertRaises(api.DriveError):
                self.drive.files('Pixel')
        for change in (dict(shared=True), dict(ownedByMe=False), dict(name='Other'), dict(mimeType=api.BINARY),
                       dict(parents=[]), dict(trashed=True)):
            with self.subTest(change=change), found(dict(folder, **change)), \
                    patch.object(self.drive, '_list', return_value=[]), self.assertRaises(api.DriveError):
                self.drive.files('Pixel')
            with patch.object(self.drive, '_read', return_value=dict(folder, **change)), \
                    self.assertRaises(api.DriveError):
                self.drive.check_phone_folder('native')
        with patch.object(self.drive, '_read', return_value=dict(files=[folder], nextPageToken='x')), \
                patch.object(self.drive, '_list', return_value=[]), self.assertRaises(api.DriveError):
            self.drive.files('Pixel')
        with patch.object(self.drive, '_read', return_value=folder):
            self.drive.check_phone_folder('native')
        with self.assertRaises(api.DriveError):
            self.drive.check_phone_folder(None)

    def test_only_exact_upload_endpoint(self):
        for uri in [
            'http://www.googleapis.com/upload/drive/v3/files?upload_id=f',
            'https://www.googleapis.com@other.invalid/upload/drive/v3/files?upload_id=f',
            'https://www.googleapis.com:443/upload/drive/v3/files?upload_id=f',
            'https://www.googleapis.com/upload/drive/v3/files?x=1',
            'https://www.googleapis.com/other?upload_id=f',
        ]:
            with self.subTest(uri=uri), self.assertRaises(api.DriveError):
                api._session(uri)

    def test_quota_reopens_session_after_fresh_immutable_preflight(self):
        for status in (403, 429):
            with self.subTest(status=status), \
                    patch.object(api.http.client, 'HTTPSConnection') as conn, \
                    patch.object(api.time, 'sleep') as sleep, \
                    patch.object(self.drive, '_list', return_value=[]) as listing, \
                    patch.object(self.drive, '_start_slot', side_effect=[
                        'https://www.googleapis.com/upload/drive/v3/files?upload_id=' + v
                        for v in ('old', 'fresh')]) as slot:
                limited, success = Mock(status=status), Mock(status=200)
                limited.getheader.return_value = '85'
                limited.read.return_value = b'{"error":{"details":[{"reason":"RATE_LIMIT_EXCEEDED"}]}}'
                success.read.return_value = json.dumps(self.item).encode()
                conn.return_value.getresponse.side_effect = [limited, success]
                self.drive.put('Mac', 'safe.slv', b'abc')
                self.assertEqual((listing.call_count, slot.call_count, sleep.call_count), (2, 2, 1))
                self.assertGreaterEqual(sleep.call_args.args[0], 85)
                calls = conn.return_value.request.call_args_list
                self.assertEqual([x.args[1].split('=')[-1] for x in calls], ['old', 'fresh'])
                for call in calls:
                    self.assertEqual(call.kwargs['body'], b'abc')
                    self.assertNotIn('Authorization', call.kwargs['headers'])

    def test_preflight_after_limit_can_only_accept_matching_bytes(self):
        for collision in (False, True):
            existing = dict(self.item, sha256Checksum='0'*64) if collision else self.item
            with self.subTest(collision=collision), patch.object(api.time, 'sleep'), \
                    patch.object(self.drive, '_list', side_effect=[[], [existing]]), \
                    patch.object(self.drive, '_start_slot', return_value=
                                 'https://www.googleapis.com/upload/drive/v3/files?upload_id=old'), \
                    patch.object(self.drive, '_request', side_effect=api._UploadLimited(0)) as put:
                if collision:
                    with self.assertRaises(api.DriveError):
                        self.drive.put('Mac', 'safe.slv', b'abc')
                else:
                    self.drive.put('Mac', 'safe.slv', b'abc')
                self.assertEqual(put.call_count, 1)

    def test_worker_budget_is_shared_across_read_and_upload(self):
        with tempfile.TemporaryDirectory() as work, api.background_session(Path(work)) as drive, \
                patch.object(api.time, 'sleep') as sleep, \
                patch.object(api.http.client, 'HTTPSConnection') as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 429
            response.getheader.return_value = None
            response.read.return_value = b''
            drive._quota_wait(0, 200)
            with self.assertRaises(api.DriveRateLimit):
                drive._request('GET', '/test', auth=False)
            waits = [c.args[0] for c in sleep.call_args_list]
            self.assertGreaterEqual(waits[0], 200)
            self.assertTrue(360 - 30 < sum(waits) <= 360)
            self.assertEqual(drive.quota_waits, len(waits))
            self.assertAlmostEqual(drive.quota_seconds, sum(waits), places=9)
            self.assertEqual(conn.call_count, len(waits))
            for blocked in (lambda: drive._request('POST', '/test', auth=False),
                            lambda: drive._request('PUT', '/test', b'abc', auth=False)):
                with self.assertRaises(api.DriveRateLimit):
                    blocked()
            self.assertEqual(conn.call_count, len(waits))

    def test_request_outlasts_a_refusal_stretch(self):
        for scheduled in (True, False):
            clock = [0]
            with self.subTest(scheduled=scheduled), tempfile.TemporaryDirectory() as work, \
                    api.background_session(Path(work), scheduled=scheduled) as drive, \
                    patch.object(api.random, 'random', return_value=0), \
                    patch.object(api.time, 'sleep',
                                 side_effect=lambda s: clock.__setitem__(0, clock[0] + s)), \
                    patch.object(api.http.client, 'HTTPSConnection') as conn:
                def reply():
                    refused = clock[0] < 30
                    response = Mock(status=403 if refused else 200)
                    response.getheader.return_value = None
                    response.read.return_value = REFUSED if refused else b'checked'
                    return response

                conn.return_value.getresponse.side_effect = reply
                self.assertEqual(drive._request('GET', '/test', auth=False)[0], b'checked')
                self.assertTrue(30 <= drive.quota_seconds <= 60)

    def test_scheduled_read_is_bounded_by_budget_not_attempts(self):
        with tempfile.TemporaryDirectory() as work, api.background_session(Path(work)) as drive, \
                patch.object(api.time, 'sleep'), patch.object(api.random, 'random', return_value=.99), \
                patch.object(api.http.client, 'HTTPSConnection') as conn:
            limited, success = Mock(status=403), Mock(status=200)
            limited.getheader.return_value = None
            limited.read.return_value = REFUSED
            success.read.return_value = b'checked'
            conn.return_value.getresponse.side_effect = [limited]*10 + [success]
            self.assertEqual(drive._request('GET', '/test', auth=False)[0], b'checked')
            self.assertEqual(drive.quota_waits, 10)
            self.assertLessEqual(drive.quota_seconds, 360)

    def test_refusals_leave_socket_and_service_retry_limits_unchanged(self):
        limited = Mock(status=429)
        limited.getheader.return_value = None
        limited.read.return_value = b''
        down = Mock(status=503)
        down.getheader.return_value = None
        for method, reply, calls in [('GET', ConnectionError(), 3 + 3), ('POST', ConnectionError(), 3 + 1),
                                     ('PUT', ConnectionError(), 3 + 1), ('GET', down, 3 + 6)]:
            with self.subTest(method=method, calls=calls), patch.object(api.time, 'sleep'), \
                    patch.object(api.http.client, 'HTTPSConnection') as conn:
                conn.return_value.getresponse.side_effect = [limited]*3 + [reply]*7
                with self.assertRaises(api.DriveError) as failure:
                    self.drive._request(method, '/test', auth=False)
                self.assertNotIsInstance(failure.exception, api.DriveRateLimit)
                self.assertEqual(conn.return_value.request.call_count, calls)

    def test_upload_survives_refusals_with_a_fresh_preflight_each_time(self):
        for scheduled, refusals in [(False, 6), (True, 9)]:
            done = (json.dumps(self.item).encode(), None)
            with self.subTest(scheduled=scheduled), tempfile.TemporaryDirectory() as work, \
                    api.background_session(Path(work), scheduled=scheduled) as drive, \
                    patch.object(api.time, 'sleep'), patch.object(api.random, 'random', return_value=0), \
                    patch.object(drive, '_parent', return_value='parent'), \
                    patch.object(drive, '_list', return_value=[]) as listing, \
                    patch.object(drive, '_start_slot', return_value=UPLOAD_URL+'x') as slot, \
                    patch.object(drive, '_request',
                                 side_effect=[api._UploadLimited(0)]*refusals + [done]):
                drive.put('Mac', 'safe.slv', b'abc')
                self.assertEqual((listing.call_count, slot.call_count), (refusals+1,)*2)
                self.assertGreaterEqual(drive.quota_seconds, 90)
        with patch.object(api.time, 'sleep'), patch.object(self.drive, '_list', return_value=[]), \
                patch.object(self.drive, '_start_slot', return_value=UPLOAD_URL+'x'), \
                patch.object(self.drive, '_request', side_effect=api._UploadLimited(0)) as put:
            with self.assertRaises(api.DriveRateLimit):
                self.drive.put('Mac', 'safe.slv', b'abc')
            self.assertEqual(put.call_count, 7)

    def test_retry_after_date_survives_scheduled_worker_restart(self):
        with tempfile.TemporaryDirectory() as work, patch.object(api.time, 'time', return_value=100), \
                patch.object(api.time, 'sleep') as sleep, patch.object(api, '_token') as token:
            root = Path(work)
            self.assertEqual(api._retry_seconds('invalid'), 0)
            self.assertEqual(api._retry_seconds('Thu, 01 Jan 1970 00:01:00 GMT'), 0)
            wait = api._retry_seconds('Thu, 01 Jan 1970 01:01:40 GMT')
            self.assertEqual(wait, 3600)
            with api.background_session(root) as drive, self.assertRaises(api.DriveRateLimit):
                drive._quota_wait(0, wait)
            self.assertEqual((root / 'drive-retry-at').stat().st_mode & 0o077, 0)
            with api.background_session(root) as drive, self.assertRaises(api.DriveRateLimit):
                drive.check()
            token.assert_not_called()
            sleep.assert_not_called()

    def test_optional_refill_waits_out_short_refusals_within_a_minute(self):
        with tempfile.TemporaryDirectory() as work, patch.object(api.time, 'sleep') as sleep, \
                patch.object(api.http.client, 'HTTPSConnection') as conn:
            limited, success = Mock(status=429), Mock(status=200)
            limited.getheader.return_value = None
            limited.read.return_value = b''
            success.read.return_value = b'issued'
            with api.background_session(Path(work)) as drive:
                drive.finish_checks()
                conn.return_value.getresponse.side_effect = [limited, success]
                self.assertEqual(drive._request('POST', '/new-slot', auth=False)[0], b'issued')
                self.assertEqual(sleep.call_count, 1)
                conn.return_value.getresponse.side_effect = [limited]*30
                with self.assertRaises(api.DriveRateLimit):
                    drive._request('POST', '/new-slot', auth=False)
                self.assertLessEqual(sum(c.args[0] for c in sleep.call_args_list), 60)
                self.assertFalse((Path(work) / 'drive-retry-at').exists())
            # Never more than the job has left, and a long server hold persists.
            for left, after in [(3, None), (360, '85')]:
                sleep.reset_mock()
                limited.getheader.return_value = after
                conn.return_value.getresponse.side_effect = [limited]
                with self.subTest(left=left), api.background_session(Path(work)) as drive:
                    drive._quota_left = left
                    drive.finish_checks()
                    with self.assertRaises(api.DriveRateLimit):
                        drive._request('POST', '/new-slot', auth=False)
                    sleep.assert_not_called()
            self.assertTrue((Path(work) / 'drive-retry-at').exists())

    def test_private_parent_and_complete_unique_results(self):
        replies = [dict(files=[self.item, self.item]), dict(incompleteSearch=True, files=[])]
        for key, value in [('shared', True), ('trashed', True), ('ownedByMe', False),
                           ('parents', ['wrong'])]:
            replies.append(dict(files=[{**self.item, key: value}]))
        for result in replies:
            with self.subTest(result=result), patch.object(self.drive, '_read', return_value=result):
                with self.assertRaises(api.DriveError):
                    self.drive.files('Mac')

    def test_immutable_and_verified(self):
        with patch.object(self.drive, '_read', return_value=dict(files=[self.item])), \
                patch.object(self.drive, '_request') as remote:
            with self.assertRaises(api.DriveError):
                self.drive.slot('Mac', 'safe.slv')
            with self.assertRaises(api.DriveError):
                self.drive.put('Mac', 'safe.slv', b'bad')
            self.drive.put('Mac', 'safe.slv', b'abc')
            remote.assert_not_called()
            remote.return_value = b'bad', None
            with self.assertRaises(api.DriveError):
                self.drive.get('Mac', 'safe.slv')
            remote.return_value = b'abc', None
            self.assertEqual(self.drive.get('Mac', 'safe.slv'), b'abc')

    def test_pixel_slot_group_checks_all_names_once_then_starts_on_demand(self):
        names = [f'{n:032x}.slp' for n in range(12)]
        replies = [(b'', f'https://www.googleapis.com/upload/drive/v3/files?upload_id=u{n}')
                   for n in range(12)]
        with patch.object(self.drive, '_read', return_value=dict(files=[])) as listing, \
                patch.object(self.drive, '_request', side_effect=replies) as post:
            slots = self.drive.pixel_slots(names)
            self.assertEqual(listing.call_count, 1)
            self.assertEqual(listing.call_args.kwargs['q'], "'phone' in parents and trashed=false and ("
                             + ' or '.join(f"name='{name}'" for name in names) + ')')
            post.assert_not_called()
            self.assertEqual(next(slots), replies[0][1])
            self.assertEqual(post.call_count, 1)
            self.assertEqual(list(slots), [url for _, url in replies[1:]])
            for name, call in zip(names, post.call_args_list):
                self.assertEqual(call.args[0], 'POST')
                self.assertEqual(call.args[2], dict(name=name, mimeType=api.BINARY, parents=['phone']))
            self.assertEqual((listing.call_count, post.call_count), (1, 12))

    def test_pixel_preflight_failure_never_issues_even_the_first_grant(self):
        names = ['a'*32+'.slp', 'b'*32+'.slp']
        candidate = dict(self.item, name=names[1], parents=['phone'])
        with patch.object(self.drive, '_read') as listing, patch.object(self.drive, '_request') as post:
            for bad in ([], [names[0]]*2, ['x.slv'], ["x' or trashed=true"],
                        [f'{n:032x}.slp' for n in range(13)]):
                with self.subTest(bad=bad), self.assertRaises(api.DriveError):
                    self.drive.pixel_slots(bad)
            listing.assert_not_called()
            for response in [dict(files=[candidate]), dict(incompleteSearch=True, files=[]),
                             dict(files=[dict(candidate, ownedByMe=False)]),
                             dict(files=[dict(candidate, shared=True)]),
                             dict(files=[dict(candidate, parents=['parent'])]),
                             dict(files=[dict(candidate, name='unrelated.slp')]),
                             api.DriveError('interrupted')]:
                listing.side_effect = [dict(files=[], nextPageToken='two'), response]
                with self.subTest(response=response), self.assertRaises(api.DriveError):
                    self.drive.pixel_slots(names)
                self.assertEqual(listing.call_args.kwargs['pageToken'], 'two')
            post.assert_not_called()

    def test_mac_put_has_one_preflight_and_checks_ownership_after_upload(self):
        location = 'https://www.googleapis.com/upload/drive/v3/files?upload_id=test'
        for change in ({}, dict(shared=True), dict(ownedByMe=False), dict(parents=['phone']),
                       dict(name='other.slv'), dict(sha256Checksum='0'*64)):
            replies = [(b'', location), (json.dumps(dict(self.item, **change)).encode(), None)]
            with self.subTest(change=change), \
                    patch.object(self.drive, '_read', return_value=dict(files=[])) as listing, \
                    patch.object(self.drive, '_request', side_effect=replies) as request:
                if change:
                    with self.assertRaises(api.DriveError):
                        self.drive.put('Mac', 'safe.slv', b'abc')
                else:
                    self.drive.put('Mac', 'safe.slv', b'abc')
                self.assertEqual(listing.call_count, 1)
                self.assertEqual(listing.call_args.kwargs['q'],
                                 "'parent' in parents and trashed=false and name='safe.slv'")
                self.assertEqual([c.args[0] for c in request.call_args_list], ['POST', 'PUT'])
                self.assertFalse(request.call_args.kwargs['auth'])

    def test_inventory_read_rechecks_identity_and_privacy_by_id(self):
        with patch.object(self.drive, '_list', return_value=[self.item]) as listing, \
                patch.object(self.drive, '_read', return_value=self.item) as metadata, \
                patch.object(self.drive, '_request', return_value=(b'abc', None)) as get:
            self.drive.files('Mac')
            self.assertEqual(self.drive.get('Mac', 'safe.slv'), b'abc')
            metadata.assert_called_once_with(api.FILES + '/one', fields=api.FIELDS)
            for change in (dict(id='other'), dict(name='other'), dict(shared=True),
                           dict(sha256Checksum='0'*64), dict(parents=['other'])):
                metadata.return_value = {**self.item, **change}
                with self.assertRaises(api.DriveError):
                    self.drive.get('Mac', 'safe.slv')
            self.assertEqual(listing.call_count, 1)
            self.assertEqual(get.call_count, 1)

    def test_interrupted_download_restarts_but_uncertain_write_is_not_replayed(self):
        with patch.object(api.http.client, 'HTTPSConnection') as connection, \
                patch.object(api.time, 'sleep') as sleep, patch.object(api, '_token', return_value='demo'):
            client = connection.return_value
            response = client.getresponse.return_value
            response.status = 200
            response.read.side_effect = [api.http.client.IncompleteRead(b'ab'), TimeoutError(), b'abc']
            self.assertEqual(self.drive._request('GET', '/dummy')[0], b'abc')
            self.assertEqual((sleep.call_count, client.close.call_count), (2, 3))
            for method, attempts in [('POST', 1), ('PUT', 1), ('GET', 3)]:
                client.request.reset_mock()
                response.read.side_effect = ConnectionError('private detail')
                with self.assertRaisesRegex(api.DriveError, '^Drive connection interrupted$'):
                    self.drive._request(method, '/dummy')
                self.assertEqual(client.request.call_count, attempts)

    def test_rate_limit_is_distinct_from_access_denied(self):
        with patch.object(api.http.client, 'HTTPSConnection') as conn, patch.object(api.time, 'sleep'):
            response = conn.return_value.getresponse.return_value
            response.status = 403
            response.read.return_value = b'{"error":{"errors":[{"reason":"userRateLimitExceeded"}]}}'
            with self.assertRaises(api.DriveRateLimit):
                self.drive._request('POST', '/dummy', auth=False)
            self.assertEqual(conn.call_count, 7)
            response.read.return_value = b'{"error":{"errors":[{"reason":"domainPolicy"}]}}'
            with self.assertRaises(api.DriveError) as failure:
                self.drive._request('POST', '/dummy', auth=False)
            self.assertNotIsInstance(failure.exception, api.DriveRateLimit)
            self.assertEqual(conn.call_count, 8)

    def test_quota_retry_crosses_minute_and_respects_server_delay(self):
        with patch.object(api.http.client, 'HTTPSConnection') as conn, \
                patch.object(api.time, 'sleep') as sleep:
            response = conn.return_value.getresponse.return_value
            response.status = 403
            response.read.return_value = b'{"error":{"details":[{"reason":"RATE_LIMIT_EXCEEDED"}]}}'
            response.getheader.return_value = '7'
            with self.assertRaises(api.DriveRateLimit):
                self.drive._request('GET', '/dummy', auth=False)
            delays = [call.args[0] for call in sleep.call_args_list]
            self.assertEqual(len(delays), 6)
            self.assertGreaterEqual(sum(delays), 90)
            self.assertGreaterEqual(min(delays), 7)
            response.status = 503
            response.getheader.return_value = '180'
            with self.assertRaises(api.DriveError) as failure:
                self.drive._request('GET', '/dummy', auth=False)
            self.assertNotIsInstance(failure.exception, api.DriveRateLimit)

    def test_one_worker_reuses_only_successful_read_connections(self):
        with patch.object(api.http.client, 'HTTPSConnection') as connection, \
                patch.object(api, '_token', return_value='demo'):
            client = connection.return_value
            response = client.getresponse.return_value
            response.status = 200
            response.will_close = False
            response.read.return_value = b'{}'
            with api.background_session(Path('.')) as drive:
                drive._read('/first')
                drive._read('/second')
                self.assertEqual(connection.call_count, 1)
                drive._request('PUT', '/new', b'abc', auth=False)
                self.assertEqual(connection.call_count, 2)
                self.assertNotIn('Authorization', client.request.call_args.kwargs['headers'])
            self.assertEqual(client.close.call_count, 2)

    def test_new_put_readback_uses_exact_id_with_fresh_privacy_and_digest(self):
        url = 'https://www.googleapis.com/upload/drive/v3/files?upload_id=test'
        with patch.object(self.drive, '_list', return_value=[]) as listing, \
                patch.object(self.drive, '_request', side_effect=[
                    (b'', url), (json.dumps(self.item).encode(), None), (b'abc', None)]), \
                patch.object(self.drive, '_read', return_value=self.item) as metadata:
            self.drive.put('Mac', 'safe.slv', b'abc')
            self.assertEqual(self.drive.get('Mac', 'safe.slv'), b'abc')
            metadata.assert_called_once_with(api.FILES + '/one', fields=api.FIELDS)
            metadata.return_value = dict(self.item, shared=True)
            with self.assertRaises(api.DriveError):
                self.drive.get('Mac', 'safe.slv')
            self.assertEqual(listing.call_count, 1)

    def test_no_bearer_or_redirect_and_retry_transient_http(self):
        with patch.object(api.http.client, 'HTTPSConnection') as connection, \
                patch.object(api.time, 'sleep') as sleep, patch.object(api, '_token') as grant:
            client = connection.return_value
            response = client.getresponse.return_value
            statuses = iter([403, 429, 503, 200, 302])

            def reply():
                response.status = next(statuses)
                response.read.return_value = b'rateLimitExceeded' if response.status == 403 else b'ok'
                return response

            client.getresponse.side_effect = reply
            self.assertEqual(self.drive._request('PUT', '/dummy', b'abc', auth=False)[0], b'ok')
            self.assertEqual(sleep.call_count, 3)
            with self.assertRaises(api.DriveError):
                self.drive._request('PUT', '/dummy', b'abc', auth=False)
            grant.assert_not_called()
            self.assertEqual(client.request.call_count, 5)
            for request in client.request.call_args_list:
                self.assertNotIn('Authorization', request.kwargs['headers'])
