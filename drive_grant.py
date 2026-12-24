"""Borrow a short-lived Drive token from the owner's own script.

    python drive_grant.py fingerprint    make this Mac's key once, show its fingerprint

The script in mobile/drive holds that fingerprint in its line `const MAC`. The
token reaches only files the script or this Mac made with it. It is kept in
memory and never written or shown.
"""
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
from urllib.parse import urlencode

import phone_drive

SAVED = 'drive-grant.key'
SCOPES = {'https://www.googleapis.com/auth/drive.file',
          'https://www.googleapis.com/auth/script.external_request'}


def _key(base, *, create=False):
    path = Path(base)/'Vault'/SAVED
    if create and not os.path.lexists(path):
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as out:
            out.write(secrets.token_hex(32))
            out.flush()
            os.fsync(out.fileno())
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError('Expected an owner-only Drive key')
    key = path.read_text()
    if not re.fullmatch('[a-f0-9]{64}', key):
        raise ValueError('Invalid Drive key')
    return key


def fingerprint(base):
    return hashlib.sha256(_key(base, create=True).encode('ascii')).hexdigest()


def _sign(key, text):
    return hmac.digest(key.encode('ascii'), text.encode('ascii'), 'sha256')


def _open(key, reply):
    nonce, sealed = reply['nonce'], reply.get('sealed')
    if (not isinstance(sealed, str) or not re.fullmatch('(?:[a-f0-9]{2}){20,4096}', sealed)
            or not hmac.compare_digest(_sign(key, f'sealed:{nonce}:{sealed}').hex().encode(), str(reply.get('mac')).encode())):
        raise OSError('The script lent no valid access')
    data = bytes.fromhex(sealed)
    mask = b''.join(_sign(key, f'token:{nonce}:{i}') for i in range(len(data)//32 + 1))
    token = bytes(a ^ b for a, b in zip(data, mask)).decode('latin-1')
    if not re.fullmatch('[!-~]+', token):
        raise OSError('The script lent no valid access')
    return token


def life(token):
    """Seconds left. Google itself must confirm that the access is this narrow."""
    conn = http.client.HTTPSConnection('oauth2.googleapis.com', timeout=60)
    try:
        # In the body, never in an address.
        conn.request('POST', '/tokeninfo', body=urlencode(dict(access_token=token)),
                     headers={'Content-Type': 'application/x-www-form-urlencoded'})
        reply = conn.getresponse()
        raw, status = reply.read(65537), reply.status
    except http.client.HTTPException:
        raise OSError('Google did not check the lent access') from None
    finally:
        conn.close()
    try:
        info = json.loads(raw) if status == 200 else {}
        scopes, left = set(info['scope'].split()), int(info['expires_in'])
    except (ValueError, KeyError, TypeError, AttributeError):
        raise OSError('Google did not confirm the lent access') from None
    if scopes != SCOPES:
        raise OSError('The lent access has other permissions than expected')
    return left


def borrow(base, found=None):
    """Returns the token and its remaining seconds."""
    found = found or phone_drive.access(Path(base))
    if found is None:
        raise OSError('Connect the script first')
    key = _key(base)
    token = _open(key, phone_drive.ask(found['url'], found['key'], lend=key))
    return token, life(token)


if __name__ == '__main__':
    if sys.argv[1:] != ['fingerprint']:
        raise SystemExit(__doc__)
    print(fingerprint(phone_drive.BASE))
