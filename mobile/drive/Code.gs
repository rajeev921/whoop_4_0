/**
 * Strap Lab upload links. Runs in your own Google account.
 *
 * The phone sends a signed request and gets single-use links that accept one
 * encrypted file each. The signing key is made here at the first connection,
 * handed out once and kept in the script properties. After a leak or a lost
 * first answer, delete the property 'key' and connect again. Its Drive permission
 * covers only files it created itself, and it cannot delete anything.
 *
 * Before the phone removes readings that were uploaded, it asks for a check. The
 * script then reads the encrypted file back from Drive and answers with its
 * SHA-256. It cannot open the file and never sends it anywhere.
 *
 * The Mac can also borrow this script's short-lived Drive token. That needs a
 * second key which never leaves the Mac except in the request itself. Only its
 * fingerprint stands here, and it is no secret. Empty means nothing is lent.
 */
const MAC = '';
const FOLDER = 'Strap Lab Phone Uploads';
const FIELDS = 'id,name,parents,mimeType,ownedByMe,shared,trashed,webViewLink,' +
    'sha256Checksum,size,createdTime,modifiedTime';
const API = 'https://www.googleapis.com/';
const FOLDER_TYPE = 'application/vnd.google-apps.folder';
const CLOCK = 600, PER_CALL = 8, PER_DAY = 400, PER_CHECK = 4, MAX_FILE = 32 * 1024 * 1024;

function doGet() {
  return ContentService.createTextOutput('Strap Lab is ready.');
}

function doPost(event) {
  let reply;
  try {
    reply = answer_(event && event.postData ? event.postData.contents : '');
  } catch (unexpected) {
    reply = {error: 'drive'};
  }
  return ContentService.createTextOutput(JSON.stringify(reply))
      .setMimeType(ContentService.MimeType.JSON);
}

function answer_(text) {
  if (typeof text !== 'string' || !text || text.length > 4096) return {error: 'request'};
  const key = PropertiesService.getScriptProperties().getProperty('key');
  let body, request;
  try {
    const wire = JSON.parse(text);
    if (wire.claim === 1) return key ? {error: 'claimed'} : claim_();
    body = wire.body;
    if (!key || typeof body !== 'string' || !same_(sign_(body, key), wire.mac)) return {error: 'key'};
    request = JSON.parse(body);
  } catch (invalid) {
    return {error: 'request'};
  }
  const names = request.names, now = Math.floor(Date.now() / 1000);
  if (request.v !== 1 || !/^[a-f0-9]{32}$/.test(request.nonce) || !Array.isArray(names) ||
      names.length > PER_CALL || new Set(names).size !== names.length ||
      !names.every(name => /^[a-f0-9]{32}\.slp$/.test(name))) return {error: 'request'};
  if (!Number.isInteger(request.time) || Math.abs(now - request.time) > CLOCK) return {error: 'clock'};
  const lend = request.lend !== undefined;
  if (lend && (names.length || typeof request.lend !== 'string' || !/^[a-f0-9]{64}$/.test(request.lend))) {
    return {error: 'request'};
  }
  const check = request.check !== undefined;
  if (check && (lend || request.check !== 1 || !names.length || names.length > PER_CHECK)) return {error: 'request'};
  if (lend && (!MAC || !same_(sha_(request.lend), MAC))) return {error: 'mac'};
  // One request at a time, so a replay or a second new folder cannot slip through.
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(20000)) return {error: 'busy'};
  try {
    const cache = CacheService.getScriptCache();
    if (cache.get(request.nonce)) return {error: 'replay'};
    cache.put(request.nonce, '1', 2 * CLOCK + 60);
    if (lend) return lend_(request.lend, request.nonce);
    const saved = PropertiesService.getScriptProperties();
    if (check) {
      // Reading takes a while and changes nothing, so others need not wait.
      lock.releaseLock();
      return check_(saved.getProperty('folder'), names, request.nonce, key);
    }
    const day = String(Math.floor(now / 86400));
    const spent = saved.getProperty('day') === day ? Number(saved.getProperty('spent')) || 0 : 0;
    if (spent + names.length > PER_DAY) return {error: 'limit'};
    const parent = folder_(saved);
    if (names.length) saved.setProperties({day: day, spent: String(spent + names.length)});
    return {v: 1, nonce: request.nonce, folder: parent, links: names.map(name => [name, link_(parent, name)])};
  } catch (failure) {
    return {error: failure.limited ? 'busy' : 'drive'};
  } finally {
    lock.releaseLock();
  }
}

// Empty for a file that is not there. Anything unclear fails the whole check.
function check_(parent, names, nonce, key) {
  const found = names.map(name => {
    if (!parent) return '';
    const listed = drive_('get', 'drive/v3/files?fields=files(id,size)&q=' + encodeURIComponent(
        "name='" + name + "' and '" + parent + "' in parents and trashed=false"));
    if (listed.code !== 200) throw new Error('Drive');
    const files = JSON.parse(listed.response.getContentText()).files;
    if (!files.length) return '';
    if (files.length > 1 || !(Number(files[0].size) <= MAX_FILE)) throw new Error('Drive');
    const read = drive_('get', 'drive/v3/files/' + files[0].id + '?alt=media');
    return read.code === 200 ? sha_(read.response.getContent()) : '';
  });
  return {v: 1, nonce: nonce, checked: found, mac: sign_('checked:' + nonce + ':' + found.join(','), key)};
}

// Only the very first caller gets a key, so connect right after publishing.
function claim_() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(20000)) return {error: 'busy'};
  try {
    const saved = PropertiesService.getScriptProperties();
    if (saved.getProperty('key')) return {error: 'claimed'};
    const seed = Array.from({length: 4}, () => Utilities.getUuid()).join('');
    const key = sha_(seed);
    saved.setProperty('key', key);
    return {v: 1, key: key};
  } catch (failure) {
    return {error: 'busy'};
  } finally {
    lock.releaseLock();
  }
}

// The answer passes through a web address, so only the Mac's key can open it.
function lend_(key, nonce) {
  const token = ScriptApp.getOAuthToken();
  let mask = '';
  for (let i = 0; mask.length < 2 * token.length; i++) mask += sign_('token:' + nonce + ':' + i, key);
  const sealed = hex_(Array.from(token, (c, i) => c.charCodeAt(0) ^ parseInt(mask.slice(2 * i, 2 * i + 2), 16)));
  return {v: 1, nonce: nonce, sealed: sealed, mac: sign_('sealed:' + nonce + ':' + sealed, key)};
}

function sha_(text) {
  return hex_(Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, text));
}

function hex_(bytes) {
  return bytes.map(b => ('0' + (b & 255).toString(16)).slice(-2)).join('');
}

function sign_(text, key) {
  return hex_(Utilities.computeHmacSha256Signature(text, key));
}

function same_(a, b) {
  if (typeof b !== 'string' || a.length !== b.length) return false;
  let difference = 0;
  for (let i = 0; i < a.length; i++) difference |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return difference === 0;
}

function drive_(method, path, payload, headers) {
  const options = {
    method: method, muteHttpExceptions: true, followRedirects: false,
    headers: Object.assign({Authorization: 'Bearer ' + ScriptApp.getOAuthToken()}, headers),
  };
  if (payload) {
    options.contentType = 'application/json; charset=UTF-8';
    options.payload = JSON.stringify(payload);
  }
  const response = UrlFetchApp.fetch(API + path, options), code = response.getResponseCode();
  if (code === 200 || code === 404) return {code: code, response: response};
  const error = new Error('Drive');
  error.limited = code === 429 || code >= 500 ||
      code === 403 && /rate_?limit_?exceeded/i.test(response.getContentText());
  throw error;
}

// Never create a second folder on an unclear answer. The Mac refuses to guess.
function folder_(saved) {
  const known = saved.getProperty('folder');
  if (known) {
    const found = drive_('get', 'drive/v3/files/' + known + '?fields=id,trashed');
    if (found.code === 200 && !JSON.parse(found.response.getContentText()).trashed) return known;
  }
  const query = encodeURIComponent("name='" + FOLDER + "' and mimeType='" + FOLDER_TYPE +
      "' and 'root' in parents and trashed=false");
  const listed = drive_('get', 'drive/v3/files?fields=files(id)&q=' + query);
  if (listed.code !== 200) throw new Error('Drive');
  const files = JSON.parse(listed.response.getContentText()).files;
  let id = files.length ? files[0].id : null;
  if (!id) {
    const made = drive_('post', 'drive/v3/files?fields=id', {name: FOLDER, mimeType: FOLDER_TYPE});
    if (made.code !== 200) throw new Error('Drive');
    id = JSON.parse(made.response.getContentText()).id;
  }
  saved.setProperty('folder', id);
  return id;
}

function link_(parent, name) {
  const opened = drive_('post', 'upload/drive/v3/files?uploadType=resumable&fields=' +
      encodeURIComponent(FIELDS),
      {name: name, mimeType: 'application/octet-stream', parents: [parent]},
      {'X-Upload-Content-Type': 'application/octet-stream'});
  const headers = opened.response.getHeaders();
  const field = Object.keys(headers).find(key => key.toLowerCase() === 'location');
  if (opened.code !== 200 || !field) throw new Error('Drive');
  return headers[field];
}
