"""Give the paired phone its own Drive upload links, without the Mac.

A small script in the owner's Google account issues them. Its two files are in
mobile/drive and hold no secret. `connect` collects the key the script made for
its first caller, checks it with a signed request that uploads nothing and saves
both for the phone.
"""
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile
import time
from urllib.parse import urlsplit

import drive_api

BASE = Path.home()/'Library/Application Support/Strap Lab'
SAVED = 'phone-script.json'
ADDRESS = re.compile(r'https://script\.google\.com/macros/s/[A-Za-z0-9_-]{20,200}/exec')
KEY = re.compile('[a-f0-9]{64}')


class Refused(OSError):
    def __init__(self, reason):
        self.reason = re.sub('[^a-z]', '', str(reason))[:20]
        super().__init__('The script refused: ' + self.reason)


def _write(path, text):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)


def _load(base):
    path = base/'Vault'/SAVED
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {}
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError('Expected owner-only phone Drive access')
    saved = json.loads(path.read_text())
    if not isinstance(saved, dict) or not isinstance(saved.get('pending') or {}, dict) or \
            not KEY.fullmatch(str(saved.get('key') or '0'*64)):
        raise ValueError('Invalid phone Drive access')
    return saved


def access(base):
    """What the phone needs. None until the script answered, or after disconnect."""
    saved = _load(base)
    if not saved.get('key') or not ADDRESS.fullmatch(saved.get('url', '')):
        return None
    return dict(url=saved['url'], key=saved['key'])


def signed(key, names=(), *, now=None, **more):
    body = json.dumps(dict(v=1, time=int(time.time() if now is None else now),
                           nonce=secrets.token_hex(16), names=list(names), **more), separators=(',', ':'))
    mac = hmac.digest(key.encode('ascii'), body.encode('ascii'), 'sha256').hex()
    return json.loads(body)['nonce'], json.dumps(dict(body=body, mac=mac)).encode('ascii')


def _send(host, method, path, body=None):
    conn = http.client.HTTPSConnection(host, timeout=60)
    try:
        conn.request(method, path, body=body,
                     headers={'Content-Type': 'application/json'} if body else {})
        reply = conn.getresponse()
        return reply.status, reply.getheader('Location'), reply.read(65537)
    finally:
        conn.close()


def _call(url, body):
    """Google answers a script call with one redirect to a single-use page."""
    if not ADDRESS.fullmatch(url):
        raise ValueError('Expected the web app address ending in /exec')
    status, location, _ = _send('script.google.com', 'POST', urlsplit(url).path, body)
    target = urlsplit(location or '')
    if status != 302 or target.scheme != 'https' or target.netloc != 'script.googleusercontent.com':
        raise OSError('The script did not answer. Check that access is set to Anyone')
    status, _, raw = _send(target.netloc, 'GET', target.path + '?' + target.query)
    try:
        reply = json.loads(raw) if status == 200 and len(raw) <= 65536 else None
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        raise OSError('The script answered with an unexpected page')
    if reply.get('error'):
        raise Refused(reply['error'])
    return reply


def claim(url):
    reply = _call(url, b'{"claim":1}')
    if reply.get('v') != 1 or not KEY.fullmatch(str(reply.get('key', ''))):
        raise OSError('The script handed out no key')
    return reply['key']


def ask(url, key, names=(), **more):
    nonce, body = signed(key, names, **more)
    reply = _call(url, body)
    if reply.get('v') != 1 or reply.get('nonce') != nonce or len(reply.get('links', '')) != len(names):
        raise OSError('The script answered another request')
    return reply


def connect(base, url):
    saved = _load(base)
    pending = saved.get('pending') or {}
    # A new address of the same script still takes its old key. Only a script
    # that knows none of our keys is asked for its own.
    for key in (pending.get('key'), saved.get('key')):
        try:
            if key:
                reply = ask(url, key)
                break
        except Refused as refused:
            if refused.reason != 'key':
                raise
    else:
        key = claim(url)
        # The script never hands it out again. Keep it beside a working access,
        # which only a complete check replaces.
        _write(base/'Vault'/SAVED, json.dumps(dict(saved, pending=dict(url=url, key=key))))
        reply = ask(url, key)
    # Uploads into another account would look fine on the phone and never be
    # checked by this Mac.
    with drive_api.background_session(base/'Vault', scheduled=False) as drive:
        drive.script = dict(url=url, key=key)
        try:
            drive.check_phone_folder(reply.get('folder'))
            # Another script could not see the Mac's own archive.
            if drive.path.is_file() and drive_api.scripted(drive.root):
                drive.check()
        except drive_api.DriveError as failure:
            if 'HTTP 404' not in str(failure):
                raise
            raise OSError("This Mac's Drive cannot see the script's folder. "
                          'Use the same Google account for both') from None
    _write(base/'Vault'/SAVED, json.dumps(dict(url=url, key=key)))


def disconnect(base):
    """The phone drops its access at the next sync and uses the Mac's links."""
    saved = _load(base)
    if saved and drive_api.scripted(base/'Vault'):
        raise ValueError("The Mac's backup uses this script too. Move it back first with drive_move.py back")
    if saved:
        _write(base/'Vault'/SAVED, json.dumps(dict(saved, url='')))


if __name__ == '__main__':
    os.umask(0o077)
    try:
        if len(sys.argv) == 3 and sys.argv[1] == 'connect':
            connect(BASE, sys.argv[2])
            print('Connected. The phone receives its access at the next sync.')
        elif sys.argv[1:] == ['disconnect']:
            disconnect(BASE)
            print('Disconnected. The phone drops its access at the next sync.')
        else:
            raise SystemExit('Use connect ADDRESS or disconnect')
    except (OSError, ValueError) as failure:
        raise SystemExit(str(failure))
