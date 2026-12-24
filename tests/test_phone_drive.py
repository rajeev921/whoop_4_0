from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import unittest
from unittest.mock import patch

import phone_drive as own

URL = 'https://script.google.com/macros/s/' + 'A'*40 + '/exec'
PAGE = 'https://script.googleusercontent.com/macros/echo?user_content_key=x&lib=y'


class PhoneDriveTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.base = Path(work.name)
        (self.base/'Vault').mkdir(mode=0o700)
        self.addCleanup(os.umask, os.umask(0o077))

    def answer(self, **changes):
        """A script that signs nothing off but the request it received."""
        self.sent = []

        def send(host, method, path, body=None):
            self.sent.append((host, method, path))
            if body:
                self.wire = json.loads(body)
                return changes.get('status', 302), changes.get('location', PAGE), b''
            nonce = json.loads(self.wire['body'])['nonce']
            reply = changes.get('reply', dict(v=1, nonce=nonce, folder='f1', links=[]))
            return 200, None, reply if isinstance(reply, bytes) else json.dumps(reply).encode()
        return patch.object(own, '_send', side_effect=send)

    def folder(self, **how):
        return patch.object(own.drive_api.Drive, 'check_phone_folder', **how)

    def claimed(self, key='ab'*32):
        return patch.object(own, 'claim', return_value=key)

    def test_manifest_asks_only_for_its_own_files(self):
        manifest = json.loads((Path(own.__file__).parent/'mobile/drive/appsscript.json').read_text())
        self.assertEqual([s.rsplit('/', 1)[1] for s in manifest['oauthScopes']],
                         ['drive.file', 'script.external_request'])
        self.assertEqual(manifest['urlFetchWhitelist'], ['https://www.googleapis.com/'])

    def test_connect_saves_only_an_address_that_answered(self):
        with self.claimed() as claim:
            for changes in (dict(status=200), dict(location='https://example.com/x'), dict(location=None),
                            dict(reply=b'<html>'), dict(reply=dict(error='drive')),
                            dict(reply=dict(v=1, nonce='0'*32, links=[]))):
                with self.subTest(changes=changes), self.answer(**changes), self.assertRaises(OSError):
                    own.connect(self.base, URL)
                self.assertIsNone(own.access(self.base))
            # Another account's folder is invisible to this Mac.
            for error, shown in (('Drive request failed (HTTP 404)', 'same Google account'),
                                 ('Configured Drive unavailable', 'unavailable')):
                with self.answer(), self.folder(side_effect=own.drive_api.DriveError(error)), \
                        self.assertRaisesRegex(OSError, shown):
                    own.connect(self.base, URL)
            self.assertIsNone(own.access(self.base))
            with self.answer(), self.folder() as checked:
                own.connect(self.base, URL)
            checked.assert_called_once_with('f1')
            # The script gives its key once. Every retry used the saved one.
            claim.assert_called_once_with(URL)
        self.assertEqual([s[:2] for s in self.sent], [('script.google.com', 'POST'),
                                                      ('script.googleusercontent.com', 'GET')])
        self.assertEqual(json.loads(self.wire['body'])['names'], [])
        found = own.access(self.base)
        self.assertEqual(found, dict(url=URL, key='ab'*32))
        self.assertEqual(stat.S_IMODE((self.base/'Vault'/own.SAVED).stat().st_mode) & 0o077, 0)
        own.disconnect(self.base)
        self.assertIsNone(own.access(self.base))
        with self.answer(), self.folder(), self.claimed() as claim:
            own.connect(self.base, URL)
            claim.assert_not_called()
        self.assertEqual(own.access(self.base), found)

    def script(self, scripts):
        """Projects by address, each with its key or None before the first caller."""
        def ask(url, key, names=()):
            if scripts[url] != key:
                raise own.Refused('key')
            return dict(folder=url)

        def claim(url):
            if scripts[url]:
                raise own.Refused('claimed')
            scripts[url] = f'{len(url) + sum(map(bool, scripts.values())):064x}'
            return scripts[url]
        for name, fake in (('ask', ask), ('claim', claim)):
            patcher = patch.object(own, name, side_effect=fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_working_access_survives_every_failed_change(self):
        other = URL.replace('AA/exec', 'BB/exec')
        scripts = {URL: None, other: None}
        self.script(scripts)
        with self.folder():
            own.connect(self.base, URL)
        working = own.access(self.base)
        # Another account: refused, and the phone keeps what it has.
        for _ in range(2):
            with self.folder(side_effect=own.drive_api.DriveError('Drive request failed (HTTP 404)')), \
                    self.assertRaises(OSError):
                own.connect(self.base, other)
            self.assertEqual(own.access(self.base), working)
        # Its key was handed out once and is still at hand, also at a new address.
        scripts[newer := URL.replace('AA/exec', 'DD/exec')] = scripts[other]
        with self.folder(side_effect=OSError('offline')), self.assertRaisesRegex(OSError, 'offline'):
            own.connect(self.base, newer)
        with self.folder():
            own.connect(self.base, other)
        self.assertEqual(own.access(self.base), dict(url=other, key=scripts[other]))
        self.assertNotEqual(scripts[other], working['key'])

    def test_damaged_file_is_refused(self):
        for saved in ([], dict(key=5), dict(key='ab'*32, pending='x')):
            (self.base/'Vault'/own.SAVED).write_text(json.dumps(saved))
            with self.subTest(saved=saved), self.assertRaises(ValueError):
                own.access(self.base)

    def test_new_address_or_new_key_of_the_same_script(self):
        again = URL.replace('AA/exec', 'CC/exec')
        scripts = {URL: None}
        self.script(scripts)
        with self.folder():
            own.connect(self.base, URL)
            scripts[again] = first = scripts[URL]
            own.connect(self.base, again)
            self.assertEqual(own.access(self.base), dict(url=again, key=first))
            scripts[again] = None  # the owner deleted the property
            own.connect(self.base, again)
            self.assertEqual(own.access(self.base), dict(url=again, key=scripts[again]))
            scripts[again] = '9'*64  # somebody else was first
            with self.assertRaisesRegex(OSError, 'claimed'):
                own.connect(self.base, again)

    def test_first_connection_accepts_only_a_proper_key(self):
        for reply in (dict(error='claimed'), dict(v=1), dict(v=1, key='short'), dict(v=1, key=None)):
            with self.subTest(reply=reply), self.claiming(reply), self.assertRaises(OSError):
                own.connect(self.base, URL)
            self.assertFalse((self.base/'Vault'/own.SAVED).exists())
        with self.claiming(dict(v=1, key='ef'*32)) as send:
            self.assertEqual(own.claim(URL), 'ef'*32)
        self.assertEqual(json.loads(send.call_args_list[0].args[3]), dict(claim=1))
        with self.assertRaises(ValueError):
            own.connect(self.base, 'https://example.com/macros/s/' + 'A'*40 + '/exec')

    def claiming(self, reply):
        return patch.object(own, '_send', side_effect=[(302, PAGE, b''), (200, None, json.dumps(reply).encode())])

    def test_phone_keeps_access_for_its_own_source_only(self):
        java = Path(own.__file__).parent/'mobile/android/src/local/straplab/phone/DriveAccess.java'
        code = java.read_text()

        def sql(name):
            return ''.join(re.findall('"([^"]*)"', re.search(rf'String {name} = ([^;]*);', code)[1]))
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE state(source TEXT)')
            db.execute("INSERT INTO state VALUES('a')")
            db.execute(sql('TABLE'))
            db.execute(sql('TABLE'))
            for url in ('one', 'two'):
                db.execute(sql('SAVE'), (url, 'key'))
            self.assertEqual(db.execute(sql('LOAD')).fetchall(), [('two', 'key')])
            db.execute("UPDATE state SET source='b'")
            self.assertEqual(db.execute(sql('LOAD')).fetchall(), [])

    def test_shared_file_is_refused(self):
        (self.base/'Vault'/own.SAVED).write_text(json.dumps(dict(key='ab'*32, url=URL)))
        self.assertIsNotNone(own.access(self.base))
        (self.base/'Vault'/own.SAVED).chmod(0o644)
        with self.assertRaises(PermissionError):
            own.access(self.base)
