package local.straplab.phone;

import android.content.Context;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.security.DigestOutputStream;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.time.ZonedDateTime;
import java.time.format.DateTimeFormatter;
import java.time.format.DateTimeParseException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.List;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.TimeUnit;
import java.util.zip.GZIPInputStream;
import java.util.zip.GZIPOutputStream;

import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;
import javax.net.ssl.HttpsURLConnection;

/**
 * Uploads sealed frames straight to Drive with single-use links issued in
 * advance by the paired Mac. The phone is the primary uploader. Frames the Mac
 * already verified in Drive are not sent again, which saves battery and data.
 */
final class DriveBackup {
    private static final int MAX_ROWS = 8192;
    private static final int INITIAL_ROWS = 512;
    private static final long INTERVAL = 15 * 60;
    private static final int MAX_PLAIN = 24 * 1024 * 1024;
    private static final int MAX_COMPRESSED = 4 * 1024 * 1024;
    private static final int MAX_EXPIRED_RETRIES = 3;
    // Send a file once it is full, or an hour after Drive coverage last moved.
    static final long HOLD = 3600;
    private static final int MAX_DEAD_LINKS = 24;
    // Both only grow, and only from a Drive copy that was read back. An upload may
    // start after them.
    static final String AFTER = "SELECT max(uploaded,coalesce((SELECT max(macBase,through) FROM phone_drive " +
            "WHERE slot=1 AND source=(SELECT source FROM state)),0)) FROM drive_progress";
    private final ScheduledExecutorService worker = Executors.newSingleThreadScheduledExecutor();
    private final PixelStore store;
    private boolean ticking;
    private final ConnectivityManager network;
    private volatile String status = "";
    private volatile String lastGrant = "";
    private final Retry retry = new Retry();
    private final SharedPreferences quota;
    private int failures;
    // Failed requests to the owner's script in a row, kept across restarts with
    // the last success. After that many, links from the Mac bridge the failure.
    private static final int SCRIPT_TRIES = 3;
    private static final long SCRIPT_FRESH = 86400;
    private boolean savedQuota;
    private long lastSuccess;
    // Upload worker only. A manual request sends everything and skips the hold.
    private boolean flush;
    // Immutable snapshots for diagnostics only. No response text or upload URL.
    private volatile long[] outcome = {0, 0, 0};

    DriveBackup(PixelStore store, Context context) {
        this.store = store;
        network = context.getSystemService(ConnectivityManager.class);
        quota = context.getSharedPreferences("drive-backoff", Context.MODE_PRIVATE);
        // The helper apps paused direct uploads and never completed a backup.
        if (quota.getBoolean("taskerEnabled",false) || quota.getBoolean("automateEnabled",false))
            quota.edit().putBoolean("taskerEnabled",false).putBoolean("automateEnabled",false)
                    .putBoolean("taskerReceipt",false).remove("taskerNext").commit();
        worker.execute(this::start);
    }

    private void periodic() {
        // Links arriving meanwhile must not push the next check back.
        if (ticking) return;
        ticking=true;
        worker.schedule(()->{
            ticking=false;
            if (retry.at!=0) return; // the deferred job rearms this timer
            upload(1);
        },INTERVAL,TimeUnit.SECONDS);
    }

    // Only the upload worker touches the hold. It never contains a URL, key,
    // packet or receipt. A restart must not consume a grant during a quota wait.
    private void start() {
        long current = now();
        long until = quota.getLong("until", 0);
        savedQuota = until > 0;
        long remaining = remainingHold(until, current);
        if (remaining > 0) {
            failures = Math.min(6, Math.max(1, quota.getInt("failures", 1)));
            int code = quota.getInt("code", 0) == 429 ? 429 : 403;
            outcome = new long[]{quota.getLong("attempt", current), code, Reason.RATE.id};
            status = "\n" + Reason.RATE.label + " · HTTP " + code;
            retry.schedule(worker, remaining, () -> upload(1), Reason.RATE);
        } else {
            upload(INITIAL_ROWS);
        }
    }

    static long remainingHold(long until, long current) {
        return until > current && until <= current + 86400 ? until - current : 0;
    }

    static void install(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE drive_slots(id TEXT PRIMARY KEY, expires INTEGER NOT NULL," +
                " url TEXT, fingerprint TEXT NOT NULL UNIQUE, secret BLOB)");
        db.execSQL("CREATE TABLE drive_progress(uploaded INTEGER NOT NULL)");
        db.execSQL("INSERT INTO drive_progress VALUES(0)");
    }

    String status() { return status; }

    /** True while this phone gets its own links, so the Mac need not issue any. */
    boolean independent(SQLiteDatabase db) {
        return independent(DriveAccess.load(db) != null && PhoneArchive.secret(db) != null,
                quota.getInt("scriptFailures", 0), quota.getLong("scriptAt", 0), now());
    }

    static boolean independent(boolean ready, int failures, long worked, long current) {
        return ready && failures < SCRIPT_TRIES && worked > 0 && worked <= current
                && current - worked < SCRIPT_FRESH;
    }

    /** Send everything the Mac has not verified yet. A Drive quota hold stays. */
    void backUpNow() {
        worker.execute(()->{
            // Between two files of a backlog the next one already has a timer.
            boolean paced=retry.pacing();
            if (retry.at!=0 && !paced && !retry.retryManual()) return;
            flush=true;
            if (!paced) upload(1);
        });
    }

    /** A partial file waits. Clocks that moved backwards must never postpone a backup. */
    static boolean held(long covered, boolean full, long current) {
        return !full && covered>0 && covered<=current && current-covered < HOLD;
    }

    /** Last time a Drive copy moved forward, by this phone or by the Mac. */
    private long covered(SQLiteDatabase db, long after) {
        long current=now(), at=quota.getLong("baseAt",0);
        if (after>quota.getLong("base",0)) {
            at=current;
            quota.edit().putLong("base",after).putLong("baseAt",at).apply();
        }
        return at;
    }

    long retryAt() { return retry.at; }

    long[] report(long[] counters) {
        long[] result = Arrays.copyOf(counters, 9);
        System.arraycopy(outcome, 0, result, 5, 3);
        result[8] = retryAt();
        return result;
    }

    private static long now() { return System.currentTimeMillis() / 1000; }

    /** Consumed identifiers are harmless receipts. Never return the capability. */
    static List<String> used(SQLiteDatabase db) {
        List<String> result = new ArrayList<>();
        try (Cursor rows = db.rawQuery("SELECT id FROM drive_slots WHERE url IS NULL " +
                "AND expires>? ORDER BY rowid DESC LIMIT 128", new String[]{Long.toString(now())})) {
            while (rows.moveToNext()) result.add(rows.getString(0));
        }
        return result;
    }

    void offer(JSONObject grant) {
        if (grant == null) return;
        String signature = hash(grant.toString().getBytes(StandardCharsets.UTF_8));
        if (signature.equals(lastGrant)) return; // common while receiving paginated Mac history
        lastGrant = signature;
        worker.execute(() -> {
            try {
                SQLiteDatabase db = store.getWritableDatabase();
                boolean fresh = save(db, grant);
                if (DriveAccess.save(db, grant)) {
                    quota.edit().remove("scriptFailures").remove("scriptAt").apply();
                    // Prove a new access at once. Limits set by Drive still hold.
                    if (DriveAccess.load(db) != null && (retry.at == 0 || retry.retryManual())) {
                        failures = 0;
                        flush = true;
                        upload(1);
                        return;
                    }
                }
                store.stats.count(RecorderStats.Count.DRIVE_GRANTS);
                if (fresh) {
                    boolean expired = retry.newGrant();
                    if (expired) failures = 0;
                    // Issuing a pool of grants and uploading on each refill
                    // otherwise compete with the Mac's archive in the same burst.
                    if (expired) upload(1);
                    else if (lastSuccess == 0 || now() - lastSuccess >= 60) upload(INITIAL_ROWS);
                }
            } catch (RuntimeException | JSONException invalid) {
                lastGrant = "";
                status = "\nDrive setup pending · keeping local frames";
            }
        });
    }

    static boolean save(SQLiteDatabase db, JSONObject grant) throws JSONException {
        byte[] key = Base64.getDecoder().decode(grant.getString("key"));
        JSONArray slots = grant.getJSONArray("slots");
        if (key.length != 32 || slots.length() > 128) throw new JSONException("Invalid grant");
        long now = now();
        boolean fresh = false;
        db.beginTransactionNonExclusive();
        try {
            if (grant.has("ownerStamp"))
                PhoneArchive.enrollment(db,grant.getString("ownerStamp"),key);
            db.execSQL("DELETE FROM drive_slots WHERE expires<=?", new Object[]{now});
            for (int i = 0; i < slots.length(); ++i) {
                JSONArray row = slots.getJSONArray(i);
                String id = row.getString(0);
                long expires = row.getLong(1);
                String url = row.getString(2);
                if (expires <= now) continue;
                if (row.length() != 3 || !id.matches("[0-9a-f]{32}")) {
                    throw new JSONException("Invalid upload slot");
                }
                checkUrl(url);
                String fingerprint = hash(url.getBytes(StandardCharsets.UTF_8));
                try (Cursor prior = db.rawQuery("SELECT 1 FROM drive_slots WHERE id=? OR fingerprint=?",
                        new String[]{id, fingerprint})) {
                    if (prior.moveToFirst()) continue;
                }
                db.execSQL("INSERT INTO drive_slots VALUES(?,?,?,?,?)",
                        new Object[]{id, expires, url, fingerprint, key});
                fresh = true;
            }
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
        return fresh;
    }

    private boolean online() {
        Network active = network.getActiveNetwork();
        if (active == null) return false;
        NetworkCapabilities caps = network.getNetworkCapabilities(active);
        return caps != null && caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                && caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED);
    }

    // Only the single upload worker changes the timer. A newly committed
    // grant resolves expiration, never a quota, network or server hold.
    static final class Retry {
        volatile long at;
        private long generation;
        private Reason reason;
        // A backlog can fill many chunks. Share the existing retry gate with
        // the periodic check and incoming grants so neither races the drain.
        // A normal single-chunk upload keeps its existing 15 minute cadence.
        void continueBacklog(ScheduledExecutorService worker, Runnable task) {
            schedule(worker, 60, task);
        }
        boolean newGrant() {
            if (at == 0 || reason != Reason.EXPIRED) return false;
            generation++;
            at = 0;
            return true;
        }
        boolean pacing() { return at!=0 && reason==null; }
        /** The owner asked. Only limits set by Drive itself still apply. */
        boolean retryManual() {
            if (at==0 || reason==null || reason==Reason.RATE || reason==Reason.DAILY
                    || reason==Reason.SERVICE) return false;
            generation++;
            at=0;
            return true;
        }
        void schedule(ScheduledExecutorService worker, long delay, Runnable task) {
            schedule(worker, delay, task, null);
        }
        void schedule(ScheduledExecutorService worker, long delay, Runnable task, Reason cause) {
            if (at != 0) return;
            reason = cause;
            long ticket = ++generation;
            at = now() + delay;
            worker.schedule(() -> {
                if (generation != ticket) return;
                at = 0;
                task.run();
            }, delay, TimeUnit.SECONDS);
        }
    }

    private void retry(Reason reason, int code, long after) {
        long wait = Math.max(after, delay(reason, failures++));
        if (wait < INTERVAL) {
            int spread = reason == Reason.RATE ? 31 : 8;
            wait = Math.min(INTERVAL, wait + ThreadLocalRandom.current().nextInt(spread));
        }
        long current = now();
        outcome = new long[]{current, code, reason.id};
        status = "\n" + reason.label + (code == 0 ? "" : " · HTTP " + code);
        retry.schedule(worker, wait, () -> upload(1), reason);
        if (reason == Reason.RATE) {
            savedQuota = true;
            quota.edit().putLong("until", retry.at).putLong("attempt", current)
                    .putInt("code", code).putInt("failures", failures).commit();
        }
    }

    static long delay(Reason reason, int failures) {
        if (reason == Reason.ACCESS || reason == Reason.STORAGE || reason == Reason.DAILY)
            return 3600;
        if (reason == Reason.LOCAL || reason == Reason.SCRIPT) return INTERVAL;
        long first = reason == Reason.RATE ? 60 : reason == Reason.REJECTED ? 120 : 30;
        return Math.min(INTERVAL, first << Math.min(failures, 5));
    }

    private static final int CHECK_FILES = 3, CHECK_CALLS = 8;
    private long checkAt;

    /**
     * Frees the phone by itself, with or without the Mac. The owner's script reads
     * an upload back from Drive, and only then may its frames go. Every step may
     * fail: the frames stay, and the next check starts where this one ended.
     */
    private void tidy() {
        try {
            SQLiteDatabase db = store.getWritableDatabase();
            long current = now();
            db.beginTransactionNonExclusive();
            try {
                PhoneArchive.advance(db);
                closeGap(db, current);
                db.setTransactionSuccessful();
            } finally { db.endTransaction(); }
            DriveAccess access = DriveAccess.load(db);
            if (access != null && (current >= checkAt || checkAt > current + INTERVAL)) {
                for (int call = 0; call < CHECK_CALLS; call++) {
                    List<PhoneArchive.Upload> due = PhoneArchive.due(db, now(), CHECK_FILES);
                    if (due.isEmpty() || !online()) break;
                    checkAt = now() + INTERVAL; // after a failure
                    List<String> names = new ArrayList<>();
                    for (PhoneArchive.Upload one : due) names.add(one.file);
                    if (!PhoneArchive.checked(db, due, access.check(names, now()))) break;
                    checkAt = 0;
                }
            }
        } catch (IOException | GeneralSecurityException | JSONException | RuntimeException unavailable) {
            // Nothing was proven, so nothing goes.
        }
        try { store.clean(); }
        catch (RuntimeException unavailable) { } // the next check repeats it
    }

    /** The Mac gets as long as the frames stay anyway. Then they go out again through the script. */
    private void closeGap(SQLiteDatabase db, long current) {
        long end = PhoneArchive.through(db), since = quota.getLong("gapSince", 0);
        if (!PhoneArchive.gap(db, end)) {
            if (since != 0) quota.edit().remove("gapSince").remove("gapAt").apply();
        } else if (since == 0 || since > current || quota.getLong("gapAt", -1) != end) {
            quota.edit().putLong("gapSince", current).putLong("gapAt", end).apply();
        } else if (current - since >= PixelRetention.KEEP && independent(db)) {
            PhoneArchive.again(db, end + 1);
        }
    }

    private void upload(int minimum) {
        if (retry.at != 0) return;
        tidy();
        upload(minimum,0);
        if (retry.at==0) periodic();
    }

    private void clearHold() {
        failures=0;
        if (savedQuota) {
            quota.edit().remove("until").remove("attempt").remove("code").remove("failures").apply();
            savedQuota=false;
        }
    }

    private void upload(int minimum, int expired) {
        if (retry.at != 0) return;
        try {
            SQLiteDatabase db = store.getWritableDatabase();
            String slot = null, target = null, file = null;
            byte[] key = null;
            long after = PixelStore.scalar(db, AFTER), expiry = 0;
            long covered = covered(db, after);
            if (!pending(db, after, 1)) {
                flush = false;
                status = "\nDrive · all saved frames are backed up";
                return;
            }
            // A full file goes out at once. The rest of a backlog waits for
            // the next full file, so no link is half used.
            if (!flush && (!pending(db, after, minimum)
                    || held(covered, pending(db, after, MAX_ROWS), now()))) {
                status = "\nDrive · next direct upload within about an hour";
                return;
            }
            if (!online()) {
                retry(Reason.OFFLINE, 0, 0);
                return;
            }
            Exception refused = null;
            DriveAccess access = DriveAccess.load(db);
            if (access != null) {
                try {
                    key = PhoneArchive.secret(db);
                    if (key != null) {
                        DriveAccess.Link link = access.link(now());
                        target = link.url;
                        file = link.name;
                        expiry = now() + 3600;
                        quota.edit().putInt("scriptFailures", 0).putLong("scriptAt", now()).apply();
                    }
                } catch (IOException | JSONException | GeneralSecurityException | RuntimeException failed) {
                    refused = failed;
                    quota.edit().putInt("scriptFailures",
                            Math.min(SCRIPT_TRIES, quota.getInt("scriptFailures", 0) + 1)).apply();
                }
            }
            // The phone cannot prove what goes through a link from the Mac. One failed
            // request is no reason to use it.
            if (refused != null && independent(db)) throw unavailable(refused);
            for (int dead = 0; target == null || slot != null; dead++) {
                try (Cursor row = db.rawQuery("SELECT id,url,secret,expires FROM drive_slots " +
                        "WHERE url IS NOT NULL AND expires>? ORDER BY expires DESC,rowid DESC LIMIT 1",
                        new String[]{Long.toString(now() + 60)})) {
                    if (!row.moveToFirst()) {
                        if (refused != null) throw unavailable(refused);
                        flush = false;
                        status = "\nDrive · waiting for Mac upload slots";
                        return;
                    }
                    slot = row.getString(0);
                    target = row.getString(1);
                    key = row.getBlob(2);
                    expiry = row.getLong(3);
                }
                // Drive can end an unused session early. Ask before spending
                // several megabytes of mobile data on it.
                if (usable(target)) break;
                spend(db, slot);
                store.stats.count(RecorderStats.Count.DRIVE_SPENDS);
                if (dead + 1 >= MAX_DEAD_LINKS) {
                    retry(Reason.EXPIRED, 0, 60);
                    return;
                }
            }
            status = "\nDrive · encrypting local frames";
            Chunk chunk = seal(store.source(), key, after, store::cloudBatch);
            if (chunk.count == 0) return;
            if (expiry <= now() || !online()) {
                retry(expiry <= now() ? Reason.EXPIRED : Reason.OFFLINE, 0, 0);
                return;
            }
            // Spend once *before* opening the socket. On a lost response the
            // original frames are sent to a different slot on the next attempt.
            if (slot != null) spend(db, slot);
            store.stats.count(RecorderStats.Count.DRIVE_SPENDS);
            status = "\nDrive · uploading encrypted frames";
            int code = send(target, chunk.body);
            db.beginTransactionNonExclusive();
            try {
                db.execSQL("UPDATE drive_progress SET uploaded=?", new Object[]{chunk.through});
                // The script can read back only what came through its own link.
                // The Mac checks the others.
                if (file != null) db.execSQL(PhoneArchive.UPLOADED, new Object[]{file, chunk.first,
                        chunk.through, hash(chunk.body), now() + PixelRetention.KEEP - INTERVAL});
                db.execSQL("UPDATE retention_state SET uploadedAt=?", new Object[]{now()});
                db.setTransactionSuccessful();
            } finally { db.endTransaction(); }
            store.stats.count(RecorderStats.Count.DRIVE_RECEIPTS);
            failures = 0;
            lastSuccess = now();
            outcome = new long[]{lastSuccess, code, Reason.SUCCESS.id};
            clearHold();
            status = "\nUpload confirmed by Drive";
            quota.edit().putLong("base", chunk.through).putLong("baseAt", lastSuccess).apply();
            // A request ends with its backlog. New frames always keep arriving,
            // so waiting for an empty queue would skip the hold for good.
            flush &= chunk.more;
            if (chunk.more) retry.continueBacklog(worker, () -> upload(1));
        } catch (ExpiredSession stale) {
            // Stale session URLs can outlive their usable server-side lifetime.
            // Retry a different unused URL without advancing the frame cursor.
            if (expired < MAX_EXPIRED_RETRIES) {
                status = "\nDrive link expired · trying another";
                worker.execute(() -> {
                    upload(minimum, expired + 1);
                    if (retry.at==0) periodic();
                });
            } else {
                retry(Reason.EXPIRED, stale.code, 60);
            }
        } catch (UploadFailure failure) {
            retry(failure.reason, failure.code, failure.after);
        } catch (IOException | GeneralSecurityException | JSONException | RuntimeException error) {
            retry(error instanceof IOException || error instanceof JSONException ?
                    Reason.CONNECTION : Reason.LOCAL, 0, 0);
        }
    }

    private static boolean pending(SQLiteDatabase db, long after, int rows) {
        try (Cursor c = db.rawQuery("SELECT 1 FROM frames WHERE seq>? LIMIT 1 OFFSET ?",
                new String[]{Long.toString(after), Integer.toString(rows - 1)})) {
            return c.moveToFirst();
        }
    }

    private static IOException unavailable(Exception refused) {
        return refused instanceof UploadFailure ? (UploadFailure)refused : new IOException("Script unavailable");
    }

    private static void spend(SQLiteDatabase db, String slot) {
        db.execSQL("UPDATE drive_slots SET secret=NULL,url=NULL WHERE id=?", new Object[]{slot});
    }

    interface Page {
        List<PixelSync.Frame> read(int limit, long after);
    }

    static final class Chunk {
        final byte[] body;
        final long first, through;
        final int count;
        final boolean more;
        Chunk(byte[] body, long first, long through, int count, boolean more) {
            this.body = body;
            this.first = first;
            this.through = through;
            this.count = count;
            this.more = more;
        }
    }

    // Avoid materializing an entire upload as plaintext JSON or copying the
    // compressed buffer. Each query loads at most 128 original frames.
    private static final class Compressed extends ByteArrayOutputStream {
        byte[] encrypt(String source, byte[] key) throws GeneralSecurityException {
            byte[] nonce = new byte[12];
            new SecureRandom().nextBytes(nonce);
            Cipher aes = Cipher.getInstance("AES/GCM/NoPadding");
            aes.init(Cipher.ENCRYPT_MODE, new SecretKeySpec(key, "AES"), new GCMParameterSpec(128, nonce));
            byte[] output = new byte[44 + aes.getOutputSize(count)];
            System.arraycopy(source.getBytes(StandardCharsets.US_ASCII), 0, output, 0, 32);
            System.arraycopy(nonce, 0, output, 32, 12);
            int length = aes.doFinal(buf, 0, count, output, 44);
            if (length != count + 16 || length != output.length - 44) throw new GeneralSecurityException();
            return output;
        }
    }

    static Chunk seal(String source, byte[] key, long after, Page page)
            throws IOException, GeneralSecurityException {
        if (!source.matches("[0-9a-f]{32}") || key.length != 32) throw new IllegalArgumentException();
        Compressed payload = new Compressed();
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        long first = 0, last = after;
        int count = 0, plain = 0;
        boolean more = false;
        try (OutputStream zip = new DigestOutputStream(new GZIPOutputStream(payload, 16384), digest)) {
            zip.write(("{\"v\":1,\"source\":\"" + source + "\",\"rows\":[")
                    .getBytes(StandardCharsets.UTF_8));
            chunk: while (count < MAX_ROWS) {
                List<PixelSync.Frame> rows = page.read(PixelSync.LIMIT, last);
                for (PixelSync.Frame row : rows) {
                    if (row.seq <= last) throw new IllegalArgumentException();
                    byte[] encoded = row.json().getBytes(StandardCharsets.UTF_8);
                    if (count != 0 && (row.seq != last + 1 || plain + encoded.length > MAX_PLAIN
                            || payload.size() >= MAX_COMPRESSED)) {
                        more = true;
                        break chunk;
                    }
                    if (count == 0) first = row.seq;
                    else zip.write(',');
                    zip.write(encoded);
                    plain += encoded.length + 1;
                    count++;
                    last = row.seq;
                    if (count == MAX_ROWS) break chunk;
                }
                if (rows.size() < PixelSync.LIMIT) break;
            }
            zip.write(']');
            zip.write('}');
        }
        byte[] body = count == 0 ? new byte[0] : payload.encrypt(source, key);
        if (count != 0) prove(body, key, digest.digest());
        return new Chunk(body, first, last, count, more || count == MAX_ROWS);
    }

    /** Opens the sealed file again. Later a matching copy in Drive is enough to
     * remove its frames, so what is inside must be right before it leaves. */
    static void prove(byte[] body, byte[] key, byte[] expected) throws IOException, GeneralSecurityException {
        Cipher aes = Cipher.getInstance("AES/GCM/NoPadding");
        aes.init(Cipher.DECRYPT_MODE, new SecretKeySpec(key, "AES"), new GCMParameterSpec(128, body, 32, 12));
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        byte[] part = new byte[16384];
        try (InputStream in = new GZIPInputStream(new ByteArrayInputStream(
                aes.doFinal(body, 44, body.length - 44)), 16384)) {
            for (int n; (n = in.read(part)) > 0; ) digest.update(part, 0, n);
        }
        if (!MessageDigest.isEqual(expected, digest.digest())) throw new GeneralSecurityException("Sealed file differs");
    }

    static URI checkUrl(String value) {
        if (value.length() > 8192) throw new IllegalArgumentException();
        URI uri = URI.create(value);
        if (!"https".equals(uri.getScheme()) || !"www.googleapis.com".equals(uri.getRawAuthority())
                || !"/upload/drive/v3/files".equals(uri.getRawPath()) || uri.getRawFragment() != null
                || uri.getRawQuery() == null) throw new IllegalArgumentException();
        boolean type = false, id = false, fields = false, session = false;
        for (String pair : uri.getRawQuery().split("&", -1)) {
            if (!type && "uploadType=resumable".equals(pair)) type = true;
            else if (!id && pair.matches("upload_id=[A-Za-z0-9._~%+=-]+")) id = true;
            else if (!fields && pair.matches("fields=[A-Za-z0-9,%]+")) fields = true;
            else if (!session && pair.matches("session_crd=[A-Za-z0-9._~%+=/-]+")) session = true;
            else throw new IllegalArgumentException();
        }
        if (!type || !id) throw new IllegalArgumentException();
        return uri;
    }

    static String hash(byte[] bytes) {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(bytes);
            StringBuilder result = new StringBuilder(64);
            for (byte b : digest) {
                result.append(Character.forDigit((b & 255) >>> 4, 16));
                result.append(Character.forDigit(b & 15, 16));
            }
            return result.toString();
        } catch (GeneralSecurityException unavailable) {
            throw new IllegalStateException(unavailable);
        }
    }

    // Stable numeric codes on the authenticated diagnostic channel. The server
    // may include account information in its message. Never render or log it.
    enum Reason {
        SUCCESS(1, "Receipt verified"),
        RATE(2, "Drive rate limit"),
        STORAGE(3, "Drive storage full"),
        ACCESS(4, "Drive permission denied"),
        DAILY(5, "Drive daily limit"),
        REJECTED(6, "Drive rejected the upload"),
        SERVICE(7, "Drive temporarily unavailable"),
        EXPIRED(8, "Upload links expired"),
        OFFLINE(9, "Phone offline"),
        CONNECTION(10, "Connection or receipt unavailable"),
        LOCAL(11, "Local encryption or storage failed"),
        SCRIPT(12, "Your Google script refused the request");

        final int id;
        final String label;
        Reason(int id, String label) { this.id = id; this.label = label; }
    }

    static Reason classify(int code, String body) {
        if (code == 429) return Reason.RATE;
        if (code >= 500) return Reason.SERVICE;
        if (code == 401) return Reason.ACCESS;
        if (code != 403 || body == null || body.length() > 8192) return Reason.REJECTED;
        try {
            JSONObject error = new JSONObject(body).getJSONObject("error");
            for (String field : new String[]{"errors", "details"}) {
                JSONArray errors = error.optJSONArray(field);
                if (errors == null) continue;
                for (int i = 0; i < errors.length(); i++) {
                    JSONObject item = errors.optJSONObject(i);
                    if (item == null) continue;
                    switch (item.optString("reason")) {
                        case "rateLimitExceeded": case "userRateLimitExceeded":
                        case "RATE_LIMIT_EXCEEDED": return Reason.RATE;
                        case "storageQuotaExceeded": return Reason.STORAGE;
                        case "dailyLimitExceeded": return Reason.DAILY;
                        case "insufficientFilePermissions": case "insufficientPermissions":
                        case "appNotAuthorizedToFile": case "domainPolicy":
                        case "accessNotConfigured": case "forbidden": return Reason.ACCESS;
                    }
                }
            }
        } catch (JSONException ignored) { }
        return Reason.REJECTED;
    }

    static long retryAfter(String header, long current) {
        if (header == null || header.length() > 64) return 0;
        if (header.matches("[0-9]{1,10}")) return Math.min(86400, Long.parseLong(header));
        try {
            long seconds = ZonedDateTime.parse(header,
                    DateTimeFormatter.RFC_1123_DATE_TIME).toEpochSecond() - current;
            return Math.min(86400, Math.max(0, seconds));
        } catch (DateTimeParseException invalid) { return 0; }
    }

    static final class ExpiredSession extends IOException {
        final int code;
        ExpiredSession(int code) { this.code = code; }
    }

    static final class UploadFailure extends IOException {
        final int code;
        final Reason reason;
        final long after;
        UploadFailure(Reason reason) {
            this.reason = reason;
            code = 0;
            after = 0;
        }
        UploadFailure(int status, String body, String header) {
            code = status >= 100 && status <= 599 ? status : 0;
            reason = classify(code, body);
            after = retryAfter(header, now());
        }
    }

    static void checkStatus(int status, String body, String header) throws IOException {
        if (status == 404 || status == 410) throw new ExpiredSession(status);
        if (status != 200 && status != 201) throw new UploadFailure(status, body, header);
    }

    static void verify(byte[] payload, int status, String body) throws JSONException, IOException {
        checkStatus(status, body, null);
        if (!hash(payload).equalsIgnoreCase(new JSONObject(body).getString("sha256Checksum"))) {
            throw new IOException("Upload receipt unavailable");
        }
    }

    private static boolean usable(String target) throws IOException {
        return usable((HttpsURLConnection)checkUrl(target).toURL().openConnection());
    }

    /** Empty status query. It sends no recording and does not use up the link.
     * False only for a link that is certainly finished. After an unclear reply
     * the upload itself decides, so this check can never drain the links. */
    static boolean usable(HttpsURLConnection http) throws IOException {
        try {
            http.setInstanceFollowRedirects(false);
            http.setUseCaches(false);
            http.setConnectTimeout(15000);
            http.setReadTimeout(20000);
            http.setRequestMethod("PUT");
            http.setDoOutput(true);
            http.setRequestProperty("Content-Range", "bytes */*");
            http.setFixedLengthStreamingMode(0);
            http.getOutputStream().close();
            int code = http.getResponseCode();
            // 308 without a range is an open, empty session.
            if (code == 308) return http.getHeaderField("Range") == null;
            // Finished or gone. Neither can take a new file.
            if (code == 200 || code == 201 || code == 404 || code == 410) return false;
            String body = "";
            InputStream error = http.getErrorStream();
            if (error != null) {
                try { body = MacClient.read(error, 8192); }
                catch (IOException ignored) { } // preserve HTTP status
            }
            UploadFailure failure = new UploadFailure(code, body, http.getHeaderField("Retry-After"));
            if (failure.reason == Reason.REJECTED || failure.reason == Reason.ACCESS) return true;
            throw failure;
        } finally { http.disconnect(); }
    }

    static int send(String target, byte[] payload) throws IOException, JSONException {
        HttpsURLConnection http = (HttpsURLConnection)checkUrl(target).toURL().openConnection();
        return send(http, payload);
    }

    static int send(HttpsURLConnection http, byte[] payload) throws IOException, JSONException {
        try {
            http.setInstanceFollowRedirects(false);
            http.setUseCaches(false);
            http.setConnectTimeout(15000);
            http.setReadTimeout(60000);
            http.setRequestMethod("PUT");
            http.setDoOutput(true);
            http.setRequestProperty("Content-Type", "application/octet-stream");
            http.setFixedLengthStreamingMode(payload.length);
            try (OutputStream out = http.getOutputStream()) { out.write(payload); }
            catch (IOException interrupted) {
                // A server can reject the upload before the last byte is sent.
                if (http.getResponseCode() < 400) throw interrupted;
            }
            int code = http.getResponseCode();
            if (code != 200 && code != 201) {
                String body = "";
                InputStream error = http.getErrorStream();
                if (error != null) {
                    try { body = MacClient.read(error, 8192); }
                    catch (IOException ignored) { } // preserve HTTP status
                }
                checkStatus(code, body, http.getHeaderField("Retry-After"));
            }
            verify(payload, code, MacClient.read(http.getInputStream(), 65536));
            return code;
        } finally { http.disconnect(); }
    }
}
