package local.straplab.phone;

import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.zip.GZIPOutputStream;

import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;
import javax.net.ssl.HttpsURLConnection;

/**
 * An authenticated Mac grants individual upload-only sessions for this Pixel.
 * No Google credentials, file listing, file deletion or cloud receipts for local
 * pruning. The Mac independently downloads and restores the encrypted copy.
 */
final class DriveBackup {
    private static final int MAX_ROWS = 8192;
    private static final int INITIAL_ROWS = 512;
    private static final long INTERVAL = 15 * 60;
    private final ScheduledExecutorService worker = Executors.newSingleThreadScheduledExecutor();
    private final PixelStore store;
    private final ConnectivityManager network;
    private volatile String status = "";
    private volatile String lastGrant = "";
    private long retryAt;

    DriveBackup(PixelStore store, Context context) {
        this.store = store;
        network = context.getSystemService(ConnectivityManager.class);
        worker.scheduleWithFixedDelay(() -> upload(1), INTERVAL, INTERVAL, TimeUnit.SECONDS);
        worker.execute(() -> upload(INITIAL_ROWS));
    }

    static void install(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE drive_slots(id TEXT PRIMARY KEY, expires INTEGER NOT NULL," +
                " url TEXT, fingerprint TEXT NOT NULL UNIQUE, secret BLOB)");
        db.execSQL("CREATE TABLE drive_progress(uploaded INTEGER NOT NULL)");
        db.execSQL("INSERT INTO drive_progress VALUES(0)");
    }

    String status() { return status; }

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
                if (save(store.getWritableDatabase(), grant)) upload(INITIAL_ROWS);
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

    private void upload(int minimum) {
        if (now() < retryAt) return;
        try {
            SQLiteDatabase db = store.getWritableDatabase();
            String slot, target;
            byte[] key;
            long after, expiry;
            try (Cursor row = db.rawQuery("SELECT id,url,secret,uploaded,expires FROM " +
                    "drive_slots,drive_progress WHERE url IS NOT NULL AND expires>? " +
                    "ORDER BY expires,drive_slots.rowid LIMIT 1", new String[]{Long.toString(now() + 60)})) {
                if (!row.moveToFirst()) {
                    status = "\nDrive · waiting for Mac upload slots";
                    return;
                }
                slot = row.getString(0);
                target = row.getString(1);
                key = row.getBlob(2);
                after = row.getLong(3);
                expiry = row.getLong(4);
            }
            try (Cursor pending = db.rawQuery("SELECT 1 FROM frames WHERE seq>? LIMIT 1 OFFSET ?",
                    new String[]{Long.toString(after), Integer.toString(minimum - 1)})) {
                if (!pending.moveToFirst()) {
                    status = "\nDrive · scheduled every 15 min";
                    return;
                }
            }
            if (!online()) {
                status = "\nDrive offline · retry in 15 min";
                return;
            }
            status = "\nDrive · encrypting local frames";
            Chunk chunk = seal(store.source(), key, after, store::cloudBatch);
            if (chunk.count == 0 || expiry <= now() || !online()) {
                status = "\nDrive · waiting for connection or upload slots";
                return;
            }
            // Spend once *before* opening the socket. On a lost response the
            // original frames are sent to a different slot on the next attempt.
            db.execSQL("UPDATE drive_slots SET secret=NULL,url=NULL WHERE id=?", new Object[]{slot});
            status = "\nDrive · uploading encrypted frames";
            send(target, chunk.body);
            db.execSQL("UPDATE drive_progress SET uploaded=?", new Object[]{chunk.through});
            status = "\nDrive uploaded · awaiting Mac restore check";
            if (chunk.count == MAX_ROWS) worker.execute(() -> upload(INITIAL_ROWS));
        } catch (IOException | GeneralSecurityException | JSONException | RuntimeException error) {
            retryAt = now() + INTERVAL;
            status = "\nDrive will retry · local frames retained";
        }
    }

    interface Page {
        List<PixelSync.Frame> read(int limit, long after);
    }

    static final class Chunk {
        final byte[] body;
        final long through;
        final int count;
        Chunk(byte[] body, long through, int count) {
            this.body = body;
            this.through = through;
            this.count = count;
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
        long last = after;
        int count = 0;
        try (GZIPOutputStream zip = new GZIPOutputStream(payload, 16384)) {
            zip.write(("{\"v\":1,\"source\":\"" + source + "\",\"rows\":[")
                    .getBytes(StandardCharsets.UTF_8));
            chunk: while (count < MAX_ROWS) {
                List<PixelSync.Frame> rows = page.read(PixelSync.LIMIT, last);
                for (PixelSync.Frame row : rows) {
                    if (row.seq <= last || (count != 0 && row.seq != last + 1)) break chunk;
                    if (count != 0) zip.write(',');
                    zip.write(row.json().getBytes(StandardCharsets.UTF_8));
                    count++;
                    last = row.seq;
                    if (count == MAX_ROWS) break chunk;
                }
                if (rows.size() < PixelSync.LIMIT) break;
            }
            zip.write(']');
            zip.write('}');
        }
        return new Chunk(count == 0 ? new byte[0] : payload.encrypt(source, key), last, count);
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

    static void verify(byte[] payload, int status, String body) throws JSONException, IOException {
        if ((status != 200 && status != 201)
                || !hash(payload).equalsIgnoreCase(new JSONObject(body).getString("sha256Checksum"))) {
            throw new IOException("Upload receipt unavailable");
        }
    }

    private static void send(String target, byte[] payload) throws IOException, JSONException {
        HttpsURLConnection http = (HttpsURLConnection)checkUrl(target).toURL().openConnection();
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
            int code = http.getResponseCode();
            if (code != 200 && code != 201) throw new IOException("Upload incomplete");
            verify(payload, code, MacClient.read(http.getInputStream(), 65536));
        } finally { http.disconnect(); }
    }
}
