package local.straplab.phone;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URL;
import java.security.cert.Certificate;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.zip.GZIPInputStream;
import javax.crypto.AEADBadTagException;
import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;
import javax.net.ssl.HttpsURLConnection;

import org.json.JSONArray;
import org.json.JSONObject;

/** Host test uses Android SDK classes and android-json. No network or accounts. */
public final class DriveBackupTest {
    private static void check(boolean pass) {
        if (!pass) throw new AssertionError();
    }

    private static class FakeUpload extends HttpsURLConnection {
        final String body;
        final int code;
        boolean closed;
        boolean early;
        FakeUpload(String body, int code) throws Exception {
            super(new URL("https://www.googleapis.com/upload/drive/v3/files"));
            this.body = body;
            this.code = code;
        }
        public void connect() {}
        public void disconnect() { closed = true; }
        public boolean usingProxy() { return false; }
        public String getCipherSuite() { return null; }
        public Certificate[] getLocalCertificates() { return null; }
        public Certificate[] getServerCertificates() { return null; }
        public int getResponseCode() { return code; }
        public String getHeaderField(String key) { return key.equals("Retry-After") ? "119" : null; }
        public OutputStream getOutputStream() throws IOException {
            if (early) throw new IOException("early close");
            return new ByteArrayOutputStream();
        }
        public InputStream getErrorStream() {
            return new ByteArrayInputStream(body.getBytes(StandardCharsets.UTF_8));
        }
        public InputStream getInputStream() { return getErrorStream(); }
    }

    private static void failures() throws Exception {
        String denied = "{\"error\":{\"message\":\"private\",\"errors\":[{\"reason\":\"rateLimitExceeded\"}]}}";
        for (boolean early : new boolean[]{true, false}) {
            FakeUpload http = new FakeUpload(denied, 403);
            http.early = early;
            try {
                DriveBackup.send(http, new byte[8]);
                throw new AssertionError("rate-limited request accepted");
            } catch (DriveBackup.UploadFailure failure) {
                check(failure.code == 403 && failure.reason == DriveBackup.Reason.RATE);
                check(failure.after == 119 && http.closed && !http.getInstanceFollowRedirects());
                check(!failure.toString().contains("private"));
            }
        }
        for (int code : new int[]{403, 429}) {
            DriveBackup.UploadFailure held = new DriveBackup.UploadFailure(code,
                    "{\"error\":{\"errors\":[{\"reason\":\"userRateLimitExceeded\"}]}}", "300");
            check(held.reason == DriveBackup.Reason.RATE && held.after == 300);
        }
        check(DriveBackup.classify(403, denied.replace("rateLimit", "storageQuota"))
                == DriveBackup.Reason.STORAGE);
        check(DriveBackup.classify(403, denied.replace("rateLimitExceeded", "domainPolicy"))
                == DriveBackup.Reason.ACCESS);
        check(DriveBackup.classify(403, denied.replace("rateLimit", "dailyLimit"))
                == DriveBackup.Reason.DAILY);
        check(DriveBackup.classify(403, denied.replace("rateLimit", "unknown"))
                == DriveBackup.Reason.REJECTED);
        check(DriveBackup.classify(403, "rateLimitExceeded") == DriveBackup.Reason.REJECTED);
        check(DriveBackup.classify(403, denied + " ".repeat(8192)) == DriveBackup.Reason.REJECTED);
        check(DriveBackup.classify(429, "") == DriveBackup.Reason.RATE);
        check(DriveBackup.retryAfter("Thu, 1 Jan 1970 00:01:50 GMT", 10) == 100);
        check(DriveBackup.retryAfter("bad", 10) == 0);
        check(DriveBackup.delay(DriveBackup.Reason.RATE, 0) == 60);
        check(DriveBackup.delay(DriveBackup.Reason.RATE, 1) == 120);
        check(DriveBackup.delay(DriveBackup.Reason.RATE, 2) == 240);
        check(DriveBackup.delay(DriveBackup.Reason.RATE, 3) == 480);
        check(DriveBackup.delay(DriveBackup.Reason.CONNECTION, 0) == 30);
        check(DriveBackup.remainingHold(1200, 1000) == 200);
        check(DriveBackup.remainingHold(1200, 1200) == 0);
        check(DriveBackup.remainingHold(1200, 1300) == 0);
        check(DriveBackup.remainingHold(86401, 1) == 86400);
        check(DriveBackup.remainingHold(Long.MAX_VALUE, 1) == 0);
        check(DriveBackup.delay(DriveBackup.Reason.RATE, 50) == 900);
        check(DriveBackup.delay(DriveBackup.Reason.ACCESS, 0) == 3600);
        DriveBackup.Retry retry = new DriveBackup.Retry();
        ScheduledThreadPoolExecutor worker = new ScheduledThreadPoolExecutor(1);
        ScheduledThreadPoolExecutor backlog = new ScheduledThreadPoolExecutor(1);
        try {
            DriveBackup.Retry pace = new DriveBackup.Retry();
            int[] uploads = {0};
            long start = System.currentTimeMillis()/1000;
            pace.continueBacklog(backlog, () -> uploads[0]++);
            pace.continueBacklog(backlog, () -> uploads[0]++);
            check(!pace.newGrant() && pace.at >= start+60 && backlog.getQueue().size()==1);
            backlog.getQueue().peek().run();
            check(uploads[0]==1 && pace.at==0);
        } finally { backlog.shutdownNow(); }
        try {
            int[] calls = {0};
            retry.schedule(worker, 60, () -> calls[0]++);
            retry.schedule(worker, 3, () -> calls[0]++);
            check(retry.at > 0 && worker.getQueue().size() == 1);
            // Advance the pending one-shot task without a wall-clock sleep.
            Runnable timer = worker.getQueue().iterator().next();
            timer.run();
            check(retry.at == 0 && calls[0] == 1);
            retry.schedule(worker, 30, () -> calls[0]++, DriveBackup.Reason.EXPIRED);
            Runnable stale = worker.getQueue().peek();
            check(retry.newGrant() && retry.at == 0);
            retry.schedule(worker, 300, () -> calls[0]++, DriveBackup.Reason.RATE);
            check(!retry.newGrant());
            stale.run();
            check(retry.at > 0 && calls[0] == 1);
            DriveBackup.Retry resumed = new DriveBackup.Retry();
            long now = System.currentTimeMillis() / 1000;
            long remaining = DriveBackup.remainingHold(retry.at, now + 90);
            check(remaining >= 208 && remaining <= 210);
            resumed.schedule(worker, remaining, () -> calls[0]++, DriveBackup.Reason.RATE);
            check(!resumed.newGrant());
            resumed.schedule(worker, 1, () -> calls[0]++);
            check(resumed.at >= now + 208 && calls[0] == 1);
        } finally { worker.shutdownNow(); }
    }

    private static void directSchedule() throws Exception {
        long now = 1_000_000;
        // The Mac's last sync is no input. With coverage a minute old, a full
        // file still goes now and a partial one waits only until the hour.
        check(!DriveBackup.held(now - 60, true, now));
        check(DriveBackup.held(now - 60, false, now));
        check(DriveBackup.held(now - 60, false, now + 3539)
                && !DriveBackup.held(now - 60, false, now + 3540));
        // Never covered, or a clock that moved back, is due at once.
        check(!DriveBackup.held(0, false, now) && !DriveBackup.held(now + 1, false, now));
        check(!DriveBackup.held(now + 86400, false, now));
        ScheduledThreadPoolExecutor timers = new ScheduledThreadPoolExecutor(1);
        try {
            for (DriveBackup.Reason reason : DriveBackup.Reason.values()) {
                DriveBackup.Retry hold = new DriveBackup.Retry();
                hold.schedule(timers, 60, () -> { }, reason);
                check(!hold.pacing());
                boolean limit = reason == DriveBackup.Reason.RATE || reason == DriveBackup.Reason.DAILY
                        || reason == DriveBackup.Reason.SERVICE;
                check(hold.retryManual() == !limit && (hold.at == 0) == !limit);
            }
            // A backlog's own one minute pace is already the fastest path.
            DriveBackup.Retry pace = new DriveBackup.Retry();
            pace.continueBacklog(timers, () -> { });
            check(pace.pacing() && !pace.retryManual());
            check(!new DriveBackup.Retry().pacing() && !new DriveBackup.Retry().retryManual());
        } finally { timers.shutdownNow(); }
        for (int code : new int[]{308, 200, 201, 404, 410, 400, 401, 403, 408}) {
            FakeUpload http = new FakeUpload("", code) {
                public String getHeaderField(String key) { return null; }
            };
            boolean finished = code == 200 || code == 201 || code == 404 || code == 410;
            check(DriveBackup.usable(http) == !finished && http.closed);
            check(http.getRequestMethod().equals("PUT") && !http.getInstanceFollowRedirects());
            check("bytes */*".equals(http.getRequestProperty("Content-Range")));
        }
        FakeUpload partial = new FakeUpload("", 308) {
            public String getHeaderField(String key) { return key.equals("Range") ? "bytes=0-9" : null; }
        };
        check(!DriveBackup.usable(partial));
        for (int code : new int[]{429, 500, 503}) {
            try {
                DriveBackup.usable(new FakeUpload("", code));
                throw new AssertionError("failed status query accepted");
            } catch (DriveBackup.UploadFailure stopped) {
                check(stopped.code == code && stopped.after == 119);
            }
        }
    }

    private static JSONObject open(byte[] body, byte[] key) throws Exception {
        return new JSONObject(new String(plain(body, key), StandardCharsets.UTF_8));
    }

    private static byte[] plain(byte[] body, byte[] key) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, new SecretKeySpec(key, "AES"),
                new GCMParameterSpec(128, body, 32, 12));
        byte[] zip = cipher.doFinal(body, 44, body.length - 44);
        try (GZIPInputStream input = new GZIPInputStream(new ByteArrayInputStream(zip))) {
            return input.readAllBytes();
        }
    }

    public static void main(String[] args) throws Exception {
        failures();
        directSchedule();
        final String base = "https://www.googleapis.com/upload/drive/v3/files";
        final String slot = base + "?upload_id=synthetic_1&fields=id%2Csha256Checksum&uploadType=resumable";
        DriveBackup.checkUrl(slot);
        DriveBackup.checkUrl(slot + "&session_crd=abc-123%2Fdef");
        DriveBackup.checkUrl(base + "?uploadType=resumable&upload_id=synthetic_2");
        for (String invalid : new String[]{slot.replace("https", "http"),
                slot.replace("www.", "test@www."), slot.replace(".com", ".com.invalid"),
                slot.replace("/files?", "/files/../files?"), slot + "#extra",
                slot + "&upload_id=second", slot + "&other=false", slot.replace("resumable", "media"),
                slot.replace("synthetic_1", "")}) {
            try {
                DriveBackup.checkUrl(invalid);
                throw new AssertionError("Invalid origin or upload URL accepted");
            } catch (IllegalArgumentException expected) { }
        }
        String source = "0123456789abcdef0123456789abcdef";
        byte[] key = new byte[32];
        DriveBackup.Page frames = (limit, after) -> {
            check(limit <= 128);
            ArrayList<PixelSync.Frame> page = new ArrayList<>();
            for (long i = after + 1; i <= Math.min(after + limit, 8300); ++i) {
                page.add(new PixelSync.Frame(i, 1797000000000L + i, "hr", new byte[]{0, 75}));
            }
            return page;
        };
        DriveBackup.Chunk first = DriveBackup.seal(source, key, 0, frames);
        check(first.count == 8192 && first.first == 1 && first.through == 8192);
        check(source.equals(new String(first.body, 0, 32, StandardCharsets.US_ASCII)));
        JSONObject restored = open(first.body, key);
        check(restored.getInt("v") == 1 && source.equals(restored.getString("source")));
        JSONArray rows = restored.getJSONArray("rows");
        check(rows.length() == 8192 && rows.getJSONArray(8191).getInt(0) == 8192);
        check(rows.getJSONArray(0).getString(3).equals("AEs="));
        DriveBackup.Chunk next = DriveBackup.seal(source, key, first.through, frames);
        check(next.count == 108 && next.first == 8193 && next.through == 8300);
        check(open(next.body, key).getJSONArray("rows").getJSONArray(0).getInt(0) == 8193);
        check(!Arrays.equals(Arrays.copyOfRange(first.body,32,44),Arrays.copyOfRange(next.body,32,44)));
        check(DriveBackup.seal(source, key, 0, (n, id) -> Collections.emptyList()).body.length == 0);
        String receipt = "{\"sha256Checksum\":\"" + DriveBackup.hash(first.body) + "\"}";
        DriveBackup.verify(first.body, 200, receipt);
        DriveBackup.verify(first.body, 201, receipt);
        check(DriveBackup.send(new FakeUpload(receipt, 201), first.body) == 201);
        for (int code : new int[]{404, 410}) {
            try {
                DriveBackup.verify(first.body, code, "");
                throw new AssertionError("Expired session accepted");
            } catch (DriveBackup.ExpiredSession expected) { }
        }
        try {
            DriveBackup.verify(first.body, 503, "");
            throw new AssertionError("Backend failure accepted");
        } catch (DriveBackup.UploadFailure expected) { check(expected.code == 503); }
        // A long run of waveforms must split before the Mac decompression ceiling.
        byte[] large = new byte[8196];
        DriveBackup.Page big = (limit, after) -> {
            ArrayList<PixelSync.Frame> page = new ArrayList<>();
            for (long i = after + 1; i <= Math.min(after + limit, 2600); i++) {
                page.add(new PixelSync.Frame(i, 1797000000000L + i, "data", large));
            }
            return page;
        };
        DriveBackup.Chunk part = DriveBackup.seal(source, key, 0, big);
        check(part.more && part.count > 0 && part.through < 2600);
        DriveBackup.Chunk rest = DriveBackup.seal(source, key, part.through, big);
        check(!rest.more && rest.through == 2600 && part.count + rest.count == 2600);
        DriveBackup.Chunk gap = DriveBackup.seal(source, key, 0, (n, after) -> Arrays.asList(
                new PixelSync.Frame(8, 100000L, "hr", new byte[]{0, 60}),
                new PixelSync.Frame(11, 120000L, "hr", new byte[]{0, 60})));
        check(gap.more && gap.first == 8 && gap.through == 8);
        try {
            DriveBackup.verify(first.body, 308, receipt);
            throw new AssertionError("Incomplete PUT accepted");
        } catch (IOException expected) { }
        // A file that does not open to the same readings never leaves the phone.
        byte[] inside = java.security.MessageDigest.getInstance("SHA-256").digest(plain(first.body, key));
        DriveBackup.prove(first.body, key, inside);
        for (byte[][] wrong : new byte[][][]{{first.body, key, new byte[32]}, {next.body, key, inside},
                {first.body, new byte[]{1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16}, inside}}) {
            try {
                DriveBackup.prove(wrong[0], wrong[1], wrong[2]);
                throw new AssertionError("Unproven file accepted");
            } catch (java.security.GeneralSecurityException expected) { }
        }
        first.body[47] ^= 1;
        try {
            open(first.body, key);
            throw new AssertionError("Tampered ciphertext accepted");
        } catch (AEADBadTagException expected) { }
        try {
            DriveBackup.verify(first.body, 200, receipt);
            throw new AssertionError("Mismatched upload checksum accepted");
        } catch (IOException expected) { }
        System.out.println("Drive HTTP 403 handling, single retry, encrypted 8192 + 108 frame restore, tamper and checksum gates passed");
    }
}
