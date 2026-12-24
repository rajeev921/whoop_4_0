"""A pretend Google Drive below drive_api's connection.

Two grants share one account, as in reality. 'full' sees everything. 'script'
sees only what it made, and gets 404 for My Drive itself.
"""
import hashlib
import json
import re
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

ROOT = 'my-drive'


class Google:
    def __init__(self):
        self.items = {}
        self.sessions = {}
        self.count = 0
        self.log = []
        self.fail = lambda method, path, grant: None

    def make(self, grant, meta, data=None):
        ident = meta.get('id') or f'id{len(self.items)}'
        if ident in self.items:
            return 409, {}
        self.count += 1
        item = dict(id=ident, name=meta['name'], mimeType=meta['mimeType'], ownedByMe=True, shared=False,
                    trashed=False, webViewLink='https://drive.google.com/x', modifiedTime='x', maker=grant,
                    parents=[ROOT if p == 'root' else p for p in meta.get('parents', ['root'])],
                    createdTime=f'2026-01-01T00:00:00.{self.count:06d}Z', data=data)
        if data is not None:
            item.update(size=str(len(data)), sha256Checksum=hashlib.sha256(data).hexdigest())
        self.items[ident] = item
        return 200, self.shown(item)

    @staticmethod
    def shown(item):
        return {k: v for k, v in item.items() if k not in ('maker', 'data')}

    def names(self, parent):
        return sorted(i['name'] for i in self.items.values() if i['parents'] == [parent] and not i['trashed'])

    def find(self, name, parent=ROOT):
        return next(i['id'] for i in self.items.values() if i['name'] == name and i['parents'] == [parent])

    def answer(self, method, url, body, headers):
        parts = urlsplit(url)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if method == 'PUT':
            grant, meta = self.sessions.pop(query['upload_id'])
            return (*self.make(grant, meta, body), None)
        grant = headers['Authorization'].removeprefix('Bearer ')
        self.log.append((method, parts.path, grant))
        refused = self.fail(method, url, grant)
        if refused:
            return refused, {}, None
        seen = [i for i in self.items.values() if grant == 'full' or i['maker'] == grant]
        if parts.path.startswith('/upload/'):
            session = f's{len(self.log)}'
            self.sessions[session] = grant, json.loads(body)
            return 200, {}, f'https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&upload_id={session}'
        if parts.path == '/drive/v3/about':
            return 200, {'user': {'permissionId': 'owner'}}, None
        rest = parts.path.removeprefix('/drive/v3/files').strip('/')
        if method == 'POST':
            return (*self.make(grant, json.loads(body)), None)
        if method != 'GET':
            raise AssertionError('Nothing may change or delete a file: ' + method)
        if rest == 'root':
            return (200, {'id': ROOT}, None) if grant == 'full' else (404, {}, None)
        if rest == 'generateIds':
            self.count += 1
            return 200, {'ids': [f'made{self.count}']}, None
        if rest:
            item = next((i for i in seen if i['id'] == rest), None)
            if item is None:
                return 404, {}, None
            return 200, item['data'] if query.get('alt') == 'media' else self.shown(item), None
        q = query['q']
        parent, names = re.search("'([^']+)' in parents", q), re.findall("name='([^']+)'", q)
        kind = re.search("mimeType='([^']+)'", q)
        found = [self.shown(i) for i in seen if not i['trashed']
                 and (not parent or i['parents'] == [ROOT if parent[1] == 'root' else parent[1]])
                 and (not names or i['name'] in names) and (not kind or i['mimeType'] == kind[1])]
        return 200, {'files': found}, None

    def connection(self, host, timeout=None):
        google = self

        class Connection:
            def request(self, method, path, body=None, headers=None):
                status, reply, location = google.answer(method, path, body, headers)
                raw = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
                self.reply = SimpleNamespace(
                    status=status, will_close=False, read=lambda: raw,
                    getheader=lambda name: location if name == 'Location' else None)

            def getresponse(self):
                return self.reply

            def close(self):
                pass
        return Connection()
