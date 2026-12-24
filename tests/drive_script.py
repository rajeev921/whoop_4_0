"""Run the Google script in an offline browser against a pretend Drive."""
import hashlib
import hmac
import json
from pathlib import Path
import sys
import time

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import drive_grant
import phone_drive

SCRIPT = HERE.parent/'mobile/drive/Code.gs'
FAKES = """(() => {
  window.calls = []; window.fail = null; window.folders = []; window.stored = [];
  const cache = {}, saved = {};
  const bytes = text => [...new TextEncoder().encode(text)], signed = list => list.map(b => b > 127 ? b - 256 : b);
  // Plain SHA-256, because the browser's own is asynchronous and Google's is not.
  const primes = [];
  for (let n = 2; primes.length < 64; n++) if (primes.every(p => n % p)) primes.push(n);
  const root = (n, power) => { const r = n ** power; return (r - Math.floor(r)) * 2 ** 32 | 0; };
  const sha = data => {
    const state = primes.slice(0, 8).map(p => root(p, 1 / 2)), k = primes.map(p => root(p, 1 / 3));
    const m = [...data, 128];
    while (m.length % 64 !== 56) m.push(0);
    for (let i = 7; i >= 0; i--) m.push(Math.floor(data.length * 8 / 256 ** i) & 255);
    const r = (x, n) => x >>> n | x << 32 - n;
    for (let at = 0; at < m.length; at += 64) {
      const w = [];
      let [a, b, c, d, e, f, g, h] = state;
      for (let i = 0; i < 64; i++) {
        w[i] = i < 16 ? m[at+4*i] << 24 | m[at+4*i+1] << 16 | m[at+4*i+2] << 8 | m[at+4*i+3] :
            w[i-16] + (r(w[i-15], 7) ^ r(w[i-15], 18) ^ w[i-15] >>> 3) + w[i-7] +
            (r(w[i-2], 17) ^ r(w[i-2], 19) ^ w[i-2] >>> 10) | 0;
        const t = h + (r(e, 6) ^ r(e, 11) ^ r(e, 25)) + (e & f ^ ~e & g) + k[i] + w[i] | 0;
        const u = (r(a, 2) ^ r(a, 13) ^ r(a, 22)) + (a & b ^ a & c ^ b & c) | 0;
        [h, g, f, e, d, c, b, a] = [g, f, e, d + t | 0, c, b, a, t + u | 0];
      }
      [a, b, c, d, e, f, g, h].forEach((x, i) => { state[i] = state[i] + x | 0; });
    }
    return state.flatMap(x => [24, 16, 8, 0].map(s => x >>> s & 255));
  };
  window.saved = saved; window.locked = true;
  window.CacheService = {getScriptCache: () => ({get: k => cache[k] ?? null, put: (k, v) => { cache[k] = v; }})};
  window.PropertiesService = {getScriptProperties: () => ({getProperty: k => saved[k] ?? null,
    setProperty: (k, v) => { saved[k] = v; }, setProperties: o => Object.assign(saved, o)})};
  window.LockService = {getScriptLock: () => ({tryLock: () => window.locked, releaseLock: () => {}})};
  window.ScriptApp = {getOAuthToken: () => 'owner-token'};
  let ids = 0;
  window.Utilities = {DigestAlgorithm: {SHA_256: 'sha'}, getUuid: () => 'uuid' + ids++,
    computeDigest: (kind, text) => { window.seed = [kind, text]; return signed(sha(typeof text === 'string' ? bytes(text) : text.map(b => b & 255))); },
    computeHmacSha256Signature: (text, key) => {
      const pad = x => Array.from({length: 64}, (_, i) => (bytes(key)[i] || 0) ^ x);
      return signed(sha([...pad(92), ...sha([...pad(54), ...bytes(text)])])); }};
  window.ContentService = {MimeType: {JSON: 'json'},
    createTextOutput: text => ({text, setMimeType() { return this; }})};
  const reply = (code, body, headers) => ({getResponseCode: () => code,
    getContent: () => signed(body), getContentText: () => JSON.stringify(body), getHeaders: () => headers || {}});
  window.UrlFetchApp = {fetch: (url, o) => {
    calls.push({url, method: o.method, payload: o.payload && JSON.parse(o.payload), headers: o.headers});
    if (fail && fail[0].test(url) && (!fail[2] || fail[2] === o.method)) return reply(fail[1], fail[3] || {});
    if (url.includes('/upload/')) return reply(200, {}, {Location:
      'https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&upload_id=s' + calls.length});
    const media = url.match(/files\\/([^?]+)\\?alt=media$/);
    if (media) { const f = stored.find(f => f.id === media[1]); return f ? reply(200, f.data) : reply(404, {}); }
    const one = decodeURIComponent(url).match(/name='([^']+slp)' and '([^']+)' in parents/);
    if (one) return reply(200, {files: stored.filter(f => !f.trashed && f.name === one[1] && f.parent === one[2])});
    const id = url.match(/files\\/([^?]+)\\?/);
    if (id) { const f = folders.find(f => f.id === id[1]); return f ? reply(200, f) : reply(404, {}); }
    if (o.method === 'get') return reply(200, {files: folders.filter(f => !f.trashed)});
    folders.push({id: 'folder' + folders.length, trashed: false});
    return reply(200, {id: folders.at(-1).id});
  }};
})()"""


def main():
    code = SCRIPT.read_text()
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='chrome', headless=True)
        page = browser.new_page()
        page.context.set_offline(True)
        page.evaluate(FAKES)
        mac = 'c5'*32
        assert code.count("const MAC = '';") == 1
        page.add_script_tag(content=code.replace("const MAC = '';", "let MAC = '';"))

        # Nobody knows a key before the first caller, and that caller is the only one.
        def claim():
            return json.loads(page.evaluate("""doPost({postData: {contents: '{"claim":1}'}}).text"""))
        early = json.dumps(dict(body='{}', mac='00'*32))
        assert json.loads(page.evaluate('t => doPost({postData: {contents: t}}).text', early)) == dict(error='key')
        page.evaluate('locked = false')
        assert claim() == dict(error='busy') and page.evaluate('saved.key') is None
        page.evaluate('locked = true')
        page.evaluate("""() => { const set = PropertiesService.getScriptProperties;
            window.restore = () => { PropertiesService.getScriptProperties = set; };
            PropertiesService.getScriptProperties = () => ({...set(), setProperty() { throw Error('quota'); }}); }""")
        assert claim() == dict(error='busy') and page.evaluate('saved.key') is None
        page.evaluate('restore()')
        KEY = claim()['key']
        assert phone_drive.KEY.fullmatch(KEY) and page.evaluate('saved.key') == KEY
        assert page.evaluate('seed') == ['sha', 'uuid4uuid5uuid6uuid7']
        assert claim() == dict(error='claimed') and page.evaluate('calls.length') == 0

        def ask(names=(), *, key=KEY, now=None, wire=None, change=None, **more):
            nonce, sent = phone_drive.signed(key, names, now=now, **more)
            sent = json.loads(sent)
            if change:
                change(sent)
            text = json.dumps(sent) if wire is None else wire
            before = page.evaluate('calls.length')
            reply = json.loads(page.evaluate('t => doPost({postData: {contents: t}}).text', text))
            return nonce, reply, page.evaluate('n => calls.slice(n)', before), text

        # The first call makes one private folder. An empty request opens no link.
        nonce, reply, calls, _ = ask()
        assert reply == dict(v=1, nonce=nonce, folder='folder0', links=[]), reply
        assert [c['method'] for c in calls] == ['get', 'post'] and page.evaluate('folders.length') == 1
        assert calls[1]['payload']['name'] == phone_drive.drive_api.PHONE_ROOTS[0]

        names = [c*32 + '.slp' for c in 'ab']
        nonce, reply, calls, text = ask(names)
        assert [row[0] for row in reply['links']] == names and reply['nonce'] == nonce
        assert all(row[1].startswith('https://www.googleapis.com/upload/drive/v3/files?') for row in reply['links'])
        uploads = [c for c in calls if '/upload/' in c['url']]
        assert [c['payload']['parents'] for c in uploads] == [['folder0']]*2
        assert 'owner-token' not in json.dumps(reply)

        # Nothing below may reach Drive.
        def flip(sent):
            sent['body'] = sent['body'].replace('"v":1', '"v":1 ')
        refused = [('replay', dict(wire=text)), ('key', dict(key='00'*32)), ('key', dict(change=flip)),
                   ('clock', dict(now=time.time()-700)), ('clock', dict(now=time.time()+700)),
                   ('request', dict(names=['../x.slp'])), ('request', dict(names=[names[0]]*2)),
                   ('request', dict(names=[f'{i:032x}.slp' for i in range(9)])),
                   ('request', dict(wire='')), ('request', dict(wire='{')), ('request', dict(wire='x'*5000)),
                   ('key', dict(wire='{}')), ('request', dict(wire='null'))]
        for expected, how in refused:
            _, reply, calls, _ = ask(**how)
            assert reply == dict(error=expected) and not calls, (expected, reply, calls)
        page.evaluate('locked = false')
        assert ask(names)[1:3] == (dict(error='busy'), [])
        page.evaluate('locked = true')

        # An unclear answer never makes a second folder. A trashed one is replaced.
        for status, expected in ((500, 'busy'), (429, 'busy'), (403, 'drive'), (401, 'drive')):
            page.evaluate('s => { fail = [/drive\\/v3\\/files/, s]; }', status)
            assert ask(names)[1] == dict(error=expected), status
        page.evaluate("fail = [/files\\?fields=files/, 500]; folders[0].trashed = true")
        assert ask(names)[1] == dict(error='busy') and page.evaluate('folders.length') == 1
        page.evaluate("fail = [/upload/, 403, null, {error: {errors: [{reason: 'userRateLimitExceeded'}]}}]")
        assert ask(names)[1] == dict(error='busy')
        page.evaluate('fail = null')
        assert len(ask(names)[1]['links']) == 2 and page.evaluate('folders.length') == 2

        page.evaluate("saved.spent = '399'")
        assert ask(names)[1:3] == (dict(error='limit'), [])
        page.evaluate("saved.day = '1'")
        assert len(ask(names)[1]['links']) == 2 and page.evaluate('saved.spent') == '2'

        # A check reads the stored file. Its answer is signed and spends no link.
        def check(asked, **how):
            nonce, reply, calls, _ = ask(asked, check=1, **how)
            assert not any('/upload/' in c['url'] or c['method'] != 'get' for c in calls)
            if 'error' in reply:
                return reply['error']
            assert set(reply) == {'v', 'nonce', 'checked', 'mac'} and reply['nonce'] == nonce
            text = f"checked:{nonce}:{','.join(reply['checked'])}"
            assert reply['mac'] == hmac.digest(KEY.encode(), text.encode(), 'sha256').hex()
            return reply['checked']
        data = bytes(range(256))*3
        good = hashlib.sha256(data).hexdigest()
        parent = page.evaluate('saved.folder')
        page.evaluate('([a, b, parent, data]) => { stored = [{id: "f1", name: a, parent, data, size: "768"},'
                      ' {id: "f2", name: b, parent: "elsewhere", data, size: "768"}]; }',
                      [*names, parent, list(data)])
        spent = page.evaluate('saved.spent')
        assert check(names) == [good, ''] and check(names[::-1]) == ['', good]
        page.evaluate('stored[0].data[5] ^= 1')
        assert check(names[:1]) == [hashlib.sha256(bytes([*data[:5], data[5] ^ 1, *data[6:]])).hexdigest()]
        page.evaluate('stored[0].trashed = true')
        assert check(names[:1]) == ['']
        page.evaluate('stored[0].trashed = false; stored.push({...stored[0], id: "f3"})')
        assert check(names[:1]) == 'drive'
        page.evaluate('stored.pop(); stored[0].size = "99999999"')
        assert check(names[:1]) == 'drive'
        page.evaluate('stored[0].size = "768"')
        for status, expected in ((500, 'busy'), (429, 'busy'), (403, 'drive')):
            for place in ('alt=media', 'parents'):
                page.evaluate('([p, s]) => { fail = [RegExp(p), s]; }', [place, status])
                assert check(names[:1]) == expected
        page.evaluate('fail = null')
        assert check([f'{i:032x}.slp' for i in range(5)]) == check([]) == 'request'
        assert check(names, key='00'*32) == 'key' and check(names, now=time.time()-700) == 'clock'
        assert ask(names, check=2)[1] == ask(names, check=None)[1] == ask(check=1, lend=mac)[1] == dict(error='request')
        assert page.evaluate('saved.spent') == spent

        # Without a fingerprint nothing is lent, and only the matching key gets it.
        assert ask(lend=mac)[1] == dict(error='mac')
        page.evaluate('f => { MAC = f; }', hashlib.sha256(mac.encode()).hexdigest())
        for expected, how in (('mac', dict(lend='c6'*32)), ('mac', dict(lend=KEY)), ('request', dict(lend='')),
                              ('request', dict(lend=1)), ('request', dict(lend=None)),
                              ('request', dict(lend=mac, names=names)), ('key', dict(lend=mac, key='00'*32)),
                              ('clock', dict(lend=mac, now=time.time()-700))):
            assert ask(**how)[1:3] == (dict(error=expected), []), (expected, how)
        spent = page.evaluate('saved.spent')
        for token in ('owner-token'*2, 'ya29.' + 'x'*300):
            page.evaluate('t => { ScriptApp.getOAuthToken = () => t; }', token)
            nonce, reply, calls, text = ask(lend=mac)
            assert reply['nonce'] == nonce and not calls and token not in json.dumps(reply)
            assert drive_grant._open(mac, reply) == token
            assert ask(wire=text)[1] == dict(error='replay')
        assert page.evaluate('saved.spent') == spent
        page.evaluate("() => { ScriptApp.getOAuthToken = () => { throw Error('owner-token'); }; }")
        assert ask(lend=mac)[1] == dict(error='drive')
        assert page.evaluate('doGet().text') == 'Strap Lab is ready.'
        browser.close()
    print('Google script passed: signatures, replay, clock, limits, folder reuse, refusals and lent access.')


if __name__ == '__main__':
    main()
