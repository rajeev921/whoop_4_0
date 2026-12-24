"""Private, append-only Drive transport for Strap Lab's encrypted archives.

Use the Mac's configured Drive identity, or access lent by the owner's script.
The saved folder binding decides which. Never persist credentials, follow
redirects, modify existing objects, or log bearer tokens or upload URLs.
"""
import configparser
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
import hashlib
import http.client
from itertools import count
import json
import os
from pathlib import Path
import random
import re
import subprocess
import tempfile
import time
from urllib.parse import parse_qs, urlencode, urlsplit

_LOCAL_RCLONE = Path.home() / 'Library' / 'Application Support' / 'Strap Lab' / 'host-tools' / 'rclone'
RCLONE = str(_LOCAL_RCLONE) if _LOCAL_RCLONE.is_file() else '/opt/homebrew/bin/rclone'
HOST = 'www.googleapis.com'
ROOT_NAME = 'Strap Lab Encrypted Archive'
# Everything in this tree was made with the script's access, which sees nothing
# else. The two names must differ, or rclone would find an ambiguous archive.
SCRIPT_ROOT = 'Strap Lab Archive'
INSTALLERS = 'Strap Lab Installers'
# Files are never deleted, so the newest mark tells whether a tree is in use.
MARK = re.compile(r'(left|used)-([0-9]{6})[.]slm')
# Folders outside the Mac's private tree that only hold files from the phone.
# The owner's upload script makes the first. The second is from the retired helpers.
PHONE_ROOTS = ('Strap Lab Phone Uploads', 'Strap Lab Pixel Backups')
FOLDER = 'application/vnd.google-apps.folder'
BINARY = 'application/octet-stream'
FIELDS = ('id,name,parents,mimeType,ownedByMe,shared,trashed,webViewLink,'
          'sha256Checksum,size,createdTime,modifiedTime')
FILES = '/drive/v3/files'
UPLOAD = '/upload/drive/v3/files'


class DriveError(OSError):
    """Sanitized failure. Never include request URLs or response bodies."""


class DriveRateLimit(DriveError):
    """Request quota exhausted after backoff."""


class _UploadLimited(DriveRateLimit):
    """A rejected resumable PUT needs a new session after backoff."""

    def __init__(self, after):
        super().__init__('Drive upload rate limited')
        self.after = after


def _retry_seconds(header):
    if not isinstance(header, str) or len(header) > 64:
        return 0
    if re.fullmatch(r'[0-9]{1,10}', header):
        return min(86400, int(header))
    try:
        date = parsedate_to_datetime(header)
        if date.tzinfo is not None:
            return min(86400, max(0, int(date.timestamp()) - int(time.time())))
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return 0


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


def scripted(root, login=None):
    """Does this binding use the script? A new Mac without one does once it has a key."""
    try:
        saved = json.loads((Path(root)/'drive-folders.json').read_bytes())
        return saved.get('Root', {}).get('name') == SCRIPT_ROOT
    except FileNotFoundError:
        return os.path.lexists(Path(login or root)/'drive-grant.key')
    except (ValueError, AttributeError):
        raise DriveError('Invalid private Drive binding') from None


def marks(entries):
    """Sorted (number, 'left' or 'used') of an archive's Mac folder."""
    return sorted((int(m[2]), m[1]) for item in entries if (m := MARK.fullmatch(item['name'])))


def in_use(entries, name):
    """Only the original archive is in use without a mark."""
    found = marks(entries)
    return found[-1][1] == 'used' if found else name != SCRIPT_ROOT


def _lent(base, script):
    """Returns a token and how many seconds it may be used."""
    import drive_grant
    for wait in (5, 20, 0):
        try:
            token, left = drive_grant.borrow(base, script)
        except drive_grant.phone_drive.Refused as refused:
            if refused.reason == 'busy' and wait:
                time.sleep(wait)
                continue
            raise DriveError(str(refused)) from None
        except (OSError, ValueError):
            raise DriveError('The script lent no access') from None
        if left <= 120:
            # Google may repeat a token until it ends.
            if wait:
                time.sleep(left + 5)
                continue
            raise DriveError('The lent access is about to end')
        return token, min(900, left - 60)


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
        return any(mark in raw for mark in (
            b'rateLimitExceeded', b'userRateLimitExceeded', b'RATE_LIMIT_EXCEEDED'))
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


@contextmanager
def background_session(root, *, scheduled=True, login=None):
    """Share a transport for consecutive GETs on a single vault worker."""
    drive = Drive(root, login=login) if login else Drive(root)
    drive._reuse_reads = True
    # One budget for the entire job, including phone reconciliation and cleanup.
    drive._quota_left = 360 if scheduled else None
    try:
        yield drive
    finally:
        conn = getattr(drive, '_idle', None)
        if conn is not None:
            conn.close()
            drive._idle = None


class Drive:
    """One local vault, bound to three private Drive folders by ID."""

    def __init__(self, root: Path, *, login=None):
        self.root = Path(root)
        # The installation's Vault holds the script's keys. A binding under
        # test or recovery lives elsewhere.
        self.login = Path(login or root)
        self.script = None
        self._life = 900
        self.path = self.root / 'drive-folders.json'
        self._bearer = None
        self._started = 0
        self._folders = None
        self._listed = {}
        self._my_drive = None
        self._native = {}
        self._idle = None
        self._reuse_reads = False
        self._quota_left = None
        self._paused = False
        self.quota_waits = 0
        self.quota_seconds = 0

    def finish_checks(self):
        """Only speculative grant creation remains in this scheduled job."""
        self._quota_left = min(60, self._quota_left or 0)

    def _quota_limit(self):
        """Waits for one operation. The job budget ends a scheduled one first."""
        return 6 if self._quota_left is None else 24

    def _quota_wait(self, attempt, after, *, exhausted=False):
        # The client's per-minute quota is shared. Refusals usually clear within
        # seconds, so long sleeps only spend the job's budget.
        delay = max(after + random.random(), min(20, 5 * 2**attempt) * (1 + random.random() / 2))
        if self._quota_left is not None:
            if exhausted or delay > self._quota_left:
                self._paused = True
                if after > 0:
                    # Preserve long server holds across the next launchd job.
                    with tempfile.NamedTemporaryFile(mode='w', dir=self.root, delete=False) as out:
                        out.write(str(int(time.time()) + after + 1))
                    os.replace(out.name, self.root / 'drive-retry-at')
                raise DriveRateLimit('Drive quota wait deferred')
            self._quota_left -= delay
        elif exhausted or after > 120:
            raise DriveRateLimit('Drive requested a longer hold')
        self.quota_waits += 1
        self.quota_seconds += delay
        time.sleep(delay)

    def _request(self, method, path, body=None, *, auth=True, headers=None):
        if self._paused:
            raise DriveRateLimit('Drive quota wait deferred')
        headers = dict(headers or {})
        if isinstance(body, dict):
            body = json.dumps(body).encode()
            headers['Content-Type'] = 'application/json'
        refreshed = False
        failures = refusals = 0
        limit = self._quota_limit()
        while True:
            if auth:
                if not self._bearer or time.monotonic() - self._started > self._life:
                    if scripted(self.root, self.login):
                        self._bearer, self._life = _lent(self.login.parent, self.script)
                    else:
                        self._bearer, self._life = _token(), 900
                    self._started = time.monotonic()
                headers['Authorization'] = 'Bearer ' + self._bearer
            # Never risk an ambiguous write on a stale pooled socket.
            reuse = self._reuse_reads and auth and method == 'GET'
            conn = self._idle if reuse else None
            if conn is None:
                conn = http.client.HTTPSConnection(HOST, timeout=90)
            if reuse:
                self._idle = None
            keep = False
            try:
                conn.request(method, path, body=body, headers=headers)
                response = conn.getresponse()
                status = response.status
                location = response.getheader('Location')
                retry_after = response.getheader('Retry-After')
                raw = response.read()
                keep = reuse and status == 200 and not response.will_close
            except (OSError, http.client.HTTPException):
                # Retry a lost read from byte zero. An interrupted write may
                # already have succeeded, so never replay it on socket errors.
                if method == 'GET' and failures < 2:
                    time.sleep(2**failures + random.random())
                    failures += 1
                    continue
                raise DriveError('Drive connection interrupted') from None
            except ValueError:
                raise DriveError('Drive connection interrupted') from None
            finally:
                if keep:
                    self._idle = conn
                else:
                    conn.close()
            if status in (200, 201):
                return raw, location
            if status == 401 and auth and not refreshed:
                self._bearer = None
                refreshed = True
                continue
            if status in (403, 429) and _throttled(status, raw):
                after = _retry_seconds(retry_after)
                if method == 'PUT' and path.startswith(UPLOAD + '?'):
                    raise _UploadLimited(after)
                self._quota_wait(refusals, after, exhausted=refusals >= limit)
                refusals += 1
                continue
            if failures < 5 and 500 <= status <= 599:
                delay = max(2**failures, _retry_seconds(retry_after))
                if delay > 120:
                    raise DriveError('Drive service temporarily unavailable')
                time.sleep(delay + random.random())
                failures += 1
                continue
            raise DriveError(f'Drive request failed (HTTP {status})')

    def _read(self, path, **params):
        return _json(self._request('GET', path + '?' + urlencode(params))[0])

    @staticmethod
    def _validate(item, parent):
        if (not isinstance(item, dict) or item.get('parents') != [parent]
                or item.get('trashed') is not False or item.get('shared') is not False
                or item.get('ownedByMe') is not True):
            raise DriveError('Expected a private owner-only Drive item')
        _safe_id(item.get('id'))

    def _list(self, parent, name=None, *, slot_names=()):
        query = f"'{_safe_id(parent)}' in parents and trashed=false"
        if name is not None:
            query += " and name='" + name.replace('\\', '\\\\').replace("'", "\\'") + "'"
        if slot_names:
            terms = (f"name='{_safe_name(label)}'" for label in slot_names)
            query += " and (" + " or ".join(terms) + ")"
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
                if (not isinstance(label, str) or label in names or (name and name != label)
                        or (slot_names and label not in slot_names)):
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

    def _script_home(self, create):
        """My Drive itself is hidden from the script's access. Its ID is the
        parent of the archive folder."""
        def find():
            reply = self._read(FILES, q=f"'root' in parents and name='{SCRIPT_ROOT}' and trashed=false",
                               spaces='drive', corpora='user', fields='incompleteSearch,files(id,parents)')
            if reply.get('incompleteSearch') or not isinstance(reply.get('files'), list):
                raise DriveError('Incomplete Drive listing')
            return reply['files']
        found = find()
        if not found and create:
            # A saved ID keeps a repeated request or run from making two, even
            # while Google does not list the first one yet.
            saved = self.root/'archive-folder-id'
            if not saved.is_file():
                ids = self._read(FILES + '/generateIds', count=1, space='drive')['ids']
                with tempfile.NamedTemporaryFile(mode='w', dir=self.root, delete=False) as out:
                    out.write(_safe_id(ids[0]))
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(out.name, saved)
            unique = _safe_id(saved.read_text())
            try:
                self._request('POST', FILES + '?fields=id',
                              dict(id=unique, name=SCRIPT_ROOT, mimeType=FOLDER, parents=['root']))
            except DriveError as failure:
                if 'HTTP 409' not in str(failure):
                    raise
            found = [self._read(FILES + '/' + unique, fields='id,parents')]
        if len(found) != 1:
            raise DriveError('Ambiguous Drive names' if found else 'Private Drive folder missing')
        parents = found[0].get('parents') or [None]
        return _safe_id(parents[0])

    def _resolve(self, create):
        if scripted(self.root, self.login):
            parent = self._script_home(create)
            root = self._folder(parent, SCRIPT_ROOT, False)
        else:
            parent = _safe_id(self._read(FILES + '/root', fields='id').get('id'))
            root = self._folder(parent, ROOT_NAME, create)
        self._my_drive = parent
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
        self._listed.clear()
        self._native.clear()
        self._my_drive = None
        if self._quota_left is not None:
            retry = self.root / 'drive-retry-at'
            if retry.is_file() and not retry.is_symlink() and retry.stat().st_size <= 12:
                stamp = retry.read_bytes()
                remaining = int(stamp) - time.time() if stamp.isdigit() else 0
                if 0 < remaining <= 86401:
                    raise DriveRateLimit('Drive requested a longer hold')
        if self.path.is_symlink() or self.path.stat().st_mode & 0o077:
            raise DriveError('Invalid private Drive binding')
        saved = _json(self.path.read_bytes())
        current = self._resolve(False)
        for key, folder in current.items():
            if folder['id'] != saved.get(key, {}).get('id'):
                raise DriveError('Private Drive folder changed')
        self._folders = current
        return current

    def installers(self, create=False):
        """The private folder with the phone app's installers."""
        if self._folders is None:
            self.check()
        parent = (self._folders['Root']['id'] if scripted(self.root, self.login)
                  else self._my_drive)
        return self._folder(parent, INSTALLERS, create)

    def in_use(self):
        """Does the backup use this archive, or the other one?"""
        own = self.files('Mac')
        name = self._folders['Root']['name']
        if not in_use(own, name) or name == SCRIPT_ROOT:
            return in_use(own, name)
        # The original gets no mark if the switch came after its access ended.
        # Whoever reaches it later can see the other archive too.
        for root in self._list(self._my_drive, SCRIPT_ROOT):
            for mac in self._list(root['id'], 'Mac'):
                other, mine = marks(self._list(mac['id'])), marks(own)
                if other and other[-1][1] == 'used' and other[-1][0] > (mine[-1][0] if mine else 0):
                    return False
        return True

    def _parent(self, folder):
        if folder not in ('Mac', 'Pixel'):
            raise DriveError('Invalid archive folder')
        if self._folders is None:
            self.check()
        return self._folders[folder]['id']

    def owner_stamp(self):
        """One-time pairing fingerprint. Never expose the OAuth grant."""
        if self._folders is None:
            self.check()
        owner = self._read('/drive/v3/about', fields='user(permissionId)').get('user')
        identifier = _safe_id(owner.get('permissionId') if isinstance(owner, dict) else None)
        return hashlib.sha256(b'straplab-owner-v1:' + identifier.encode('ascii')).hexdigest()

    def _phone_roots(self):
        """Every such folder, wherever it is. A new script starts its own."""
        names = ' or '.join(f"name='{name}'" for name in PHONE_ROOTS)
        reply = self._read(FILES, q=f"mimeType='{FOLDER}' and trashed=false and 'me' in owners and ({names})",
                           spaces='drive', corpora='user', pageSize=100,
                           fields=f'nextPageToken,incompleteSearch,files({FIELDS})')
        roots = reply.get('files')
        if reply.get('incompleteSearch') or reply.get('nextPageToken') or not isinstance(roots, list):
            raise DriveError('Incomplete Drive listing')
        for root in roots:
            self._phone_folder(root)
        return roots

    def _phone_folder(self, item):
        parents = item.get('parents') if isinstance(item, dict) else None
        self._validate(item, parents[0] if parents else None)
        if item.get('mimeType') != FOLDER or item.get('name') not in PHONE_ROOTS:
            raise DriveError('Expected a phone upload folder')

    def check_phone_folder(self, identifier):
        """The upload script must work in this same Drive account."""
        self._phone_folder(self._read(FILES + '/' + _safe_id(identifier), fields=FIELDS))

    def files(self, folder):
        parent = self._parent(folder)
        self._listed.pop(parent, None)
        entries = self._list(parent)
        self._listed[parent] = {item['name']: (item['id'], item.get('sha256Checksum'))
                                for item in entries}
        if folder == 'Pixel' and self._my_drive:
            # A single combined inventory is also consumed by disaster recovery.
            # Never resolve a duplicate name to whichever folder was listed last.
            self._native.clear()
            for root in self._phone_roots():
                extra = self._list(root['id'])
                if any(obj['name'] in self._listed[parent] or obj['name'] in self._native
                       for obj in extra):
                    raise DriveError('Duplicate phone archive name')
                self._listed[root['id']] = {}
                for obj in extra:
                    name = obj['name']
                    self._native[name] = root['id']
                    self._listed[root['id']][name] = (obj['id'], obj.get('sha256Checksum'))
                entries.extend(extra)
        return entries

    def slot(self, folder, name):
        parent = self._parent(folder)
        if self._list(parent, _safe_name(name)):
            raise DriveError('Archive name already used')
        return self._start_slot(parent, name)

    def pixel_slots(self, names):
        """Check the whole group now. Start each upload only when consumed."""
        names = tuple(names)
        if (not 1 <= len(names) <= 12
                or any(not re.fullmatch(r'[a-f0-9]{32}[.]slp', _safe_name(name)) for name in names)
                or len(set(names)) != len(names)):
            raise DriveError('Invalid Pixel upload names')
        parent = self._parent('Pixel')
        if self._list(parent, slot_names=names):
            raise DriveError('Archive name already used')
        return (self._start_slot(parent, name) for name in names)

    def _start_slot(self, parent, name):
        path = UPLOAD + '?' + urlencode(dict(uploadType='resumable', fields=FIELDS))
        meta = dict(name=name, mimeType=BINARY, parents=[parent])
        _, location = self._request('POST', path, meta, headers={'X-Upload-Content-Type': BINARY})
        _session(location)
        return location

    @staticmethod
    def _verify(item, name, data):
        if (item.get('name') != name or item.get('mimeType') != BINARY
                or str(item.get('size')) != str(len(data))
                or item.get('sha256Checksum') != hashlib.sha256(data).hexdigest()):
            raise DriveError('Drive file did not verify')

    def put(self, folder, name, data):
        parent = self._parent(folder)
        # Recheck the immutable name after a rejected session. Never replay a
        # write on an ambiguous transport failure. A later inventory resolves it.
        limit = self._quota_limit()
        for attempt in count():
            existing = self._list(parent, _safe_name(name))
            if existing:
                self._verify(existing[0], name, data)
                return
            path = _session(self._start_slot(parent, name))
            try:
                result = self._request('PUT', path, data, auth=False,
                                       headers={'Content-Type': BINARY})[0]
                break
            except _UploadLimited as exc:
                self._quota_wait(attempt, exc.after, exhausted=attempt >= limit)
        item = _json(result)
        self._validate(item, parent)
        self._verify(item, name, data)
        # A readback still checks the current parent, privacy, name, digest
        # and downloaded bytes. The upload already identified the object.
        self._listed.setdefault(parent, {})[name] = (item['id'], item['sha256Checksum'])

    def get(self, folder, name):
        parent = self._parent(folder)
        if folder == 'Pixel':
            parent = self._native.get(name, parent)
        known = self._listed.get(parent, {}).get(_safe_name(name))
        if known is None:
            return self._download(parent, name)
        # A complete, duplicate-checked inventory already resolved the name.
        # Read current metadata by ID so every segment gets a fresh ownership
        # check without repeating a folder search for each cleanup candidate.
        identifier, checksum = known
        path = FILES + '/' + _safe_id(identifier)
        item = self._read(path, fields=FIELDS)
        self._validate(item, parent)
        if (item['id'] != identifier or item.get('name') != name
                or item.get('mimeType') != BINARY or item.get('sha256Checksum') != checksum):
            raise DriveError('Archive changed after inventory')
        body = self._request('GET', path + '?alt=media')[0]
        self._verify(item, name, body)
        return body

    def _download(self, parent, name):
        items = self._list(parent, _safe_name(name))
        if not items or items[0].get('mimeType') != BINARY:
            raise DriveError('Archive object unavailable')
        item = items[0]
        body = self._request('GET', FILES + '/' + item['id'] + '?alt=media')[0]
        self._verify(item, name, body)
        return body
