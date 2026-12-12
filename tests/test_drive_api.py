"""Simulated failures only. These tests never use the Mac's Drive account."""
import hashlib
from pathlib import Path
import unittest
from unittest.mock import patch

import drive_api as api


class DriveTransport(unittest.TestCase):
    def setUp(self):
        self.drive = api.Drive(Path('.'))
        self.drive._folders = {'Mac': {'id': 'parent'}}
        self.item = dict(id='one', name='safe.slv', parents=['parent'], ownedByMe=True,
                         mimeType=api.BINARY, shared=False, trashed=False, size='3',
                         sha256Checksum=hashlib.sha256(b'abc').hexdigest())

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
