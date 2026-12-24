import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch

import drive_grant as grant

KEY = 'c5'*32
TOKEN = 'ya29.' + 'a-Z_9'*40


def seal(key, nonce, token):
    data = token.encode('latin-1')
    mask = b''.join(grant._sign(key, f'token:{nonce}:{i}') for i in range(len(data)//32 + 1))
    sealed = bytes(a ^ b for a, b in zip(data, mask)).hex()
    return dict(v=1, nonce=nonce, sealed=sealed, mac=grant._sign(key, f'sealed:{nonce}:{sealed}').hex())


class DriveGrantTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.base = Path(work.name)
        (self.base/'Vault').mkdir(mode=0o700)

    def test_key_is_made_once_and_private(self):
        with self.assertRaises(FileNotFoundError):
            grant._key(self.base)
        first = grant.fingerprint(self.base)
        path = self.base/'Vault'/grant.SAVED
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(grant.fingerprint(self.base), first)
        self.assertNotIn(path.read_text(), first)
        path.chmod(0o644)
        with self.assertRaises(PermissionError):
            grant.fingerprint(self.base)
        path.unlink()
        os.symlink('/etc/hosts', path)
        with self.assertRaises(PermissionError):
            grant.fingerprint(self.base)

    def test_only_an_untouched_answer_opens(self):
        good = seal(KEY, 'ab'*16, TOKEN)
        self.assertEqual(grant._open(KEY, good), TOKEN)
        for change in (dict(nonce='ac'*16), dict(sealed=good['sealed'][:-1] + ('0' if good['sealed'][-1] != '0' else '1')), dict(sealed=None),
                       dict(mac=None), dict(mac='\u00e9'*64), dict(sealed='')):
            with self.subTest(change=change), self.assertRaises(OSError):
                grant._open(KEY, dict(good, **change))
        with self.assertRaises(OSError):
            grant._open('c6'*32, good)
        with self.assertRaises(OSError):
            grant._open(KEY, seal(KEY, 'ab'*16, TOKEN + ' x'))

    def info(self, status=200, **body):
        reply = Mock(status=status)
        reply.read.return_value = json.dumps(body).encode()
        conn = Mock()
        conn.getresponse.return_value = reply
        self.conn = conn
        return patch.object(grant.http.client, 'HTTPSConnection', return_value=conn)

    def test_google_confirms_the_narrow_access(self):
        scope = ' '.join(grant.SCOPES)
        with self.info(scope=scope, expires_in='1800'):
            self.assertEqual(grant.life(TOKEN), 1800)
        method, path = self.conn.request.call_args.args
        self.assertEqual((method, path), ('POST', '/tokeninfo'))
        for changes in (dict(scope='https://www.googleapis.com/auth/drive', expires_in='1800'),
                        dict(scope=scope + ' https://www.googleapis.com/auth/drive', expires_in='1800'),
                        dict(status=400, scope=scope, expires_in='1800'), dict(scope=scope), {}):
            with self.subTest(changes=changes), self.info(**changes), self.assertRaises(OSError) as caught:
                grant.life(TOKEN)
            self.assertNotIn(TOKEN, str(caught.exception))

    def test_borrow_sends_the_key_only_to_the_script(self):
        grant.fingerprint(self.base)
        with patch.object(grant.phone_drive, 'access', return_value=None), self.assertRaises(OSError):
            grant.borrow(self.base)
        key = grant._key(self.base)
        with patch.object(grant.phone_drive, 'access', return_value=dict(url='u', key='k')), \
                patch.object(grant.phone_drive, 'ask', return_value=seal(key, 'ab'*16, TOKEN)) as ask, \
                patch.object(grant, 'life', return_value=1700):
            self.assertEqual(grant.borrow(self.base), (TOKEN, 1700))
        ask.assert_called_once_with('u', 'k', lend=key)


if __name__ == '__main__':
    unittest.main()
