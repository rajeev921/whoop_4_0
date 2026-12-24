package local.straplab.phone;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.util.AtomicFile;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.cert.Certificate;
import java.security.cert.CertificateFactory;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.function.Consumer;

/** A single Wi-Fi listener and authenticated transport for the viewer and recorder. */
final class MacClient {
    static final int LIMIT = ReverseSession.LIMIT;
    private static MacClient instance;
    static synchronized MacClient shared(Context context) {
        if (instance == null) instance = new MacClient(context.getApplicationContext());
        return instance;
    }

    private final Context context;
    private final SharedPreferences preferences;
    private final AtomicFile report;

    private volatile PixelListener receiver;
    private final ExecutorService syncWorker = Executors.newSingleThreadExecutor();
    private final PixelSync.Reports<ReverseSession> reports = new PixelSync.Reports<>();
    private final Handler main = new Handler(Looper.getMainLooper());
    private Runnable viewer;
    private String mode = "off";
    private Consumer<String> callback;
    private int generation;
    private boolean running;
    // Handler time stands still while the phone sleeps. A strap packet that wakes
    // it anyway starts a due sync, instead of a wakeup of its own later.
    private volatile long dueAt;
    // Below the 15 s in which RecorderStats counts a sync as recent.
    static final long SYNC = 5000, QUIET_SYNC = 12_000;
    private final Runnable tick = this::replicate;
    private final Runnable offline = () -> {
        if (callback != null) callback.accept("offline");
    };

    // Lifecycle and role state are owned by the main looper. Socket IO, packet
    // compression and database transactions never run on the UI/BLE thread.
    private void ensureListener() {
        if (receiver == null) receiver = new PixelListener(context, () -> main.post(() -> {
            if (viewer != null) viewer.run();
            if (receiver != null) schedule(0);
        }));
    }

    void start(Runnable changed) {
        viewer = changed;
        ensureListener();
        schedule(0);
    }

    void stop() {
        viewer = null;
        if (!running && "off".equals(mode)) closeListener();
    }

    private void closeListener() {
        main.removeCallbacks(tick);
        PixelListener current = receiver;
        receiver = null;
        if (current != null) current.close();
    }

    void recording(String next, Consumer<String> role) {
        callback = "off".equals(next) ? null : role;
        // A replacement service can inherit the same claim while needing
        // its own offline timer and a fresh authenticated handoff reply.
        if (mode.equals(next) && callback == null) return;
        mode = next;
        generation++;
        main.removeCallbacks(offline);
        if (callback != null) {
            ensureListener();
            main.postDelayed(offline, 15000);
        }
        // Even when stopping, try to release the lease on a connected session.
        schedule(0);
    }

    private void schedule(long delay) {
        main.removeCallbacks(tick);
        dueAt = 0;
        if (!running && receiver != null) {
            dueAt = SystemClock.elapsedRealtime() + delay;
            main.postDelayed(tick, delay);
        }
    }

    /** Any thread, about once a second while the strap is sending. */
    void awake() {
        long due = dueAt;
        if (due == 0 || SystemClock.elapsedRealtime() < due) return;
        dueAt = 0;
        main.post(() -> schedule(0));
    }

    /** Milliseconds to the next sync. Slower only while nobody looks, here or on the Mac. */
    static long delay(String mode, boolean viewer, boolean uploaded, PixelSync.Reply reply) {
        if (reply != null && reply.more) return 50;
        if ("claim".equals(mode) || (reply != null && "wait".equals(reply.role))) return 400;
        if (viewer && "live".equals(mode)) return 2000;
        if ("off".equals(mode) && !uploaded && reply != null && reply.rows.isEmpty()) return 15000;
        return "live".equals(mode) && !viewer && reply != null && reply.quiet ? QUIET_SYNC : SYNC;
    }

    private void replicate() {
        dueAt = 0;
        PixelListener current = receiver;
        if (current == null || running) return;
        ReverseSession link = current.connected();
        if (link == null || !paired()) {
            if (viewer == null && "off".equals(mode)) closeListener();
            return; // Authentication or reconnection triggers a fresh attempt.
        }
        int ticket = generation;
        String requestMode = mode;
        running = true;
        syncWorker.execute(() -> {
            PixelStore store = null;
            try {
                store = PixelStore.get(context);
                PixelSync.Request batch = store.request(requestMode, reports, link);
                boolean uploaded = batch.sentThrough > batch.previousAck;
                String body = link.sync(credential(), batch.body);
                PixelSync.Reply reply = store.accept(batch, body);
                store.stats.synced(SystemClock.elapsedRealtime(), link.syncUploaded, link.syncDownloaded);
                reports.accept(link, reply.drive, reply.usedAccepted);
                reports.comparison = reply.comparison;
                reports.power = reply.power;
                reports.powerDetails = reply.powerDetails;
                reports.audit = reply.audit;
                reports.rests = reply.rests;
                if (reply.movement != null) store.motionSummary(reply.movement, reply.since);
                reports.workouts = store.workoutsCopied(reports.workouts, batch.workouts, reply);
                main.post(() -> complete(ticket, reply, uploaded));
            } catch (IOException | JSONException | RuntimeException error) {
                try {
                    if (store != null) {
                        store.stats.count(RecorderStats.Count.SYNC_ERRORS);
                        store.syncError(error);
                    }
                    // The Mac closes rejected SYNC sessions, unlike REPORT/PIN retries.
                    if (error instanceof IOException) current.discard(link);
                } finally {
                    // Even a failed store open must release the running latch.
                    main.post(() -> complete(ticket, null, false));
                }
            }
        });
    }

    private void complete(int ticket, PixelSync.Reply reply, boolean uploaded) {
        running = false;
        if (ticket != generation) {
            schedule(0);
        } else if (viewer == null && "off".equals(mode)) {
            closeListener();
        } else {
            long delay = delay(mode, viewer != null, uploaded, reply);
            schedule(delay);
            if (reply != null && callback != null) {
                main.removeCallbacks(offline);
                main.postDelayed(offline, 10_000 + Math.max(SYNC, delay));
                callback.accept(reply.role);
            }
        }
    }

    boolean connected() {
        PixelListener current = receiver;
        return current != null && current.connected() != null;
    }

    String addressHint() {
        PixelListener current = receiver;
        String address = current == null ? null : current.address();
        return address == null ? "Waiting for private Wi-Fi." : "Phone Wi-Fi address · " + address;
    }

    private MacClient(Context app) {
        context = app;
        preferences = app.getSharedPreferences("private-mac", Context.MODE_PRIVATE);
        report = new AtomicFile(new File(app.getNoBackupFilesDir(), "report.json"));
    }

    boolean paired() { return preferences.getBoolean("paired", false); }

    boolean awaitingReceipt() { return preferences.getBoolean("pending", false); }

    private String credential() throws IOException {
        String stored = preferences.getString("key", null);
        if (stored != null && stored.matches("[0-9a-f]{64}")) return stored;
        byte[] bytes = new byte[32];
        new SecureRandom().nextBytes(bytes);
        StringBuilder key = new StringBuilder(64);
        for (byte b : bytes) {
            key.append(Character.forDigit((b & 255) >>> 4, 16));
            key.append(Character.forDigit(b & 15, 16));
        }
        // Persist before the one-time pairing exchange, including across rotation.
        if (!preferences.edit().putString("key", key.toString()).commit()) throw new IOException();
        return key.toString();
    }

    static String hostname(Context app) throws IOException {
        String lines = read(app.getAssets().open("hosts.txt"), 2048);
        for (String line : lines.split("\\s+")) {
            if (line.matches("https://[a-zA-Z0-9-]+[.]local:[0-9]+")) {
                return line.substring(8, line.lastIndexOf(':'));
            }
        }
        throw new IOException("Missing Mac name");
    }

    static String serviceName(Context app) throws IOException {
        // The build produces a resource-only APK, without generated R.java.
        int id = app.getResources().getIdentifier("strap_ca", "raw", app.getPackageName());
        if (id == 0) throw new IOException("Missing Mac certificate");
        try (InputStream input = app.getResources().openRawResource(id)) {
            Certificate cert = CertificateFactory.getInstance("X.509").generateCertificate(input);
            byte[] fingerprint = MessageDigest.getInstance("SHA-256").digest(cert.getEncoded());
            StringBuilder name = new StringBuilder("StrapLab-");
            for (int i = 0; i < 8; i++) {
                name.append(Character.forDigit((fingerprint[i] & 255) >>> 4, 16));
                name.append(Character.forDigit(fingerprint[i] & 15, 16));
            }
            return name.toString();
        } catch (GeneralSecurityException error) {
            throw new IOException(error);
        }
    }

    static String read(InputStream source, int maxBytes) throws IOException {
        try (InputStream input = source; ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] buf = new byte[8192];
            int n;
            while ((n = input.read(buf)) != -1) {
                if (n > maxBytes - out.size()) throw new IOException();
                out.write(buf, 0, n);
            }
            return new String(out.toByteArray(), StandardCharsets.UTF_8);
        }
    }

    String fetch(int span, String code) throws IOException, JSONException {
        PixelListener current = receiver;
        if (current == null) throw new IOException("Mac connection stopped");
        String key = credential();
        ReverseSession link = current.await();
        // Keep only a receipt flag, never the one-time code. On app restart a
        // credential check can settle an interrupted pairing transaction.
        if (code != null && !preferences.edit().putBoolean("pending", true).commit()) {
            throw new IOException("Could not save credentials");
        }
        for (int attempt = 0; ; attempt++) {
            try {
                String value = link.report(key, span, attempt == 0 ? code : null);
                String checked = validated(value);
                if (!paired() || awaitingReceipt()) {
                    preferences.edit().putBoolean("paired", true).putBoolean("pending", false).apply();
                    main.post(() -> schedule(0));
                }
                return checked;
            } catch (ReverseSession.Rejected denied) {
                if (denied.code != 503) {
                    SharedPreferences.Editor state = preferences.edit().putBoolean("pending", false);
                    if ((code == null || attempt != 0) && (denied.code == 401 || denied.code == 403)) {
                        state.putBoolean("paired", false);
                    }
                    state.apply();
                }
                throw denied;
            } catch (IOException lost) {
                current.discard(link);
                if (attempt != 0) throw lost;
                // The first reply may have been lost. Only retry with the
                // persisted key, never replay a potentially spent PIN.
                link = current.await();
            }
        }
    }

    private static String validated(String text) throws JSONException {
        JSONObject r = new JSONObject(text);
        if (!Double.isFinite(r.getDouble("now")) || r.optBoolean("demo", false)) {
            throw new JSONException("Invalid report");
        }
        for (String k : new String[]{"hr", "rr", "battery"}) r.getJSONObject(k).getJSONArray("points");
        r.getJSONObject("counts");
        r.getJSONObject("trend");
        JSONObject coach = r.getJSONObject("coach");
        coach.getJSONObject("current");
        coach.getJSONObject("today").getJSONObject("sleep").getJSONArray("stages");
        coach.getJSONArray("week");
        return text;
    }

    String cached() {
        try {
            return validated(read(report.openRead(), LIMIT));
        } catch (IOException | JSONException unavailable) {
            return null;
        }
    }

    void save(String value) throws IOException {
        // Called only after both native validation and successful rendering.
        FileOutputStream out = report.startWrite();
        try {
            out.write(value.getBytes(StandardCharsets.UTF_8));
            report.finishWrite(out);
        } catch (IOException failure) {
            report.failWrite(out);
            throw failure;
        }
    }
}
