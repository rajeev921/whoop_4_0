"""Private, append-only Drive transport for Strap Lab's encrypted archives.

Use the Mac's configured Drive identity. Never persist credentials, follow
redirects, modify existing objects, or log bearer tokens or upload URLs.
"""
import configparser
import hashlib
import http.client
import json
import os
from pathlib import Path
import random
import re
import subprocess
import tempfile
import time
from urllib.parse import parse_qs, urlencode, urlsplit

RCLONE = '/opt/homebrew/bin/rclone'
HOST = 'www.googleapis.com'
ROOT_NAME = 'Strap Lab Encrypted Archive'
FOLDER = 'application/vnd.google-apps.folder'
BINARY = 'application/octet-stream'
FIELDS = ('id,name,parents,mimeType,ownedByMe,shared,trashed,webViewLink,'
          'sha256Checksum,size,createdTime,modifiedTime')
FILES = '/drive/v3/files'
UPLOAD = '/upload/drive/v3/files'


class DriveError(OSError):
    """Sanitized failure. Never include request URLs or response bodies."""


def _rclone(*args):
    try:
        result = subprocess.run([RCLONE, *args], capture_output=True, check=True,
                                stdin=subprocess.DEVNULL, timeout=60, text=True)
        return result.stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        raise DriveError('Configured Drive unavailable') from None


def _token():
    matches = _rclone('listremotes', '--type', 'drive').splitlines()
    if len(matches) != 1 or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._ -]*:', matches[0]):
        raise DriveError('Expected one configured Drive')
    remote = matches[0]
    _rclone('about', remote, '--json')  # Let rclone refresh the access grant.
    try:
        config = configparser.ConfigParser(interpolation=None)
        config.read_string(_rclone('config', 'show', remote[:-1]))
        profile = config[remote[:-1]]
        if profile['type'] != 'drive' or profile.get('team_drive'):
            raise DriveError('Expected a personal Drive')
        token = json.loads(profile['token'])['access_token']
        if not isinstance(token, str) or not re.fullmatch(r'[!-~]+', token):
            raise ValueError()
        return token
    except (KeyError, ValueError, TypeError, configparser.Error):
        raise DriveError('Drive grant unavailable') from None


def _json(raw):
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except (ValueError, TypeError):
        pass
    raise DriveError('Invalid Drive metadata')


def _throttled(status, raw):
    if status == 429 or 500 <= status <= 599:
        return True
    if status == 403:
        return any(mark in raw for mark in (b'rateLimitExceeded', b'userRateLimitExceeded'))
    return False


def _safe_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', value):
        raise DriveError('Unexpected Drive resource')
    return value


def _safe_name(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,239}', value):
        raise DriveError('Invalid archive name')
    return value


def _session(url):
    try:
        parts = urlsplit(url)
        if (parts.scheme == 'https' and parts.netloc == HOST and parts.path == UPLOAD
                and not parts.fragment and parse_qs(parts.query).get('upload_id')
                and parts.query.isascii() and all(32 < ord(c) < 127 for c in parts.query)):
            return UPLOAD + '?' + parts.query
    except (ValueError, TypeError):
        pass
    raise DriveError('Unexpected Drive upload endpoint')


class Drive:
    """One local vault, bound to three private Drive folders by ID."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.path = self.root / 'drive-folders.json'
        self._bearer = None
        self._started = 0
        self._folders = None

    def _request(self, method, path, body=None, *, auth=True, headers=None):
        headers = dict(headers or {})
        if isinstance(body, dict):
            body = json.dumps(body).encode()
            headers['Content-Type'] = 'application/json'
        refreshed = False
        for attempt in range(6):
            if auth:
                if not self._bearer or time.monotonic() - self._started > 900:
                    self._bearer = _token()
                    self._started = time.monotonic()
                headers['Authorization'] = 'Bearer ' + self._bearer
            conn = http.client.HTTPSConnection(HOST, timeout=90)
            try:
                conn.request(method, path, body=body, headers=headers)
                response = conn.getresponse()
                status = response.status
                location = response.getheader('Location')
                raw = response.read()
            except (OSError, ValueError, http.client.HTTPException):
                raise DriveError('Drive connection interrupted') from None
            finally:
                conn.close()
            if status in (200, 201):
                return raw, location
            if status == 401 and auth and not refreshed:
                self._bearer = None
                refreshed = True
                continue
            if attempt < 5 and _throttled(status, raw):
                time.sleep(2**attempt + random.random())
                continue
            raise DriveError(f'Drive request failed (HTTP {status})')
        raise DriveError('Drive retry budget exhausted')

    def _read(self, path, **params):
        return _json(self._request('GET', path + '?' + urlencode(params))[0])

    @staticmethod
    def _validate(item, parent):
        if (not isinstance(item, dict) or item.get('parents') != [parent]
                or item.get('trashed') is not False or item.get('shared') is not False
                or item.get('ownedByMe') is not True):
            raise DriveError('Expected a private owner-only Drive item')
        _safe_id(item.get('id'))

    def _list(self, parent, name=None):
        query = f"'{_safe_id(parent)}' in parents and trashed=false"
        if name is not None:
            query += " and name='" + name.replace('\\', '\\\\').replace("'", "\\'") + "'"
        params = dict(q=query, spaces='drive', corpora='user', pageSize=1000,
                      fields=f'nextPageToken,incompleteSearch,files({FIELDS})')
        items = []
        names = set()
        while True:
            batch = self._read(FILES, **params)
            if batch.get('incompleteSearch') or not isinstance(batch.get('files'), list):
                raise DriveError('Incomplete Drive listing')
            for item in batch['files']:
                self._validate(item, parent)
                label = item.get('name')
                if not isinstance(label, str) or label in names or (name and name != label):
                    raise DriveError('Ambiguous Drive names')
                names.add(label)
                items.append(item)
            token = batch.get('nextPageToken')
            if not token:
                return items
            if params.get('pageToken') == token:
                raise DriveError('Invalid Drive pagination')
            params['pageToken'] = token

    def _folder(self, parent, name, create):
        entries = self._list(parent, name)
        if not entries and create:
            # A fixed pre-generated ID makes a POST retry idempotent.
            ids = self._read(FILES + '/generateIds', count=1, space='drive')['ids']
            unique = _safe_id(ids[0])
            metadata = dict(id=unique, name=name, mimeType=FOLDER, parents=[parent])
            try:
                self._request('POST', FILES + '?fields=id', metadata)
            except DriveError:
                # A lost successful response may result in HTTP 409 on retry.
                if not any(item['id'] == unique for item in self._list(parent, name)):
                    raise
            entries = self._list(parent, name)
            if not entries or entries[0]['id'] != unique:
                raise DriveError('Could not verify the new Drive folder')
        if not entries or entries[0].get('mimeType') != FOLDER:
            raise DriveError('Private Drive folder missing')
        item = entries[0]
        if not item.get('webViewLink', '').startswith('https://drive.google.com/'):
            raise DriveError('No verified Drive folder link')
        return item

    def _resolve(self, create):
        parent = _safe_id(self._read(FILES + '/root', fields='id').get('id'))
        root = self._folder(parent, ROOT_NAME, create)
        return {'Root': root, **{k: self._folder(root['id'], k, create)
                                 for k in ('Mac', 'Pixel')}}

    def recovery_object(self, name):
        """Only read an existing capsule before the original folder IDs are known."""
        if not re.fullmatch(r'recovery-[a-f0-9]{64}\.slk', name):
            raise DriveError('Invalid recovery name')
        folders = self._resolve(False)
        return folders, self._download(folders['Mac']['id'], name)

    def setup(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.is_symlink() or self.root.stat().st_mode & 0o077:
            raise DriveError('Vault must be private')
        if self.path.exists():
            return self.check()
        folders = self._resolve(True)
        with tempfile.NamedTemporaryFile(mode='w', dir=self.root, delete=False) as out:
            json.dump(folders, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(out.name, self.path)
        self._folders = folders
        return folders

    def check(self):
        self._folders = None
        if self.path.is_symlink() or self.path.stat().st_mode & 0o077:
            raise DriveError('Invalid private Drive binding')
        saved = _json(self.path.read_bytes())
        current = self._resolve(False)
        for key, folder in current.items():
            if folder['id'] != saved.get(key, {}).get('id'):
                raise DriveError('Private Drive folder changed')
        self._folders = current
        return current

    def _parent(self, folder):
        if folder not in ('Mac', 'Pixel'):
            raise DriveError('Invalid archive folder')
        if self._folders is None:
            self.check()
        return self._folders[folder]['id']

    def files(self, folder):
        return self._list(self._parent(folder))

    def slot(self, folder, name):
        parent = self._parent(folder)
        if self._list(parent, _safe_name(name)):
            raise DriveError('Archive name already used')
        path = UPLOAD + '?' + urlencode(dict(uploadType='resumable', fields=FIELDS))
        meta = dict(name=name, mimeType=BINARY, parents=[parent])
        _, location = self._request('POST', path, meta, headers={'X-Upload-Content-Type': BINARY})
        _session(location)
        return location

    def _upload(self, folder, name, data):
        path = _session(self.slot(folder, name))
        result = self._request('PUT', path, data, auth=False, headers={'Content-Type': BINARY})[0]
        item = _json(result)
        self._validate(item, self._parent(folder))
        self._verify(item, name, data)
        return item

    @staticmethod
    def _verify(item, name, data):
        if (item.get('name') != name or item.get('mimeType') != BINARY
                or str(item.get('size')) != str(len(data))
                or item.get('sha256Checksum') != hashlib.sha256(data).hexdigest()):
            raise DriveError('Drive file did not verify')

    def put(self, folder, name, data):
        existing = self._list(self._parent(folder), _safe_name(name))
        if existing:
            self._verify(existing[0], name, data)
            return
        self._upload(folder, name, data)

    def get(self, folder, name):
        return self._download(self._parent(folder), name)

    def _download(self, parent, name):
        items = self._list(parent, _safe_name(name))
        if not items or items[0].get('mimeType') != BINARY:
            raise DriveError('Archive object unavailable')
        item = items[0]
        body = self._request('GET', FILES + '/' + item['id'] + '?alt=media')[0]
        self._verify(item, name, body)
        return body
