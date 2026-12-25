package local.straplab.phone;

import android.content.Context;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;
import android.database.sqlite.SQLiteStatement;
import android.os.Build;
import android.os.SystemClock;
import android.system.ErrnoException;
import android.system.Os;
import android.system.StructStat;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.time.DateTimeException;
import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneId;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.UUID;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Consumer;
import java.util.function.UnaryOperator;

/** App-private, offline-first journal. The DB owns the source identity and both
 * cursors. No preference write or UI refresh can advance either cursor. */
final class PixelStore extends SQLiteOpenHelper {
    // Checked against the packaged manifest by the offline builder.
    private static final int REPORT_BUILD = 54;
    private static final long MIB = 1024L * 1024, DAY = 86400;
    private static final String NAME = "pixel-v1.sqlite";
    private static PixelStore instance;

    static synchronized PixelStore get(Context app) {
        if (instance == null) instance = new PixelStore(app.getApplicationContext());
        return instance;
    }

    private final File database;
    private volatile long radioAt;
    private volatile int radioCode, retry;
    private volatile boolean hasSupplement;
    private volatile long supplementedAt;
    private static final class Comparison {
        final long at, boundary;
        final JSONArray basic, audit, rests;
        Comparison(long at, long boundary, JSONArray basic, JSONArray audit, JSONArray rests) {
            this.at = at;
            this.boundary = boundary;
            this.basic = basic;
            this.audit = audit;
            this.rests = rests;
        }
    }
    private volatile Comparison latestComparison;
    private final AtomicBoolean importingMotion = new AtomicBoolean();

    void sensorState(long at, int code, int wait) {
        radioCode = code;
        retry = wait;
        radioAt = at;
    }

    private int sensorCode() {
        long at = radioAt;
        return at > 0 && SystemClock.elapsedRealtime()-at < 15000 ? radioCode : 0;
    }

    // Only the paired Mac receives these summaries. Reuse an existing analysis
    // while the screen is locked, refreshing at most once per closed window.
    private JSONArray comparison(PixelSync.Reports<ReverseSession> reports) {
        long mono = SystemClock.elapsedRealtime();
        if (!reports.comparison || mono < reports.nextCheck) return null;
        reports.nextCheck = mono + 30000;
        long now = System.currentTimeMillis()/1000;
        try {
            Comparison report = latestComparison;
            if (report==null || report.at/300 != now/300) {
                wellness(now);
                report = latestComparison;
            }
            int code = sensorCode();
            JSONArray result = new JSONArray().put(REPORT_BUILD).put(code).put(code==8 ? retry : 0)
                    .put(hasSupplement && cutoff>0 && now-supplementedAt>=21600);
            if (report!=null && report.boundary==cutoff && report.at<=now && now-report.at<=600) {
                result.put(report.at).put(reports.rests ? report.rests :
                        reports.audit ? report.audit : report.basic);
            }
            return result;
        } catch (RuntimeException unavailable) {
            return null;
        }
    }

    private void publishComparison(JSONObject result, long now, long boundary) throws JSONException {
        JSONArray days = new JSONArray(), audit = new JSONArray(), rests = new JSONArray();
        for (String name : new String[]{"priorDays", "days"}) {
            JSONArray group = result.getJSONArray(name);
            for (int i=name.equals("days") ? 0 : Math.max(0,group.length()-1); i<group.length(); i++) {
                JSONObject day = group.getJSONObject(i);
                JSONArray row = new JSONArray();
                for (String key : new String[]{"date","start","end","restMin","recovery","eligible",
                        "provisional","baselineNights","macMotionMin"}) row.put(day.get(key));
                days.put(row);
                JSONArray details = new JSONArray();
                for (int j=0; j<row.length(); j++) details.put(row.get(j));
                audit.put(details.put(day.getInt("nextBaselineNights")).put(day.getInt("periods"))
                        .put(day.getJSONArray("recoveryInputs")));
                rests.put(PixelSync.withRests(details, day.getJSONArray("episodes")));
            }
        }
        latestComparison = new Comparison(now,boundary,days,audit,rests);
    }

    void motionSummary(JSONArray data, long boundary) {
        if (!hasSupplement || boundary != cutoff || !importingMotion.compareAndSet(false,true)) return;
        analysis.execute(() -> {
            try {
                long now = System.currentTimeMillis()/1000;
                long[][] rows = PixelSync.movementRows(data, boundary, now);
                SQLiteDatabase db = getWritableDatabase();
                db.beginTransactionNonExclusive();
                try {
                    if (boundary != scalar(db,"SELECT since FROM state")) return;
                    db.execSQL("DELETE FROM wellness_mac_motion");
                    try (SQLiteStatement stmt = db.compileStatement(
                            "INSERT INTO wellness_mac_motion VALUES(?,?,?,?)")) {
                        for (long[] row : rows) {
                            stmt.bindLong(1,row[0]);
                            stmt.bindLong(2,row[1]);
                            stmt.bindLong(3,row[2]);
                            stmt.bindLong(4,boundary);
                            stmt.executeInsert();
                        }
                    }
                    db.setTransactionSuccessful();
                } finally {
                    db.endTransaction();
                }
                stats.count(RecorderStats.Count.MAC_MOTION);
                supplementedAt = now;
                wellness.coverageChanged();
                latestComparison = null;
            } catch (RuntimeException | JSONException unavailable) {
                // Optional, bounded cache. Leave the local journal untouched.
            } finally {
                importingMotion.set(false);
            }
        });
    }
    private final SharedPreferences prefs;
    final RecorderStats stats = new RecorderStats(SystemClock.elapsedRealtime());
    final HistoryHold hold = new HistoryHold();
    final PhoneDrain phoneDrain;
    private final DriveBackup drive;
    private final ScheduledExecutorService writer = Executors.newSingleThreadScheduledExecutor();
    private final ExecutorService analysis = Executors.newSingleThreadExecutor();
    private final AtomicBoolean analysing = new AtomicBoolean();
    private static final class ZoneCache {
        final long midnight, completedEnd, epoch;
        final int[] limits, zones;
        final int observed, active, weight;

        ZoneCache(long midnight, long completedEnd, long epoch, int[] limits,
                  int[] zones, int observed, int active, int weight) {
            this.midnight = midnight;
            this.completedEnd = completedEnd;
            this.epoch = epoch;
            this.limits = limits;
            this.zones = zones;
            this.observed = observed;
            this.active = active;
            this.weight = weight;
        }
    }
    private static final class TimelineCache {
        final int span;
        final long step, prefixStart, prefixEnd, epoch;
        final long[] times;
        final int[] bpms;
        final int[] hist;
        final int count, low, high;

        TimelineCache(int span, long step, long prefixStart, long prefixEnd, long epoch,
                      long[] times, int[] bpms, int[] hist, int count, int low, int high) {
            this.span = span;
            this.step = step;
            this.prefixStart = prefixStart;
            this.prefixEnd = prefixEnd;
            this.epoch = epoch;
            this.times = times;
            this.bpms = bpms;
            this.hist = hist;
            this.count = count;
            this.low = low;
            this.high = high;
        }
    }
    private static final int[] ZONE_WEIGHTS = {0, 1, 2, 3, 5, 8};
    private final PixelWellness.Derived derived = new PixelWellness.Derived();
    private final PixelWellness.Summary<JSONObject> wellness = new PixelWellness.Summary<>();
    private final PixelRetention storageView = new PixelRetention();
    private final Object snapshotCacheLock = new Object();
    private ZoneCache zoneCache;
    private TimelineCache timelineCache;
    private final PixelWellness.Waves waves = new PixelWellness.Waves();
    // Writer thread only. Finished minutes wait for the next coverage write.
    private final ExerciseModel.Stream movement = new ExerciseModel.Stream();
    private final List<ExerciseModel.Minute> moved = new ArrayList<>();
    private volatile boolean hasCoverage;
    private volatile boolean hasMinutes;
    private volatile boolean hasHistoryMotion;
    private volatile boolean deferOpenBlock;
    private boolean blockScheduled; // accessed only on writer
    private final ArrayDeque<Reading> queue = new ArrayDeque<>();
    private boolean draining, waiting;
    private final LiveGuard.Trio trio = new LiveGuard.Trio();
    private final AtomicBoolean refreshPending = new AtomicBoolean();
    private volatile int[] thresholds = PixelMetrics.DEFAULT_ZONES;
    private volatile long cutoff;
    private volatile boolean rawAllowed, pulseAllowed;
    private volatile String metrics = "Loading local history…", status = "", warning = "", lost = "";
    private volatile String syncMessage = "";
    private volatile long lastMacSync;
    private volatile String historyMessage = "";
    private volatile boolean historyReady;
    private volatile HistoryReader.Grant grant;
    private long nextPrune;
    // The nightly analysis behind the last report, for the night and stress views.
    private static final class Nightly {
        final long asOf, cutoff;
        final ZoneId zone;
        final int[] limits;
        final PixelWellness result;
        final int corrected;

        Nightly(long asOf, ZoneId zone, int[] limits, long cutoff, PixelWellness result, int corrected) {
            this.asOf = asOf;
            this.zone = zone;
            this.limits = limits;
            this.cutoff = cutoff;
            this.result = result;
            this.corrected = corrected;
        }
    }
    private volatile Nightly nightly;
    // Counts sleep corrections. Raised on the writer after each one.
    private volatile int corrected;
    // The live or paused workout. Replaced only on the writer thread.
    private volatile Workouts.Session openWorkout;
    private volatile boolean copyWorkouts;
    private long searched; // last five-minute slot the finder completed
    private final Workouts.Tail openPulses = new Workouts.Tail();
    private final DayViews.Cache pastDays = new DayViews.Cache();

    private PixelStore(Context app) {
        // Android's default corruption handler can delete a damaged database.
        // Leave the original intact so that it remains recoverable.
        super(app, NAME, null, 2, db -> { throw new IllegalStateException("Recorder needs recovery"); });
        database = app.getDatabasePath(NAME);
        prefs = app.getSharedPreferences("pixel-store-prefs", Context.MODE_PRIVATE);
        phoneDrain = new PhoneDrain(prefs.getString("locked-drain-v1", "[]"),
                value -> prefs.edit().putString("locked-drain-v1", value).apply(), stats, REPORT_BUILD);
        thresholds = loadThresholds(prefs);
        setWriteAheadLoggingEnabled(true);
        drive = new DriveBackup(this, app);
        refresh(0);
    }

    private static int[] loadThresholds(SharedPreferences prefs) {
        String raw = prefs.getString("zones", null);
        if (raw == null) return PixelMetrics.DEFAULT_ZONES;
        String[] parts = raw.split(",");
        if (parts.length != 5) return PixelMetrics.DEFAULT_ZONES;
        int[] parsed = new int[5];
        try {
            for (int i = 0; i < 5; i++) {
                parsed[i] = Integer.parseInt(parts[i]);
            }
            return PixelMetrics.validZones(parsed) ? parsed : PixelMetrics.DEFAULT_ZONES;
        } catch (NumberFormatException bad) {
            return PixelMetrics.DEFAULT_ZONES;
        }
    }

    void setThresholds(int[] next) {
        if (!PixelMetrics.validZones(next)) return;
        int[] copy = next.clone();
        if (Arrays.equals(thresholds, copy)) return;
        thresholds = copy;
        wellness.pulseChanged();
        prefs.edit().putString("zones",
                copy[0] + "," + copy[1] + "," + copy[2] + "," + copy[3] + "," + copy[4]).apply();
    }

    @Override public void onConfigure(SQLiteDatabase db) {
        if (Build.VERSION.SDK_INT >= 30) db.execPerConnectionSQL("PRAGMA synchronous=FULL", null);
        else db.execSQL("PRAGMA synchronous=FULL");
    }

    @Override public void onOpen(SQLiteDatabase db) {
        super.onOpen(db);
        // Keep the existing journal and its version. An app older than 1.41 cannot
        // read the history positions once they are absolute, so do not downgrade.
        // A disabled grant keeps the independently verified interval for re-pairing.
        if (!db.isReadOnly()) {
            db.execSQL("CREATE TABLE IF NOT EXISTS history_access(slot INTEGER PRIMARY KEY," +
                    " since INTEGER NOT NULL, pageLimit INTEGER NOT NULL, cursor INTEGER NOT NULL," +
                    " pending INTEGER NOT NULL, wrap INTEGER NOT NULL," +
                    " previous INTEGER NOT NULL, next INTEGER NOT NULL)");
            boolean across = false;
            try (Cursor column = db.rawQuery("PRAGMA table_info(history_access)", null)) {
                while (column.moveToNext()) across |= "across".equals(column.getString(1));
            }
            if (!across) {
                // Versions before 1.41 saved pages of the enrolled wrap. Keep
                // the same positions, so this phone's verified interval stays.
                db.beginTransactionNonExclusive();
                try {
                    db.execSQL("ALTER TABLE history_access ADD COLUMN across INTEGER NOT NULL DEFAULT 0");
                    for (String column : new String[]{"pageLimit", "cursor", "pending", "previous", "next"})
                        db.execSQL("UPDATE history_access SET " + column + "=" + column + "+wrap*131072 " +
                                "WHERE " + column + ">0 AND " + column + "<wrap*131072");
                    db.setTransactionSuccessful();
                } finally { db.endTransaction(); }
            }
            // History can arrive days late, so sequence order is not time order.
            db.execSQL("CREATE INDEX IF NOT EXISTS frames_by_ms ON frames(ms)");
            PhoneArchive.install(db);
            db.execSQL("CREATE TABLE IF NOT EXISTS retention_state(slot INTEGER PRIMARY KEY," +
                    " checked INTEGER, removed INTEGER, uploadedAt INTEGER, prior INTEGER)");
            db.execSQL("INSERT INTO retention_state SELECT 1,0,0,0,seq-(SELECT count(*) FROM frames)" +
                    " FROM state WHERE NOT EXISTS (SELECT 1 FROM retention_state)");
            cutoff = scalar(db, "SELECT since FROM state");
            grant = readGrant(db);
            // Only collisions need extra storage. Capture the losing source
            // before the per-second upsert, in the same transaction. Both
            // deletion guards remain on the parent sample, including replays.
            db.execSQL("CREATE TABLE IF NOT EXISTS wellness_rr(sec INTEGER,source INTEGER,rr BLOB," +
                    "PRIMARY KEY(sec,source)) WITHOUT ROWID");
            db.execSQL("CREATE TRIGGER IF NOT EXISTS wellness_rr_expire AFTER DELETE ON samples " +
                    "BEGIN DELETE FROM wellness_rr WHERE sec=OLD.sec; END");
            String incoming = rrRank("NEW.");
            db.execSQL("CREATE TRIGGER IF NOT EXISTS wellness_rr_overlap BEFORE INSERT ON samples " +
                    "WHEN length(NEW.rr)>0 BEGIN INSERT INTO wellness_rr(sec,source,rr) " +
                    "SELECT sec,min(" + RR_RANK + "," + incoming + "),CASE WHEN " + RR_RANK +
                    "<" + incoming + " THEN rr ELSE NEW.rr END FROM samples WHERE sec=NEW.sec " +
                    "AND length(rr)>0 AND " + RR_RANK + "<>" + incoming +
                    " ON CONFLICT(sec,source) DO UPDATE SET rr=excluded.rr; END");
        } else grant = null;
        // A live sample is already durable in samples. Remember which derived
        // five-minute summaries need finishing, including across process death.
        deferOpenBlock = false;
        if (!db.isReadOnly()) {
            try {
                db.execSQL(CREATE_PENDING);
                if (scalar(db, NEXT_PENDING) >= 0) writer.execute(() -> scheduleBlock(1));
                deferOpenBlock = true;
            } catch (RuntimeException unavailable) {
                // Older/limited stores can still roll up each sample inline.
                deferOpenBlock = false;
            }
        }
        if (!db.isReadOnly()) {
            try {
                db.execSQL(CREATE_WORKOUTS);
                try (Cursor row = db.rawQuery(OPEN_WORKOUT, null)) {
                    openWorkout = row.moveToFirst() ? session(row) : null;
                }
            } catch (RuntimeException | JSONException unavailable) {
                // Workouts stay unavailable. Recording does not depend on them.
                openWorkout = null;
            }
            try {
                WorkoutCopy.install(db);
                copyWorkouts = true;
            } catch (RuntimeException unavailable) {
                copyWorkouts = false; // recording and workouts go on without a copy
            }
        }
        try {
            db.execSQL("CREATE TABLE IF NOT EXISTS wellness_mac_motion(t INTEGER PRIMARY KEY," +
                    " motion INTEGER, moving INTEGER, boundary INTEGER)");
            hasSupplement = true;
        } catch (RuntimeException unavailable) {
            hasSupplement = false;
        }
        // A rolling cache only. Keep the existing schema, version and cursors
        // compatible with earlier recorders, including a v1 to v2 upgrade.
        try {
            db.execSQL("CREATE TABLE IF NOT EXISTS wellness_motion(slot INTEGER PRIMARY KEY," +
                    " t INTEGER, motion INTEGER, moving INTEGER, paired INTEGER)");
            hasCoverage = true;
        } catch (RuntimeException unavailable) {
            hasCoverage = false;
        }
        try {
            db.execSQL("CREATE TABLE IF NOT EXISTS exercise_minutes(slot INTEGER PRIMARY KEY," +
                    " t INTEGER, windows INTEGER, kind INTEGER, steps INTEGER, gym INTEGER)");
            db.execSQL("CREATE INDEX IF NOT EXISTS exercise_times ON exercise_minutes(t)");
            hasMinutes = true;
        } catch (RuntimeException unavailable) {
            hasMinutes = false;
        }
        try {
            db.execSQL("CREATE TABLE IF NOT EXISTS wellness_history(slot INTEGER PRIMARY KEY," +
                    " t INTEGER, motion INTEGER, moving INTEGER, marks BLOB)");
            hasHistoryMotion = true;
            // Freeze an upgrade-only range. Fresh installs have an empty
            // range forever. A restart can resume only an unfinished slice.
            db.execSQL("CREATE TABLE IF NOT EXISTS wellness_repair(slot INTEGER PRIMARY KEY," +
                    " floor INTEGER, high INTEGER)");
            db.execSQL("INSERT OR IGNORE INTO wellness_repair SELECT 1,max(0,seq-65536),seq FROM state");
            if (scalar(db, "SELECT high-floor FROM wellness_repair") > 0) {
                writer.schedule(this::repairStep, 2, TimeUnit.SECONDS);
            }
        } catch (RuntimeException unavailable) {
            hasHistoryMotion = false;
        }
    }

    @Override public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE state(source TEXT NOT NULL, seq INTEGER, ack INTEGER, " +
                "verified INTEGER, remote INTEGER, since INTEGER)");
        db.execSQL("INSERT INTO state VALUES(?,0,0,0,0,0)",
                new Object[]{UUID.randomUUID().toString().replace("-", "")});
        db.execSQL("CREATE TABLE frames(seq INTEGER PRIMARY KEY, ms INTEGER, channel TEXT, " +
                "size INTEGER, payload BLOB NOT NULL)");
        db.execSQL("CREATE TABLE samples(sec INTEGER PRIMARY KEY, bpm INTEGER, rr BLOB, " +
                "rank INTEGER, charge REAL, localId INTEGER, macId INTEGER)");
        db.execSQL("CREATE TABLE blocks(t INTEGER PRIMARY KEY, observed INTEGER, active INTEGER, " +
                "weight INTEGER, total INTEGER, hrv REAL, pairs INTEGER)");
        DriveBackup.install(db);
    }

    @Override public void onUpgrade(SQLiteDatabase db, int oldVersion, int newVersion) {
        if (oldVersion == 1 && newVersion == 2) {
            DriveBackup.install(db);
            return;
        }
        throw new IllegalStateException("Migration required");
    }

    long since() { return cutoff; }

    boolean canRecordRaw() { return rawAllowed && warning.isEmpty(); }

    boolean canRecordPulse() {
        refresh(3000);
        return pulseAllowed && warning.isEmpty();
    }

    String healthSummary() {
        refresh(0);
        return metrics;
    }

    String sensorSummary() {
        String history = historyMessage;
        return status + syncMessage + drive.status() + warning + lost
                + (history.isEmpty() ? "" : "\n" + history);
    }

    HistoryReader.Grant historyGrant() { return grant; }

    void historyStatus(String message, boolean ready) {
        historyMessage = message == null ? "" : message.trim();
        historyReady = ready && grant != null;
    }

    private static HistoryReader.Grant readGrant(SQLiteDatabase db) {
        try (Cursor row = db.rawQuery("SELECT since,pageLimit,cursor,pending,wrap,previous,next,across " +
                "FROM history_access WHERE slot=1 AND cursor>0 AND since=(SELECT since FROM state)", null)) {
            if (!row.moveToFirst()) return null;
            return new HistoryReader.Grant(row.getLong(0), row.getLong(1), row.getLong(2),
                    row.getLong(3), row.getInt(4), row.getLong(5), row.getLong(6), row.getInt(7) != 0);
        }
    }

    private static HistoryReader.Grant updateGrant(SQLiteDatabase db, HistoryReader.Grant incoming) {
        if (incoming == null || incoming.since != scalar(db, "SELECT since FROM state")) {
            db.execSQL("UPDATE history_access SET cursor=0,pending=0 WHERE cursor<>0");
            return null;
        }
        // The Mac may be several batches behind. Only this Pixel's independent
        // verification can populate previous/next, scoped to this exact archive.
        String same = "since=excluded.since AND pageLimit=excluded.pageLimit AND wrap=excluded.wrap";
        db.execSQL("INSERT INTO history_access(slot,since,pageLimit,cursor,pending,wrap,previous,next,across) " +
                "VALUES(1,?,?,?,?,?,0,0,?) ON CONFLICT(slot) DO UPDATE SET " +
                "since=excluded.since,pageLimit=excluded.pageLimit,cursor=excluded.cursor," +
                "pending=excluded.pending,wrap=excluded.wrap,across=excluded.across," +
                "previous=CASE WHEN " + same + " THEN previous ELSE 0 END," +
                "next=CASE WHEN " + same + " THEN next ELSE 0 END",
                new Object[]{incoming.since, incoming.limit, incoming.cursor, incoming.pending, incoming.wrap,
                        incoming.across ? 1 : 0});
        return readGrant(db);
    }

    void syncError(Exception error) {
        syncMessage = error instanceof RestoreRequired ? "\nRestore the verified archive on the Mac."
                : "\nSync delayed · retaining local frames";
    }

    private static final class Reading {
        final long ms;
        final String channel;
        final byte[] raw, rr;
        final Integer pulse;
        final Number battery;

        Reading(long ms, String channel, byte[] raw, Integer pulse, double[] rr, Number battery) {
            this.ms = ms;
            this.channel = channel;
            this.raw = raw.clone();
            this.pulse = pulse;
            this.rr = PixelMetrics.encode(rr);
            this.battery = battery;
        }
    }

    /** Copies the BLE buffer before returning. A failing disk cannot block BLE
     * callbacks, advance sequence numbers, or evict an older saved frame. */
    void record(long ms, String channel, byte[] raw, Integer bpm, double[] rr, Number battery) {
        if (ms < cutoff || raw == null || raw.length == 0) return;
        synchronized (queue) {
            if (queue.size() >= 2048) {
                lost = "\nRecording gap · storage queue full";
                rawAllowed = pulseAllowed = false;
                return;
            }
            queue.addLast(new Reading(ms, channel, raw, bpm, rr, battery));
            boolean more = trio.more(raw, SystemClock.elapsedRealtime());
            if (draining) return;
            if (more) {
                // The optical packet starts the write. The timer only covers its loss.
                if (!waiting) {
                    waiting = true;
                    writer.schedule(this::drainWaiting, LiveGuard.Trio.WAIT, TimeUnit.MILLISECONDS);
                }
                return;
            }
            draining = true;
        }
        writer.execute(this::drain);
    }

    private void drainWaiting() {
        synchronized (queue) {
            waiting = false;
            if (draining || queue.isEmpty()) return;
            draining = true;
        }
        drain();
    }

    private static void insertFrame(SQLiteStatement stmt, long seq, long ms, String channel, byte[] raw) {
        stmt.clearBindings();
        stmt.bindLong(1, seq);
        stmt.bindLong(2, ms);
        stmt.bindString(3, channel);
        stmt.bindLong(4, raw.length);
        stmt.bindBlob(5, PixelMetrics.pack(raw));
        if (stmt.executeInsert() != seq) throw new IllegalStateException("Frame insert failed");
    }

    /** A true result authorizes the caller to consider a receipt. A crash or
     * failed check can leave a retained batch, never an unverified checkpoint. */
    void saveHistory(HistoryReader.Batch batch, Consumer<Boolean> done) {
        writer.execute(() -> {
            boolean verified = false;
            try {
                verified = commitHistory(batch);
            } catch (RuntimeException | ErrnoException failed) {
                historyStatus("History paused · local verification failed", false);
            }
            done.accept(verified);
            // Its samples can be committed even when verification then fails.
            long first = Long.MAX_VALUE, last = 0;
            for (HistoryReader.Item item : batch.items) {
                if (!"history".equals(item.channel) || item.bpm == null) continue;
                first = Math.min(first, item.sensorMs / 1000);
                last = Math.max(last, item.sensorMs / 1000);
            }
            openPulses.wrote(first, last);
            if (verified && hasHistoryMotion) {
                try {
                    saveHistoryMotion(batch.items, false);
                } catch (RuntimeException unavailable) {
                    // This optional cache must never participate in a receipt or retry.
                }
            }
        });
    }

    // At most 4,320 blocks of 300 one-byte movement flags. The retained
    // per-second marks let independent retries overlap without inflating time.
    private void saveHistoryMotion(List<HistoryReader.Item> items, boolean insideRepair) {
        PixelWellness.HistoryMotion history = new PixelWellness.HistoryMotion();
        for (HistoryReader.Item item : items) {
            if (item.sensorMs > 0 && item.sensorMs >= cutoff) history.accept(item.sensorMs / 1000, item.raw);
        }
        SQLiteDatabase db = getWritableDatabase();
        if (history.blocks().isEmpty()) return;
        db.beginTransactionNonExclusive();
        try {
            for (Map.Entry<Long, byte[]> block : history.blocks().entrySet()) {
                long start = block.getKey(), slot = start / 300 % (15 * 288);
                byte[] saved = null;
                try (Cursor row = db.rawQuery("SELECT marks FROM wellness_history WHERE slot=? AND t=?",
                        args(slot, start))) {
                    if (row.moveToFirst()) saved = row.getBlob(0);
                }
                PixelWellness.Bin b = PixelWellness.HistoryMotion.combine(start, block.getValue(), saved);
                db.execSQL("INSERT INTO wellness_history VALUES(?,?,?,?,?) ON CONFLICT(slot) DO UPDATE SET " +
                        "t=excluded.t,motion=excluded.motion,moving=excluded.moving,marks=excluded.marks " +
                        "WHERE excluded.t>=t", new Object[]{slot, start, b.motion, b.moving, block.getValue()});
            }
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
        // A nested repair has no independent commit and can still roll back.
        if (!insideRepair) stats.count(RecorderStats.Count.HISTORY_MOTION);
        wellness.coverageChanged();
    }

    // Repair missing intervals and recover displaced source-specific beats. No
    // insertion of samples and no changes to frames, identities or receipts.
    private static void repairRR(SQLiteStatement fill, SQLiteStatement overlap, Set<Long> dirty, long seq, long second,
                                 int source, double[] intervals) {
        byte[] rr = PixelMetrics.encode(intervals);
        if (PixelMetrics.lastRR(rr) == null) return;
        fill.bindBlob(1, rr);
        fill.bindLong(2, source);
        fill.bindLong(3, second);
        fill.bindLong(4, seq);
        if (fill.executeUpdateDelete() == 0) {
            overlap.bindLong(1, source);
            overlap.bindBlob(2, rr);
            overlap.bindLong(3, second);
            overlap.bindLong(4, seq);
            overlap.bindLong(5, source);
            if (overlap.executeUpdateDelete() == 0) return;
        }
        dirty.add(second / 300 * 300);
    }

    private static boolean intact(byte[] raw) {
        PulseDecoder decoder = new PulseDecoder();
        List<byte[]> packets = decoder.frames(raw);
        return packets.size() == 1 && Arrays.equals(raw, packets.get(0));
    }

    // Both the Mac's authenticated import (including its history-end proof)
    // and this journal's verified archive range must cover a historical batch.
    // Check every retained record before using any part of it.
    private void repairHistory(SQLiteDatabase db, SQLiteStatement fill, SQLiteStatement overlap, Set<Long> dirty,
                               HistoryReader.Grant active, long seq, byte[] marker) {
        if (active == null || marker.length != 40 || marker[12] != 49 || marker[14] != 2
                || !intact(Arrays.copyOfRange(marker, 8, 40))) return;
        long[] ends = HistoryReader.span(marker, active.wrap);
        if (ends == null) return;
        long start = ends[0], stop = ends[1], count = PulseDecoder.u32(marker, 4);
        if (count < 1 || count > 256 || count >= seq || start <= active.limit || stop <= start
                || stop - start > 14 || stop > active.next) return;
        List<PixelSync.Frame> batch = frames(db, seq - count - 1, seq - 1, (int)count);
        if (batch.size() != count) return;
        List<HistoryReader.Item> items = new ArrayList<>();
        for (PixelSync.Frame f : batch) {
            if (f.time < active.since || !intact(f.raw)) return;
            if ("history-event".equals(f.channel)) {
                if (f.raw[4] != 48 && !(f.raw.length == 72 && f.raw[4] == 50)) return;
                items.add(new HistoryReader.Item(f.channel, f.raw, f.time));
                continue;
            }
            if (!"history".equals(f.channel) || f.raw[4] != 47 ||
                    !((f.raw.length == 104 && f.raw[5] == 24 && (f.raw[22] & 255) <= 4)
                            || (f.raw.length == 84 && f.raw[5] == 25))) return;
            HistoryReader.Item item = new HistoryReader.Item(f.channel, f.raw, f.time);
            if (item.sensorMs < active.since || item.sensorMs > f.time + 5000) return;
            items.add(item);
        }
        for (int i = 0; i < items.size(); ++i) {
            HistoryReader.Item item = items.get(i);
            if (item.sensorMs != 0) repairRR(fill, overlap, dirty, seq - count + i,
                    item.sensorMs / 1000, PixelMetrics.HISTORY, item.rr);
        }
        saveHistoryMotion(items, true);
    }

    // Newest first, at most 256 sequence positions per writer turn. The
    // checkpoint and derived changes commit together. Never retry a failed
    // transaction in a loop competing with the recorder.
    private void repairStep() {
        try {
            if (repairSlice(getWritableDatabase())) writer.schedule(this::repairStep, 100, TimeUnit.MILLISECONDS);
        } catch (RuntimeException unavailable) {
            // Resume on the next open. The ordinary recording path is independent.
        }
    }

    private boolean repairSlice(SQLiteDatabase db) {
        Set<Long> dirty = new HashSet<>();
        long low, floor;
        boolean motion = false;
        db.beginTransactionNonExclusive();
        try (SQLiteStatement fill = db.compileStatement("UPDATE samples SET rr=?,rank=(rank&3)|(?<<2) " +
                "WHERE sec=? AND localId>=? AND (rr IS NULL OR length(rr)=0)");
             SQLiteStatement overlap = db.compileStatement("INSERT OR IGNORE INTO wellness_rr " +
                     "SELECT sec,?,? FROM samples WHERE sec=? AND localId>=? AND " + RR_RANK + "<>?")) {
            floor = scalar(db, "SELECT floor FROM wellness_repair");
            long high = scalar(db, "SELECT high FROM wellness_repair");
            if (high <= floor) return false;
            low = Math.max(floor, high - 256);
            long since = scalar(db, "SELECT since FROM state");
            HistoryReader.Grant active = readGrant(db);
            try (Cursor rows = db.rawQuery("SELECT seq,ms,channel,payload FROM frames WHERE seq>? AND seq<=? " +
                    "AND ms>=? AND ((channel='history-end' AND seq<=(SELECT ack FROM state) AND size=40) " +
                    "OR (channel='hr' AND size<=70) OR (channel='data' AND size IN (28,32))) ORDER BY seq DESC",
                    args(low, high, since))) {
                while (rows.moveToNext()) {
                    long seq = rows.getLong(0), ms = rows.getLong(1);
                    String channel = rows.getString(2);
                    byte[] raw = rows.getBlob(3); // sub-512-byte frames are stored literally
                    if ("history-end".equals(channel)) {
                        repairHistory(db, fill, overlap, dirty, active, seq, raw);
                        motion = true;
                        continue;
                    }
                    boolean standard = "hr".equals(channel);
                    if (!standard && (!intact(raw) || !PulseDecoder.recent(raw, ms, since))) continue;
                    PulseDecoder.Sample pulse = standard ? PulseDecoder.standard(raw) : PulseDecoder.compact(raw);
                    if (pulse != null) repairRR(fill, overlap, dirty, seq, ms / 1000,
                            standard ? PixelMetrics.STANDARD : PixelMetrics.COMPACT, pulse.rrMillis);
                }
            }
            rollup(db, dirty);
            db.execSQL("UPDATE wellness_repair SET high=?", new Object[]{low});
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
        stats.count(RecorderStats.Count.REPAIRS);
        invalidateCommitted(dirty, motion);
        return low > floor;
    }

    private static void requireHistory(boolean valid) {
        if (!valid) throw new IllegalStateException("History verification failed");
    }

    private void checkStorage(SQLiteDatabase db, StructStat before) throws ErrnoException {
        StructStat current = Os.stat(database.getPath());
        requireHistory(before.st_dev == current.st_dev && before.st_ino == current.st_ino
                && db.isOpen() && !db.isReadOnly() && canRecordRaw()
                && database.getUsableSpace() >= 2048 * MIB
                && (scalar(db, "PRAGMA page_count") - scalar(db, "PRAGMA freelist_count"))
                * scalar(db, "PRAGMA page_size") < 500 * MIB);
    }

    private static void checkHistoryState(SQLiteDatabase db, HistoryReader.Grant expected,
                                          String source, long seq) {
        HistoryReader.Grant actual = readGrant(db);
        requireHistory(actual != null && actual.sameArchive(expected)
                && actual.cursor == expected.cursor && actual.pending == expected.pending
                && actual.previous == expected.previous && actual.next == expected.next
                && source.equals(source(db)) && scalar(db, "SELECT seq FROM state") == seq);
    }

    private synchronized boolean commitHistory(HistoryReader.Batch batch) throws ErrnoException {
        SQLiteDatabase db = getWritableDatabase();
        HistoryReader.Grant active = grant;
        requireHistory(active != null && active.sameArchive(batch.grant) && active.since == cutoff
                && active.accepts(batch.start) && batch.stop > batch.start && batch.stop >= active.next
                && active.allowsEnd(batch.stop)
                && batch.items.size() > 1 && batch.items.size() <= 257);
        // Validate the proposed endpoints before allocating any sequence
        // numbers. They do not become an authorized checkpoint until readback.
        HistoryReader.Grant proposed = new HistoryReader.Grant(active.since, active.limit,
                active.cursor, active.pending, active.wrap, batch.start, batch.stop, active.across);
        StructStat before = Os.stat(database.getPath());
        checkStorage(db, before);
        String identity = source(db);
        long startSeq = scalar(db, "SELECT seq FROM state");
        long endSeq = Math.addExact(startSeq, batch.items.size());
        Set<Long> dirty = new HashSet<>();
        db.beginTransactionNonExclusive();
        try (SQLiteStatement insFrame = db.compileStatement("INSERT INTO frames VALUES(?,?,?,?,?)");
             SQLiteStatement insSample = db.compileStatement(MERGE_SQL)) {
            // Inside the transaction this checks the actual writer connection.
            requireHistory(scalar(db, "PRAGMA synchronous") == 2);
            checkHistoryState(db, active, identity, startSeq);
            long seq = startSeq;
            for (HistoryReader.Item item : batch.items) {
                ++seq;
                boolean sample = "history".equals(item.channel);
                boolean marker = "history-end".equals(item.channel);
                requireHistory(item.ms >= active.since && item.raw.length > 0 && item.raw.length <= 8196
                        && (sample || marker || "history-event".equals(item.channel))
                        && marker == (seq == endSeq));
                if (marker) {
                    requireHistory(Arrays.equals(HistoryReader.span(item.raw, active.wrap),
                                    new long[]{batch.start, batch.stop})
                            && PulseDecoder.u32(item.raw, 4) == batch.items.size() - 1);
                } else {
                    long sensorMs = PulseDecoder.u32(item.raw, sample ? 11 : 8) * 1000;
                    requireHistory(sensorMs >= active.since && sensorMs <= item.ms + 5000
                            && (sample ? item.sensorMs == sensorMs : item.sensorMs == 0));
                }
                insertFrame(insFrame, seq, item.ms, item.channel, item.raw);
                if (sample) {
                    merge(insSample, dirty, item.sensorMs, item.bpm, PixelMetrics.encode(item.rr),
                            1, null, seq, 0);
                }
            }
            rollup(db, dirty);
            db.execSQL("UPDATE state SET seq=?", new Object[]{endSeq});
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
        stats.count(RecorderStats.Count.HISTORY_DATA);
        invalidateCommitted(dirty, false);
        refresh(500);

        // A separate pool must see the exact contiguous frames, including the
        // final proof marker. Never use Android's deleting corruption handler.
        try (SQLiteDatabase reader = SQLiteDatabase.openDatabase(database.getPath(), null,
                SQLiteDatabase.OPEN_READONLY, damaged -> { throw new IllegalStateException("Recorder needs recovery"); })) {
            checkHistoryState(reader, active, identity, endSeq);
            List<PixelSync.Frame> saved = frames(reader, startSeq, endSeq, batch.items.size());
            requireHistory(saved.size() == batch.items.size());
            for (int i = 0; i < saved.size(); i++) {
                PixelSync.Frame frame = saved.get(i);
                HistoryReader.Item original = batch.items.get(i);
                requireHistory(frame.seq == startSeq + i + 1 && frame.time == original.ms
                        && original.channel.equals(frame.channel) && Arrays.equals(original.raw, frame.raw));
            }
            checkStorage(db, before);
            // Publish the interval only after independent verification. If the
            // app dies before the receipt, either endpoint permits a fresh read.
            db.beginTransactionNonExclusive();
            try {
                requireHistory(scalar(db, "PRAGMA synchronous") == 2);
                checkHistoryState(db, active, identity, endSeq);
                db.execSQL("UPDATE history_access SET previous=?,next=? WHERE slot=1",
                        new Object[]{batch.start, batch.stop});
                db.setTransactionSuccessful();
            } finally { db.endTransaction(); }
            stats.count(RecorderStats.Count.HISTORY_CURSOR);
            checkHistoryState(reader, proposed, identity, endSeq);
            grant = proposed;
            checkStorage(db, before);
        }
        return true;
    }

    private static final String CREATE_PENDING = "CREATE TABLE IF NOT EXISTS pending_blocks(t INTEGER PRIMARY KEY)";
    private static final String MARK_PENDING = "INSERT OR IGNORE INTO pending_blocks VALUES(?)";
    private static final String DUE_BLOCKS = "SELECT t FROM pending_blocks WHERE t<?";
    private static final String CLEAR_DUE = "DELETE FROM pending_blocks WHERE t<?";
    private static final String NEXT_PENDING = "SELECT coalesce(min(t),-1) FROM pending_blocks";

    private void scheduleBlock(long delay) {
        if (blockScheduled) return;
        blockScheduled = true;
        writer.schedule(this::finishBlocks, Math.max(1, Math.min(300_000, delay)), TimeUnit.MILLISECONDS);
    }

    private void finishBlocks() {
        blockScheduled = false;
        Set<Long> dirty = new HashSet<>();
        try {
            SQLiteDatabase db = getWritableDatabase();
            long open = System.currentTimeMillis() / 300_000 * 300;
            long next;
            db.beginTransactionNonExclusive();
            try {
                try (Cursor rows = db.rawQuery(DUE_BLOCKS, args(open))) {
                    while (rows.moveToNext()) dirty.add(rows.getLong(0));
                }
                rollup(db, dirty);
                db.execSQL(CLEAR_DUE, new Object[]{open});
                next = scalar(db, NEXT_PENDING);
                db.setTransactionSuccessful();
            } finally { db.endTransaction(); }
            stats.count(RecorderStats.Count.ROLLUPS);
            invalidateCommitted(dirty, false);
            if (next >= 0) scheduleBlock((next + 300) * 1000 - System.currentTimeMillis());
            // Schedule from the durable rollup, independent of the Mac and
            // WebView. Analysis runs on its own worker, with no new timer.
            if (!dirty.isEmpty()) wellness(System.currentTimeMillis() / 1000);
        } catch (RuntimeException unavailable) {
            // A failed rollup retains its marker. Never requeue the raw frames.
            scheduleBlock(30_000);
        }
    }

    private void drain() {
        List<Reading> group = new ArrayList<>();
        synchronized (queue) {
            for (Reading frame : queue) {
                group.add(frame);
                if (group.size() >= 48) break;
            }
        }
        Set<Long> dirty = new HashSet<>();
        long open = System.currentTimeMillis() / 300_000 * 300;
        boolean deferred;
        try {
            SQLiteDatabase db = getWritableDatabase();
            db.beginTransactionNonExclusive();
            try (SQLiteStatement insFrame = db.compileStatement("INSERT INTO frames VALUES(?,?,?,?,?)");
                 SQLiteStatement insSample = db.compileStatement(MERGE_SQL)) {
                long seq = scalar(db, "SELECT seq FROM state");
                for (Reading frame : group) {
                    if (frame.ms < cutoff) continue;
                    insertFrame(insFrame, ++seq, frame.ms, frame.channel, frame.raw);
                    int rank = "hr".equals(frame.channel) ? 3 : 2;
                    merge(insSample, dirty, frame.ms, frame.pulse, frame.rr, rank, frame.battery, seq, 0);
                }
                // Live views use samples directly until the block closes.
                // History, replica and late writes still update closed blocks inline.
                deferred = deferOpenBlock && dirty.remove(open);
                if (deferred) db.execSQL(MARK_PENDING, new Object[]{open});
                rollup(db, dirty);
                db.execSQL("UPDATE state SET seq=?", new Object[]{seq});
                db.setTransactionSuccessful();
            } finally { db.endTransaction(); }
        } catch (RuntimeException failed) {
            stats.count(RecorderStats.Count.WRITE_ERRORS);
            warning = "\nWrite stalled · check free space";
            writer.schedule(this::drain, 3, TimeUnit.SECONDS);
            return;
        }
        stats.committed(group.size());
        long first = Long.MAX_VALUE, last = 0;
        for (Reading frame : group) {
            if (frame.pulse == null) continue;
            first = Math.min(first, frame.ms / 1000);
            last = Math.max(last, frame.ms / 1000);
        }
        openPulses.wrote(first, last);
        if (deferred) scheduleBlock((open + 300) * 1000 - System.currentTimeMillis());
        invalidateCommitted(dirty, false);
        warning = "";
        // This cache must never participate in a frame commit or its retry.
        // Missing coverage is preferable to a failed or duplicated recording.
        if (hasCoverage) {
            try {
                for (Reading frame : group) {
                    if (frame.ms >= cutoff && "data".equals(frame.channel)) {
                        PixelWellness.Bin block = waves.accept(frame.ms / 1000, frame.raw);
                        if (hasMinutes && waves.motion(frame.raw)) {
                            ExerciseModel.Minute m = movement.accept(frame.ms / 1000, waves.clock(), frame.raw);
                            if (m != null) moved.add(m);
                        }
                        saveCoverage(block);
                    }
                }
                if (waves.armCheckpoint()) {
                    writer.schedule(this::flushCoverage, 60, TimeUnit.SECONDS);
                }
            } catch (RuntimeException unavailable) {
                waves.take();
            }
        }
        refresh(3000);
        synchronized (queue) {
            for (int i = 0; i < group.size(); i++) queue.removeFirst();
            draining = !queue.isEmpty();
            if (draining) writer.execute(this::drain);
        }
    }

    private void invalidateCommitted(Set<Long> dirty, boolean changed) {
        long completedSlot = System.currentTimeMillis() / 1000 / 300 * 300;
        for (Long start : dirty) {
            derived.invalidate(start);
            pastDays.changed(start);
            if (start < completedSlot) changed = true;
        }
        if (changed) wellness.pulseChanged();
    }

    private void flushCoverage() {
        stats.count(RecorderStats.Count.CHECKPOINTS);
        PixelWellness.Bin b = waves.checkpoint();
        if (!hasCoverage) return;
        try {
            saveCoverage(b);
        } catch (RuntimeException unavailable) {
            // Coverage is advisory. Original frames are already committed.
        }
    }

    private void saveCoverage(PixelWellness.Bin b) {
        boolean covered = b != null && b.motion + b.paired > 0;
        // Finished minutes normally share the block's commit.
        if (!covered && moved.size() < 5) return;
        SQLiteDatabase db = getWritableDatabase();
        db.beginTransactionNonExclusive();
        try {
            // At most 4,320 small rows, no raw bytes. Only this Pixel contributes.
            if (covered) {
                long slot = b.t / 300 % (15 * 288);
                db.execSQL(
                        "INSERT INTO wellness_motion VALUES(?,?,?,?,?) ON CONFLICT(slot) DO UPDATE SET " +
                        "motion=MIN(300,excluded.motion + CASE WHEN t=excluded.t THEN motion ELSE 0 END)," +
                        "moving=MIN(300,excluded.moving + CASE WHEN t=excluded.t THEN moving ELSE 0 END)," +
                        "paired=MIN(300,excluded.paired + CASE WHEN t=excluded.t THEN paired ELSE 0 END)," +
                        "t=excluded.t WHERE excluded.t>=t",
                        new Object[]{slot, b.t, b.motion, b.moving, b.paired});
            }
            saveMinutes(db);
            db.setTransactionSuccessful();
        } finally {
            db.endTransaction();
        }
        if (!covered) return;
        stats.count(RecorderStats.Count.COVERAGE_WRITES);
        // A rollover can commit after analysis for the new slot has started.
        // Invalidate wellness independently of pulse/zone/timeline caches.
        wellness.coverageChanged();
    }

    // At most 15 days of small rows, no raw bytes. A failure loses these
    // minutes and nothing else.
    private void saveMinutes(SQLiteDatabase db) {
        try {
            for (ExerciseModel.Minute m : moved) {
                db.execSQL("INSERT INTO exercise_minutes VALUES(?,?,?,?,?,?) ON CONFLICT(slot) DO UPDATE SET " +
                        "t=excluded.t,windows=excluded.windows,kind=excluded.kind,steps=excluded.steps," +
                        "gym=excluded.gym WHERE excluded.t>t OR excluded.t=t AND excluded.windows>windows",
                        new Object[]{m.t / 60 % (15 * 1440), m.t, m.windows, m.kind, m.steps, m.gym});
            }
        } catch (RuntimeException unavailable) {
            hasMinutes = false; // until the next start
        } finally {
            moved.clear();
        }
    }

    // Keep the seven-column journal readable, including old rows with a single
    // rank (0 none, 1 history/Mac, 2 compact, 3 standard). Only overlapping
    // or RR-only rows need a separate RR rank above the two pulse bits.
    // RR priority: 1 history, 2 untyped Mac, 4-7 typed Mac, 8/9 Pixel compact/standard. A pulse-only
    // notification must neither eclipse a measured interval nor change its source.
    private static String rrRank(String p) {
        return "(CASE WHEN " + p + "rr IS NULL OR length(" + p + "rr)=0 THEN 0 WHEN " + p + "rank>3 THEN (" + p
                + "rank>>2) WHEN " + p + "rank=1 THEN CASE WHEN " + p +
                "macId=0 THEN 1 ELSE 2 END ELSE " + p + "rank+6 END)";
    }

    private static final String RR_RANK = rrRank(""), NEXT_RR = rrRank("excluded.");
    private static final String PREFER = "(excluded.rank&3)>=(rank&3) AND " +
            "((excluded.rank&3)<>1 OR macId=0 OR excluded.macId<>0 OR bpm IS NULL)";
    private static final String MERGE_SQL =
            "INSERT INTO samples VALUES(?,?,?,?,?,?,?) ON CONFLICT(sec) DO UPDATE SET " +
            "bpm=CASE WHEN " + PREFER + " THEN coalesce(excluded.bpm,bpm) ELSE bpm END," +
            "rr=CASE WHEN excluded.rr IS NOT NULL AND " + NEXT_RR + ">=" + RR_RANK +
            " THEN excluded.rr ELSE rr END," +
            "rank=max(rank&3,excluded.rank&3) | (max(" + NEXT_RR + "," + RR_RANK + ")<<2)," +
            "charge=coalesce(excluded.charge,charge)," +
            "localId=max(localId,excluded.localId),macId=max(macId,excluded.macId)";

    // One preferred pulse per second (standard, compact, Mac, history). Keep both
    // source coordinates so a mixed observation survives until BOTH are safe.
    private static void merge(SQLiteStatement stmt, Set<Long> dirty, long ms, Integer pulse,
                              byte[] rr, int rank, Number charge, long localId, long macId) {
        int source = rank == 1 ? macId == 0 ? PixelMetrics.HISTORY : PixelMetrics.MAC
                : rank == 2 ? PixelMetrics.COMPACT : PixelMetrics.STANDARD;
        merge(stmt, dirty, ms, pulse, rr, rank, charge, localId, macId, source);
    }

    private static void merge(SQLiteStatement stmt, Set<Long> dirty, long ms, Integer pulse,
                              byte[] rr, int rank, Number charge, long localId, long macId, int source) {
        // Preserve the interruption in a run of RR pairs without allowing
        // a rejected packet to displace valid intervals from another source.
        if (rr != null && PixelMetrics.lastRR(rr) == null) rr = new byte[0];
        if (pulse == null || pulse < 30 || pulse > 240) {
            if (charge == null && rr == null) return;
            pulse = null;
            rank = 0;
        }
        if (rr != null && (rank == 0 || (macId != 0 && source != PixelMetrics.MAC))) rank |= source << 2;
        long sec = ms / 1000;
        stmt.clearBindings();
        stmt.bindLong(1, sec);
        if (pulse == null) stmt.bindNull(2); else stmt.bindLong(2, pulse);
        if (rr == null) stmt.bindNull(3); else stmt.bindBlob(3, rr);
        stmt.bindLong(4, rank);
        if (charge == null) stmt.bindNull(5); else stmt.bindDouble(5, charge.doubleValue());
        stmt.bindLong(6, localId);
        stmt.bindLong(7, macId);
        stmt.execute();
        if (pulse != null || rr != null) dirty.add(sec / 300 * 300);
    }

    private static PixelMetrics window(SQLiteDatabase db, long start) {
        return window(db, start, null);
    }

    private static PixelMetrics window(SQLiteDatabase db, long start, PixelWellness.Breath[] breathing) {
        PixelMetrics.SourceWindow result = new PixelMetrics.SourceWindow();
        try (Cursor rows = db.rawQuery("SELECT sec,bpm,rr," + RR_RANK + ",1 FROM samples " +
                "WHERE sec>=? AND sec<? UNION ALL SELECT w.sec,0,w.rr,w.source,0 FROM wellness_rr w " +
                "JOIN samples s ON s.sec=w.sec WHERE w.sec>=? AND w.sec<? AND w.source<>" + rrRank("s.") +
                " ORDER BY 1,5 DESC", args(start, start + 300, start, start + 300))) {
            while (rows.moveToNext()) {
                long sec = rows.getLong(0);
                byte[] rr = rows.getBlob(2);
                int source = rows.getInt(3);
                boolean primary = rows.getInt(4) == 1;
                result.add(sec, rows.getInt(1), rr, source, primary);
                if (breathing == null || rr == null) continue;
                if (primary) breathing[0].add(sec, rr, source);
                if (source > 0 && source < breathing.length) {
                    if (breathing[source] == null) breathing[source] = new PixelWellness.Breath();
                    breathing[source].add(sec, rr, source);
                } else {
                    for (int i = 1; i < breathing.length; i++) {
                        if (breathing[i] != null) breathing[i].add(sec, rr, source);
                    }
                }
            }
        }
        if (breathing != null) breathing[0] = breathing[result.winner()];
        return result.result();
    }

    private static void rollup(SQLiteDatabase db, Set<Long> dirty) {
        for (long start : dirty) {
            PixelMetrics bin = window(db, start);
            db.execSQL("INSERT OR REPLACE INTO blocks VALUES(?,?,?,?,?,?,?)",
                    new Object[]{start, bin.seconds, bin.active, bin.weight, bin.sum,
                            bin.hrv(), bin.pairs});
        }
    }

    private static String[] args(long... numbers) {
        String[] result = new String[numbers.length];
        for (int i = 0; i < numbers.length; ++i) result[i] = Long.toString(numbers[i]);
        return result;
    }

    static long scalar(SQLiteDatabase db, String query, long... params) {
        try (Cursor row = db.rawQuery(query, args(params))) {
            if (!row.moveToFirst()) throw new IllegalStateException("Missing database state");
            return row.getLong(0);
        }
    }

    private static final class RestoreRequired extends IllegalStateException {
        private static final long serialVersionUID = 1L;
    }

    String source() { return source(getReadableDatabase()); }

    private static String source(SQLiteDatabase db) {
        try (Cursor row = db.rawQuery("SELECT source FROM state", null)) {
            if (!row.moveToFirst()) throw new IllegalStateException("Missing database state");
            return row.getString(0);
        }
    }

    // Independent read-only Drive upload path. It must not move either cursor or
    // claim deletion authority. The first retained seq may follow a pruned prefix.
    ArrayList<PixelSync.Frame> cloudBatch(int limit, long afterSeq) {
        if (limit < 1 || limit > PixelSync.LIMIT || afterSeq < 0) throw new IllegalArgumentException();
        return frames(getReadableDatabase(), afterSeq, Long.MAX_VALUE, limit);
    }

    static ArrayList<PixelSync.Frame> frames(SQLiteDatabase db, long after, long highest,
                                                    int limit) {
        ArrayList<PixelSync.Frame> result = new ArrayList<>();
        try (Cursor rows = db.rawQuery("SELECT seq,ms,channel,payload,size FROM frames " +
                "WHERE seq>? AND seq<=? ORDER BY seq LIMIT ?", args(after, highest, limit))) {
            while (rows.moveToNext()) {
                result.add(new PixelSync.Frame(rows.getLong(0), rows.getLong(1), rows.getString(2),
                        PixelMetrics.unpack(rows.getBlob(3), rows.getInt(4))));
            }
        }
        return result;
    }

    // Called only on the replica worker, never with the DB locked across the network.
    PixelSync.Request request(String mode, PixelSync.Reports<ReverseSession> reports, ReverseSession link) {
        SQLiteDatabase db = getReadableDatabase();
        long ack, after, highest;
        String source;
        try (Cursor row = db.rawQuery("SELECT source,ack,remote,seq FROM state", null)) {
            if (!row.moveToFirst()) throw new IllegalStateException("Missing database state");
            source = row.getString(0);
            ack = row.getLong(1);
            after = row.getLong(2);
            highest = row.getLong(3);
        }
        List<PixelSync.Frame> frames = frames(db, ack, highest, PixelSync.LIMIT);
        int contiguous=0;
        while (contiguous<frames.size() && frames.get(contiguous).seq==ack+contiguous+1)
            contiguous++;
        if (contiguous<frames.size()) frames=frames.subList(0,contiguous);
        long recoverable=0;
        PixelSync.Frame liveProof=null;
        List<String> used=reports.unreported(link, DriveBackup.used(db));
        if (frames.isEmpty() && ack < highest) {
            // Frames go only up to `through`. The Mac may already have imported
            // later uploads as well, so accept its position up to the last one.
            long through=PhoneArchive.through(db);
            recoverable=Math.max(through,scalar(db,"SELECT uploaded FROM drive_progress"));
            if (through<=ack || recoverable>highest) throw new RestoreRequired();
            // While the Mac restores the missing prefix, a fresh pulse can
            // renew our BLE lease. This packet never moves an archive cursor.
            if (reports.driveAware && mode.equals("live")) {
                long now=System.currentTimeMillis();
                for (PixelSync.Frame f : frames(db,Math.max(ack,highest-32),highest,32))
                    if (Math.abs(f.time-now)<=15000 && (f.channel.equals("hr") ||
                            (f.channel.equals("data") && f.raw.length>=28 && f.raw[4]==40)))
                        liveProof=f;
            }
        }
        return new PixelSync.Request(source, mode, ack, after, frames,
                used,
                historyReady && grant != null && canRecordRaw(), reportCounters(db, reports.fields(link)),
                comparison(reports), powerReport(reports),recoverable,
                reports.driveAware ? drive.independent(db) : null,liveProof,
                workoutPart(db, reports.workouts));
    }

    private JSONObject workoutPart(SQLiteDatabase db, long held) {
        if (!copyWorkouts || held < 0) return null;
        try {
            return WorkoutCopy.part(db, held);
        } catch (RuntimeException | JSONException unavailable) {
            return null; // never delays the recordings
        }
    }

    /** The last workout change the Mac holds, after storing any it returned. */
    long workoutsCopied(long before, JSONObject sent, PixelSync.Reply reply) {
        try {
            long held = WorkoutCopy.held(before, sent, reply.workouts);
            if (held >= 0 && sent != null && sent.has("want")
                    && !restoreWorkouts(reply.workouts, sent.getLong("want"))) {
                return WorkoutCopy.UNKNOWN;
            }
            return held;
        } catch (RuntimeException | JSONException invalid) {
            return WorkoutCopy.UNKNOWN;
        }
    }

    private boolean restoreWorkouts(JSONObject copy, long asked) throws JSONException {
        JSONArray rows = copy.getJSONArray("rows");
        long next = copy.getBoolean("more") ? copy.getLong("next") : -1;
        if (next >= 0 && next <= asked) throw new JSONException("Bad workout copy");
        long since = (cutoff + 999) / 1000, now = System.currentTimeMillis() / 1000;
        List<Workouts.Session> sessions = new ArrayList<>();
        List<String> summaries = new ArrayList<>();
        for (int i = 0; i < rows.length(); i++) {
            try {
                JSONArray row = rows.getJSONArray(i);
                Workouts.Session s = WorkoutCopy.restored(row, since, now);
                if (s == null) continue;
                String summary = row.isNull(6) ? null : row.getJSONObject(6).toString();
                sessions.add(s);
                summaries.add(summary);
            } catch (JSONException unreadable) {
                // One bad row must not hold back the others.
            }
        }
        return onWriter(() -> {
            SQLiteDatabase db = getWritableDatabase();
            db.beginTransactionNonExclusive();
            try {
                for (int i = 0; i < sessions.size(); i++) {
                    Workouts.Session s = sessions.get(i);
                    if (Workouts.MARK.equals(s.state)) {
                        insert(db, s, null);
                        continue;
                    }
                    if (scalar(db, WorkoutCopy.TAKEN, s.end, s.start) > 0) continue;
                    change(db, WorkoutCopy.YIELD, s.end, s.start);
                    insert(db, s, summaries.get(i));
                }
                change(db, WorkoutCopy.ADVANCE, next);
                db.setTransactionSuccessful();
            } finally { db.endTransaction(); }
            return true;
        }, false);
    }

    void backUpNow() { drive.backUpNow(); }

    private static final int SLICES = 64;

    /** Upload worker only. Removes what is proven to be in Drive while the Mac is away. */
    void clean() {
        SQLiteDatabase db = getWritableDatabase();
        boolean more = PhoneArchive.through(db) > 0;
        for (int slice = 0; more && slice < SLICES; slice++) {
            if (slice > 0) SystemClock.sleep(200); // the recorder writes in between
            db.beginTransactionNonExclusive();
            try {
                long pending = deferOpenBlock ? scalar(db, NEXT_PENDING) : -1;
                // Readings that came from the Mac wait for its next sync.
                more = PixelRetention.prune(db, PhoneArchive.through(db), 0,
                        System.currentTimeMillis() / 1000, pending);
                db.setTransactionSuccessful();
            } finally { db.endTransaction(); }
        }
        refresh(500);
    }

    private JSONArray powerReport(PixelSync.Reports<ReverseSession> reports) {
        long now = SystemClock.elapsedRealtime();
        if (!reports.power || now < reports.nextPower) return null;
        reports.nextPower = now + 60_000;
        try {
            return phoneDrain.pairedReport(REPORT_BUILD, now, reports.powerDetails);
        } catch (JSONException | RuntimeException ignored) {
            return null;
        }
    }

    // Diagnostics are optional. A failed counter read must not hold up the
    // authenticated frame exchange or be mistaken for an acknowledgement.
    private long[] reportCounters(SQLiteDatabase db, int fields) {
        if (fields != PixelSync.STORAGE_FIELDS && fields != PixelSync.UPLOAD_FIELDS) return null;
        try {
            long[] counters;
            try (Cursor row = db.rawQuery("SELECT seq-prior-removed,removed,checked,uploaded," +
                    "uploadedAt FROM retention_state,state,drive_progress", null)) {
                if (!row.moveToFirst()) return null;
                counters = new long[]{row.getLong(0), row.getLong(1), row.getLong(2),
                        row.getLong(3), row.getLong(4)};
            }
            if (!PixelSync.validStorage(counters)) return null;
            if (fields == PixelSync.UPLOAD_FIELDS) {
                long[] upload = drive.report(counters);
                if (PixelSync.validStorage(upload) && upload.length == fields) return upload;
            }
            return counters;
        } catch (RuntimeException unavailable) {
            return null;
        }
    }

    // Serialize grant replacement / revocation with local history verification.
    synchronized PixelSync.Reply accept(PixelSync.Request request, String payload) throws JSONException {
        SQLiteDatabase db = getWritableDatabase();
        PixelSync.Reply reply;
        long ack, verified, remote, since;
        try (Cursor row = db.rawQuery("SELECT seq,ack,verified,remote,since FROM state", null)) {
            if (!row.moveToFirst()) throw new IllegalStateException("Missing database state");
            reply = new PixelSync.Reply(request, payload, row.getLong(0));
            ack = row.getLong(1);
            verified = row.getLong(2);
            remote = row.getLong(3);
            since = row.getLong(4);
        }
        if (request.previousAck != ack || request.after != remote)
            throw new IllegalStateException("Stale sync response");
        long now = System.currentTimeMillis() / 1000;
        long mono = SystemClock.elapsedRealtime();
        boolean prune = mono >= nextPrune && (reply.verified > 0 || reply.macVerified > 0);
        // All replica cursor and grant writers hold this object's monitor.
        // Live drain may advance seq only. Never skip processing a Drive offer.
        if (!prune && reply.unchanged(ack, verified, remote, since, grant)) {
            syncMessage = "";
            lastMacSync = now;
            drive.offer(reply.drive);
            return reply;
        }
        boolean moreDue = false;
        Set<Long> dirty = new HashSet<>();
        HistoryReader.Grant updated;
        db.beginTransactionNonExclusive();
        try {
            if (request.previousAck != scalar(db, "SELECT ack FROM state")
                    || request.after != scalar(db, "SELECT remote FROM state")) {
                throw new IllegalStateException("Stale sync response");
            }
            // A restored Mac may be behind. Resume only if the next frame is
            // still here. Otherwise require recovery from Drive, never skip it.
            if (reply.ack < request.previousAck && scalar(db,
                    "SELECT count(*) FROM frames WHERE seq=?", reply.ack + 1) == 0) {
                throw new RestoreRequired();
            }
            try (SQLiteStatement insSample = db.compileStatement(MERGE_SQL)) {
                for (PixelSync.Observation row : reply.rows) {
                    if (row.time < Math.max(reply.since, cutoff)) continue;
                    merge(insSample, dirty, row.time, row.bpm, PixelMetrics.encode(row.rr), 1,
                            row.battery, 0, row.id, row.rrSource);
                }
            }
            rollup(db, dirty);
            db.execSQL("UPDATE state SET ack=?,verified=?,remote=?,since=max(since,?)",
                    new Object[]{reply.ack, reply.verified, reply.after, reply.since});
            if (reply.verified>0 && reply.verified!=verified)
                db.execSQL(PhoneArchive.MAC_BASE,new Object[]{reply.verified,reply.verified});
            updated = since == reply.since && reply.sameGrant(grant)
                    ? grant : updateGrant(db, reply.history);
            if (prune) {
                // If the process slept through a block boundary, protect
                // its inputs until the summary transaction has committed.
                long pending = deferOpenBlock ? scalar(db, NEXT_PENDING) : -1;
                PhoneArchive.advance(db);
                moreDue = PixelRetention.prune(db, Math.max(Math.min(reply.ack, reply.verified),
                        PhoneArchive.through(db)), reply.macVerified, now, pending);
            }
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
        stats.count(RecorderStats.Count.SYNC_WRITES);
        long first = Long.MAX_VALUE, last = 0;
        for (PixelSync.Observation row : reply.rows) {
            if (row.bpm == null) continue;
            first = Math.min(first, row.time / 1000);
            last = Math.max(last, row.time / 1000);
        }
        openPulses.wrote(first, last);
        if (updated == null || grant == null || !updated.sameArchive(grant)) historyReady = false;
        if (updated == null || grant == null || !updated.sameArchive(grant)
                || updated.across != grant.across) hold.clear();
        grant = updated;
        boolean advanced = reply.since > cutoff;
        if (advanced) {
            cutoff = reply.since;
            supplementedAt = 0;
            latestComparison = null;
        }
        // Pruning only touches raw frames and >30-day samples, both outside
        // the cached pulse ranges. A no-op prune must not reset the timeline.
        invalidateCommitted(dirty, advanced);
        if (prune) nextPrune = SystemClock.elapsedRealtime() + (moreDue ? 2_000 : 60_000);
        syncMessage = "";
        lastMacSync = now;
        drive.offer(reply.drive);
        refresh(500);
        return reply;
    }

    private static void appendRange(JSONArray points, PixelMetrics.PulseRange range) {
        if (range.highTime < range.lowTime) {
            points.put(new JSONArray().put(range.highTime).put(range.high));
        }
        points.put(new JSONArray().put(range.lowTime).put(range.low));
        if (range.highTime > range.lowTime) {
            points.put(new JSONArray().put(range.highTime).put(range.high));
        }
    }

    // Called from the local snapshot, never from a Bluetooth callback. A cold
    // report may be absent until the next snapshot. Do not retain stale data
    // across a date, time-zone, cutoff or completed five-minute boundary.
    private JSONObject wellness(long now) {
        long generation = wellness.generation();
        ZoneId zone = ZoneId.systemDefault();
        long boundary = cutoff;
        int[] limits = thresholds;
        JSONObject cached = wellness.current(now, zone, limits, boundary);
        if (cached != null) return cached;
        if (analysing.compareAndSet(false, true)) {
            analysis.execute(() -> {
                try {
                    JSONObject result = analyze(getReadableDatabase(), now, zone, limits, boundary);
                    wellness.publish(generation, now, zone, limits, boundary, result);
                    if (wellness.current(now,zone,limits,cutoff) == result) publishComparison(result,now,boundary);
                } catch (RuntimeException | JSONException unavailable) {
                    // Retry at the next snapshot without restamping old data.
                } finally {
                    analysing.set(false);
                }
            });
        }
        return null;
    }

    private JSONObject analyze(SQLiteDatabase db, long now, ZoneId zone, int[] limits,
                               long boundary) throws JSONException {
        LocalDate today = Instant.ofEpochSecond(now).atZone(zone).toLocalDate();
        long lo = Math.max(today.minusDays(PixelWellness.LOOKBACK_DAYS)
                .atStartOfDay(zone).toEpochSecond(), (boundary + 999) / 1000);
        long hi = now / 300 * 300;
        derived.trim(lo, hi);
        TreeMap<Long, PixelWellness.Bin> bins = loadBins(db, lo, hi, boundary);
        // Existing blocks use default weights. Recompute only missing or
        // invalidated personalized weights in the visible and comparison weeks.
        if (!Arrays.equals(limits, PixelMetrics.DEFAULT_ZONES)) {
            long first = Math.max(lo, today.minusDays(PixelWellness.LOOKBACK_DAYS - 1)
                    .atStartOfDay(zone).toEpochSecond());
            derived.weights(bins.tailMap(first).values(), limits,
                    (dirty, zones) -> readWeights(db, dirty, zones));
        }
        int known = corrected;
        List<SleepModel.Mark> corrections = marks(db, lo);
        PixelWellness result = new PixelWellness(new ArrayList<>(bins.values()), zone, now,
                corrections, b -> respiratory(db, b.t));
        JSONArray marks = new JSONArray();
        for (SleepModel.Mark m : corrections) {
            if (m.end > now - 16 * DAY) marks.put(new JSONArray().put(m.start).put(m.end).put(m.asleep));
        }
        nightly = new Nightly(now, zone, limits, boundary, result, known);
        int baselineNights = result.days.get(result.days.size()-1).baselineNights;
        Object stressVal = nullable(result.stress);
        Object stressAtVal = result.stress == null ? JSONObject.NULL : result.stressAt;
        return new JSONObject().put("asOf", now).put("zone", zone.getId()).put("phoneFirst", true)
                .put("days", daysJson(result.days)).put("priorDays", daysJson(result.priorDays))
                .put("baselineNights", baselineNights).put("sleepMarks", marks)
                .put("stress", stressVal).put("stressAt", stressAtVal)
                .put("stressSource", result.stress == null ? JSONObject.NULL :
                        result.stressHistory ? "history" : "pixel")
                .put("stressReason", result.stressReason).put("stressWindows", result.stressWindows)
                .put("lastStress", result.lastStress == null ? JSONObject.NULL :
                        new JSONObject().put("t", result.lastStressAt).put("v", result.lastStress)
                                .put("source", result.lastStressHistory ? "history" : "pixel"));
    }

    // Pulse blocks with the best movement coverage available for each.
    private TreeMap<Long, PixelWellness.Bin> loadBins(SQLiteDatabase db, long lo, long hi, long boundary) {
        TreeMap<Long, PixelWellness.Bin> bins = new TreeMap<>();
        try (Cursor rows = db.rawQuery("SELECT t,observed,total,hrv,weight,pairs FROM blocks " +
                "WHERE t>=? AND t<? ORDER BY t", args(lo, hi))) {
            while (rows.moveToNext()) {
                PixelWellness.Bin b = new PixelWellness.Bin(rows.getLong(0));
                b.seconds = rows.getInt(1);
                b.sum = rows.getInt(2);
                b.pairs = rows.getInt(5);
                if (!rows.isNull(3) && b.pairs >= PixelMetrics.MIN_PAIRS) b.hrv = rows.getDouble(3);
                b.weight = rows.getInt(4);
                bins.put(b.t, b);
            }
        }
        if (hasCoverage) {
            try (Cursor rows = db.rawQuery("SELECT t,motion,moving,paired FROM wellness_motion " +
                    "WHERE t>=? AND t<?", args(lo, hi))) {
                while (rows.moveToNext()) {
                    PixelWellness.Bin b = bins.computeIfAbsent(rows.getLong(0), PixelWellness.Bin::new);
                    b.motion = rows.getInt(1);
                    b.moving = rows.getInt(2);
                    b.paired = rows.getInt(3);
                }
            }
        }
        if (hasHistoryMotion) {
            try (Cursor rows = db.rawQuery("SELECT t,motion,moving FROM wellness_history " +
                    "WHERE t>=? AND t<?", args(lo, hi))) {
                while (rows.moveToNext()) {
                    PixelWellness.Bin b = bins.get(rows.getLong(0));
                    if (b != null) b.preferHistoryMotion(rows.getInt(1), rows.getInt(2));
                }
            }
        }
        if (hasSupplement) {
            try (Cursor rows = db.rawQuery("SELECT t,motion,moving FROM wellness_mac_motion " +
                    "WHERE t>=? AND t<? AND boundary=?", args(lo,hi,boundary))) {
                while (rows.moveToNext()) {
                    PixelWellness.Bin b = bins.get(rows.getLong(0));
                    if (b != null) b.supplement(rows.getInt(1),rows.getInt(2));
                }
            } catch (RuntimeException unavailable) {
                // Keep the phone usable with its own measurements.
            }
        }
        return bins;
    }

    // The owner's corrections live beside the workouts, so that the Mac and
    // Drive hold a copy. The order of entry decides between two of them.
    private static List<SleepModel.Mark> marks(SQLiteDatabase db, long from) {
        List<SleepModel.Mark> marks = new ArrayList<>();
        try (Cursor row = db.rawQuery(SLEEP_MARKS, args(from))) {
            while (row.moveToNext()) {
                marks.add(new SleepModel.Mark(row.getLong(0), row.getLong(1), Workouts.ASLEEP.equals(row.getString(2))));
            }
        }
        return marks;
    }

    private static JSONArray daysJson(List<PixelWellness.Day> days) throws JSONException {
        JSONArray recent = new JSONArray();
        for (PixelWellness.Day d : days) {
            JSONArray episodes = episodesJson(d.episodes), unsure = episodesJson(d.unsure), wakes = new JSONArray();
            for (long[] w : d.wakes) wakes.put(new JSONArray().put(w[0]).put(w[1]));
            JSONArray steps = new JSONArray();
            for (long[] s : d.recoverySteps) steps.put(new JSONArray().put(s[0]).put(s[1]).put(s[2]));
            JSONArray inputs = new JSONArray();
            if (d.recoveryInputs != null) for (double value : d.recoveryInputs) inputs.put(value);
            recent.put(new JSONObject().put("date", d.date.toString())
                    .put("periods",d.periods).put("recoveryInputs",inputs)
                    .put("recoverySteps", steps)
                    .put("start", d.restMin == null ? JSONObject.NULL : d.start)
                    .put("end", d.restMin == null ? JSONObject.NULL : d.end)
                    .put("episodes", episodes).put("breakMin", d.breakMin)
                    .put("unsure", unsure).put("wakes", wakes).put("awakeMin", d.awakeMin)
                    .put("totalMin", nullable(d.totalMin)).put("marked", d.marked)
                    .put("confidence", d.confidence == null ? JSONObject.NULL : d.confidence)
                    .put("restMin", nullable(d.restMin)).put("provisional", d.provisional)
                    .put("motionMin", d.motionMin).put("rawMin", nullable(d.rawMin))
                    .put("historyMotionMin", d.historyMotionMin).put("macMotionMin", d.macMotionMin)
                    .put("rhr", nullable(d.rhr)).put("hrv", nullable(d.hrv))
                    .put("resp", nullable(d.resp)).put("recovery", nullable(d.recovery))
                    .put("eligible", d.eligible()).put("recoveryReason", d.recoveryReason())
                    .put("baselineNights", d.baselineNights)
                    .put("nextBaselineNights", d.nextBaselineNights)
                    .put("hrvWindows", d.hrvWindows).put("respWindows", d.respWindows)
                    .put("observedMin", d.observedMin).put("dayMotionMin", d.dayMotionMin)
                    .put("cardio", nullable(d.cardio)));
        }
        return recent;
    }

    private static JSONArray episodesJson(List<PixelWellness.Episode> sleeps) throws JSONException {
        JSONArray episodes = new JSONArray();
        for (PixelWellness.Episode e : sleeps) {
            episodes.put(new JSONObject().put("kind", e.kind).put("start", e.start)
                    .put("end", e.end).put("restMin", e.restMin).put("marked", e.marked));
        }
        return episodes;
    }

    // Both tables use an integer primary key. A batch of sparse repairs
    // should visit at most 300 sample seconds per affected block.
    private static void readWeights(SQLiteDatabase db, List<PixelWellness.Bin> dirty, int[] limits) {
        long[] params = new long[6 + dirty.size()];
        for (int i = 0; i < 5; i++) params[i] = limits[i];
        params[5] = limits[0];
        StringBuilder placeholders = new StringBuilder();
        for (int i = 0; i < dirty.size(); i++) {
            params[i + 6] = dirty.get(i).t;
            placeholders.append(i == 0 ? "?" : ",?");
        }
        try (Cursor rows = db.rawQuery(WEIGHT_ROWS + placeholders + ") ORDER BY b.t", args(params))) {
            for (PixelWellness.Bin b : dirty) {
                if (!rows.moveToNext() || rows.getLong(0) != b.t) {
                    throw new IllegalStateException("Missing personalized zone samples");
                }
                long both = rows.getLong(1);
                b.weight = rows.isNull(1) ? -1 : (int)(both / 1000);
                b.active = rows.isNull(1) ? 0 : (int)(both % 1000);
            }
        }
    }

    // 1000 times the weight, plus the seconds in zone 1 or higher (at most 300).
    private static final String WEIGHT_ROWS = "SELECT b.t, (SELECT SUM((CASE WHEN bpm<? THEN 0 " +
            "WHEN bpm<? THEN 1 WHEN bpm<? THEN 2 WHEN bpm<? THEN 3 WHEN bpm<? THEN 5 " +
            "ELSE 8 END)*1000 + (bpm>=?)) FROM samples WHERE sec>=b.t AND sec<b.t+300 " +
            "AND bpm BETWEEN 30 AND 240) FROM blocks b WHERE b.t IN (";

    private static Object nullable(Number value) { return value == null ? JSONObject.NULL : value; }

    private Double respiratory(SQLiteDatabase db, long t) {
        PixelWellness.Derived.Entry entry = derived.entry(t);
        if (entry.rate != null) return entry.rate.isNaN() ? null : entry.rate;
        PixelWellness.Breath[] breathing = new PixelWellness.Breath[PixelMetrics.SOURCES];
        breathing[0] = new PixelWellness.Breath();
        window(db, t, breathing);
        Double rate = breathing[0].estimate();
        entry.rate = rate == null ? Double.NaN : rate;
        return rate;
    }

    private ZoneCache completedZones(SQLiteDatabase db, long midnight, long completedEnd,
                                     long epoch, int[] activeThresholds) {
        ZoneCache prev;
        synchronized (snapshotCacheLock) { prev = zoneCache; }
        if (prev != null && prev.midnight == midnight && prev.completedEnd == completedEnd
                && prev.epoch == epoch && prev.limits == activeThresholds) {
            return prev;
        }
        int[] zones;
        int observed, active, weight;
        long scanFrom;
        if (prev != null && prev.midnight == midnight && prev.epoch == epoch
                && prev.limits == activeThresholds && completedEnd > prev.completedEnd) {
            zones = prev.zones.clone();
            observed = prev.observed;
            active = prev.active;
            weight = prev.weight;
            scanFrom = prev.completedEnd;
        } else {
            zones = new int[6];
            observed = active = weight = 0;
            scanFrom = midnight;
        }
        if (scanFrom < completedEnd) {
            try (Cursor zRows = db.rawQuery(
                    "SELECT bpm FROM samples WHERE sec>=? AND sec<? AND bpm BETWEEN 30 AND 240",
                    args(scanFrom, completedEnd))) {
                while (zRows.moveToNext()) {
                    int bpm = zRows.getInt(0);
                    int z = PixelMetrics.zone(bpm, activeThresholds);
                    zones[z]++;
                    observed++;
                    if (z > 0) active++;
                    weight += ZONE_WEIGHTS[z];
                }
            }
        }
        ZoneCache next = new ZoneCache(midnight, completedEnd, epoch, activeThresholds,
                zones, observed, active, weight);
        synchronized (snapshotCacheLock) { zoneCache = next; }
        return next;
    }

    private static void scanTimelineSlice(SQLiteDatabase db, long lo, long hi, boolean inclusiveHi,
                                          long step, int[] hist, int[] stats, JSONArray points) {
        long lastBucket = -1;
        PixelMetrics.PulseRange range = new PixelMetrics.PulseRange();
        String op = inclusiveHi ? "<=" : "<";
        try (Cursor rows = db.rawQuery(
                "SELECT sec,bpm FROM samples WHERE sec>=? AND sec" + op + "? AND bpm BETWEEN 30 AND 240 ORDER BY sec",
                args(lo, hi))) {
            while (rows.moveToNext()) {
                long sec = rows.getLong(0);
                int bpm = rows.getInt(1);
                stats[0]++;
                hist[bpm]++;
                if (bpm < stats[1]) stats[1] = bpm;
                if (bpm > stats[2]) stats[2] = bpm;
                long bucket = sec / step;
                if (bucket != lastBucket) {
                    if (lastBucket >= 0) appendRange(points, range);
                    range.start(sec, bpm);
                    lastBucket = bucket;
                } else {
                    range.add(sec, bpm);
                }
            }
        }
        if (lastBucket >= 0) appendRange(points, range);
    }

    private TimelineCache completedTimeline(SQLiteDatabase db, int span, long step,
                                            long prefixStart, long prefixEnd, long epoch) {
        TimelineCache prev;
        synchronized (snapshotCacheLock) { prev = timelineCache; }
        if (prev != null && prev.span == span && prev.step == step
                && prev.prefixStart == prefixStart && prev.prefixEnd == prefixEnd
                && prev.epoch == epoch) {
            return prev;
        }
        int[] hist = new int[256];
        int count = 0, low = 999, high = 0;
        long[] times = new long[768];
        int[] bpms = new int[768];
        int outLen = 0;
        long lastBucket = -1;
        PixelMetrics.PulseRange range = new PixelMetrics.PulseRange();
        try (Cursor rows = db.rawQuery(
                "SELECT sec,bpm FROM samples WHERE sec>=? AND sec<? AND bpm BETWEEN 30 AND 240 ORDER BY sec",
                args(prefixStart, prefixEnd))) {
            while (rows.moveToNext()) {
                long sec = rows.getLong(0);
                int bpm = rows.getInt(1);
                count++;
                hist[bpm]++;
                if (bpm < low) low = bpm;
                if (bpm > high) high = bpm;
                long bucket = sec / step;
                if (bucket != lastBucket) {
                    if (lastBucket >= 0) {
                        if (outLen + 3 > times.length) {
                            times = Arrays.copyOf(times, times.length * 2);
                            bpms = Arrays.copyOf(bpms, bpms.length * 2);
                        }
                        if (range.highTime < range.lowTime) {
                            times[outLen] = range.highTime; bpms[outLen++] = range.high;
                        }
                        times[outLen] = range.lowTime; bpms[outLen++] = range.low;
                        if (range.highTime > range.lowTime) {
                            times[outLen] = range.highTime; bpms[outLen++] = range.high;
                        }
                    }
                    range.start(sec, bpm);
                    lastBucket = bucket;
                } else {
                    range.add(sec, bpm);
                }
            }
        }
        if (lastBucket >= 0) {
            if (outLen + 3 > times.length) {
                times = Arrays.copyOf(times, times.length * 2);
                bpms = Arrays.copyOf(bpms, bpms.length * 2);
            }
            if (range.highTime < range.lowTime) {
                times[outLen] = range.highTime; bpms[outLen++] = range.high;
            }
            times[outLen] = range.lowTime; bpms[outLen++] = range.low;
            if (range.highTime > range.lowTime) {
                times[outLen] = range.highTime; bpms[outLen++] = range.high;
            }
        }
        TimelineCache next = new TimelineCache(span, step, prefixStart, prefixEnd, epoch,
                Arrays.copyOf(times, outLen), Arrays.copyOf(bpms, outLen), hist, count, low, high);
        synchronized (snapshotCacheLock) { timelineCache = next; }
        return next;
    }

    // Keep saved readings separate from the rolling five-minute estimate.
    // Use measurement seconds, never the time a backfill was imported.
    private static void putLastIntervals(SQLiteDatabase db, JSONObject out, long now, long since)
            throws JSONException {
        out.put("lastRR", JSONObject.NULL);
        out.put("lastHRV", JSONObject.NULL);
        // Android can materialize all matching rows on a cursor's first move.
        // Seek backward in small pages only if legacy rows contain invalid RR.
        long fromSec = Math.max(since, now - DAY), end = now;
        search: while (end >= fromSec) {
            try (Cursor rows = db.rawQuery("SELECT sec,rr," + RR_RANK + " FROM samples " +
                    "WHERE sec BETWEEN ? AND ? AND length(rr)>0 ORDER BY sec DESC LIMIT 8",
                    args(fromSec, end))) {
                if (!rows.moveToFirst()) break;
                do {
                    end = rows.getLong(0) - 1;
                    Double ms = PixelMetrics.lastRR(rows.getBlob(1));
                    if (ms == null) continue;
                    int source = rows.getInt(2);
                    String from = source >= PixelMetrics.COMPACT ? "pixel" : source >= PixelMetrics.MAC ? "mac"
                            : source == 1 ? "history" : "stored";
                    out.put("lastRR", new JSONObject().put("t", rows.getLong(0))
                            .put("v", Math.round(ms * 10) / 10.0).put("source", from));
                    break search;
                } while (rows.moveToNext());
            }
        }
        try (Cursor row = db.rawQuery("SELECT t,hrv,pairs FROM blocks WHERE t BETWEEN ? AND ? " +
                "AND hrv IS NOT NULL AND pairs>=? ORDER BY t DESC LIMIT 1",
                args(Math.max(since, now - DAY - 300), now - 300, PixelMetrics.MIN_PAIRS))) {
            if (row.moveToFirst()) {
                out.put("lastHRV", new JSONObject().put("t", row.getLong(0) + 300)
                        .put("v", Math.round(row.getDouble(1) * 10) / 10.0)
                        .put("pairs", row.getInt(2)));
            }
        }
    }

    /** Optional chart reader. A cold seven-day scan must not queue ahead of live metrics. */
    String chartSnapshot(int span) {
        try {
            SQLiteDatabase db = getReadableDatabase();
            long now = System.currentTimeMillis() / 1000;
            long epoch = wellness.pulseGeneration(), boundary = cutoff;
            long clampedSpan = Math.max(300, Math.min(span, 604800));
            long start = now - clampedSpan;
            JSONArray hrPts = new JSONArray();
            int hrCount, hrLow, hrHigh;
            Double hrMedian;
            long step = Math.max(1, clampedSpan / 360);
            int[] hrHist = new int[256];
            int[] stats = {0, 999, 0};
            long completedSlot = now / 300 * 300;
            long prefixUnit = step <= 300 && 300 % step == 0 ? 300 : step;
            long prefixStart = ((start + prefixUnit - 1) / prefixUnit) * prefixUnit;
            long prefixEnd = (completedSlot / step) * step;
            if (clampedSpan > 300 && prefixEnd > prefixStart) {
                if (start < prefixStart) {
                    scanTimelineSlice(db, start, prefixStart, false, step, hrHist, stats, hrPts);
                }
                TimelineCache mid = completedTimeline(db, (int)clampedSpan, step,
                        prefixStart, prefixEnd, epoch);
                stats[0] += mid.count;
                if (mid.count > 0) {
                    if (mid.low < stats[1]) stats[1] = mid.low;
                    if (mid.high > stats[2]) stats[2] = mid.high;
                    for (int b = 30; b <= 240; b++) hrHist[b] += mid.hist[b];
                    for (int i = 0; i < mid.times.length; i++) {
                        hrPts.put(new JSONArray().put(mid.times[i]).put(mid.bpms[i]));
                    }
                }
                scanTimelineSlice(db, prefixEnd, now, true, step, hrHist, stats, hrPts);
            } else {
                scanTimelineSlice(db, start, now, true, step, hrHist, stats, hrPts);
            }
            hrCount = stats[0];
            hrLow = stats[1];
            hrHigh = stats[2];
            hrMedian = PixelWellness.pulseMedian(hrHist, hrCount);
            JSONObject hrObj = new JSONObject();
            hrObj.put("n", hrCount);
            hrObj.put("points", hrPts);
            if (hrCount > 0) {
                hrObj.put("low", hrLow);
                hrObj.put("high", hrHigh);
                hrObj.put("median", hrMedian);
            }
            if (epoch != wellness.pulseGeneration() || boundary != cutoff) return null;
            return new JSONObject().put("span", span).put("start", start)
                    .put("end", now).put("hr", hrObj).toString();
        } catch (RuntimeException | JSONException unavailable) {
            return null;
        }
    }

    // Local to the foreground viewer. Never sent to a backup or paired report.
    JSONObject liveSensors() throws JSONException {
        long at = SystemClock.elapsedRealtime();
        RecorderStats.SensorWindow w = stats.sensorWindow(at);
        int code = sensorCode();
        long lag = Math.max(0, at - radioAt);
        return new JSONObject().put("at",System.currentTimeMillis())
                .put("code",code).put("waitMs",code == 8 ? Math.max(0, retry * 1000L - lag) : 0)
                .put("motion",w.motion).put("optical",w.optical).put("pairs",w.pairs)
                .put("motionAge",w.motionAge).put("opticalAge",w.opticalAge);
    }

    String localSnapshot(int span, boolean includeStorage) {
        try {
            SQLiteDatabase db = getReadableDatabase();
            long now = System.currentTimeMillis() / 1000;
            ZoneId zone = ZoneId.systemDefault();
            closeStale(now);
            long pages = scalar(db, "PRAGMA page_count") - scalar(db, "PRAGMA freelist_count");
            long bytes = pages * scalar(db, "PRAGMA page_size");
            long free = database.getUsableSpace();
            boolean canPulse = free >= 512 * MIB;
            boolean canRaw = bytes < 500 * MIB && free >= 2048 * MIB;
            long midnight = Instant.ofEpochSecond(now).atZone(zone).toLocalDate()
                    .atStartOfDay(zone).toEpochSecond();
            PixelMetrics recent5m = window(db, now - 299);
            PixelMetrics prior5m = window(db, now - 599);
            String rolling = recent5m.window(prior5m);
            long totalFrames = 0, ack = 0, verified = 0;
            try (Cursor row = db.rawQuery("SELECT seq,ack,verified FROM state", null)) {
                if (row.moveToFirst()) {
                    totalFrames = row.getLong(0);
                    ack = row.getLong(1);
                    verified = row.getLong(2);
                }
            }
            String localStatus = (bytes / MIB) + " MiB · " + (totalFrames - ack) + " unsent"
                    + (verified == 0 ? " · Drive unverified" : " · Drive verified " + verified + "/" + totalFrames)
                    + (canRaw ? "" : canPulse ? "\nStorage limit · high rate paused"
                            : "\nLow disk space · recording paused");

            // Incrementally cache today's completed 5m zone counts; scan only the current partial bin.
            int[] activeThresholds = thresholds;
            long epoch = wellness.pulseGeneration();
            long completedEnd = Math.max(midnight, now / 300 * 300);
            ZoneCache baseZones = completedZones(db, midnight, completedEnd, epoch, activeThresholds);
            int[] zones = baseZones.zones.clone();
            int observedToday = baseZones.observed;
            int activeToday = baseZones.active;
            int weightToday = baseZones.weight;
            try (Cursor zRows = db.rawQuery(
                    "SELECT bpm FROM samples WHERE sec>=? AND sec<=? AND bpm BETWEEN 30 AND 240",
                    args(completedEnd, now))) {
                while (zRows.moveToNext()) {
                    int bpm = zRows.getInt(0);
                    int z = PixelMetrics.zone(bpm, activeThresholds);
                    zones[z]++;
                    observedToday++;
                    if (z > 0) activeToday++;
                    weightToday += ZONE_WEIGHTS[z];
                }
            }
            if (observedToday == 0) {
                try (Cursor row = db.rawQuery("SELECT sum(observed),sum(active),sum(weight) " +
                        "FROM blocks WHERE t>=? AND t<?", args(midnight, now + 1))) {
                    if (row.moveToFirst()) {
                        observedToday = row.getInt(0);
                        activeToday = row.getInt(1);
                        weightToday = row.getInt(2);
                    }
                }
            }
            String localMetrics = rolling + "\n" + PixelMetrics.day(
                    observedToday, activeToday, weightToday, activeThresholds[0]);

            long clampedSpan = Math.max(300, Math.min(span, 604800));
            long start = now - clampedSpan;
            JSONObject out = new JSONObject();
            out.put("now", now);
            if (includeStorage) {
                out.put("retention", storageView.snapshot(db, now, drive));
                out.put("phoneDrain", phoneDrain.snapshot());
                out.put("recorderStats", PhoneDrain.summary(this.stats.sample(SystemClock.elapsedRealtime()), null));
                int code = sensorCode();
                out.put("sensorCode",code).put("retrySeconds",code==8 ? retry : 0);
            } else out.put("storageHidden", true);
            out.put("start", start);
            out.put("end", now);
            out.put("span", span);
            // Read independently of chart sampling. A later battery-only row
            // must never hide a valid pulse or move its reading time forward.
            out.put("lastPulse", JSONObject.NULL);
            try (Cursor row = db.rawQuery("SELECT sec,bpm,(rank&3),localId,macId FROM samples " +
                    "WHERE sec BETWEEN ? AND ? AND bpm BETWEEN 30 AND 240 " +
                    "ORDER BY sec DESC LIMIT 1", args(cutoff / 1000, now))) {
                if (row.moveToFirst()) {
                    String from = row.getInt(2) >= 2 ? "pixel"
                            : row.getLong(3) > 0 && row.getLong(4) == 0 ? "history" : "mac";
                    out.put("lastPulse", new JSONObject().put("t", row.getLong(0))
                            .put("bpm", row.getInt(1)).put("source", from));
                }
            }
            out.put("summaryText", localMetrics + "\n" + localStatus + syncMessage + drive.status() + warning + lost);
            out.put("hr5m", recent5m.seconds > 0 ? Math.round((double)recent5m.sum / recent5m.seconds) : JSONObject.NULL);
            out.put("hr5mDelta", recent5m.seconds >= 60 && prior5m.seconds >= 60
                    ? Math.round((double)recent5m.sum / recent5m.seconds - (double)prior5m.sum / prior5m.seconds)
                    : JSONObject.NULL);
            out.put("hrv5m", recent5m.hrv() != null ? Math.round(recent5m.hrv() * 10.0) / 10.0 : JSONObject.NULL);
            out.put("pairs5m", recent5m.pairs);
            out.put("minPairs5m", PixelMetrics.MIN_PAIRS);
            putLastIntervals(db, out, now, (cutoff + 999) / 1000);
            out.put("observedMin", observedToday / 60);
            out.put("activeMin", activeToday / 60);
            out.put("cardio", observedToday >= 60
                    ? Math.round(1000.0 * (1.0 - Math.exp(-weightToday / 7200.0))) / 10.0
                    : JSONObject.NULL);
            JSONArray zArr = new JSONArray();
            for (int z : zones) zArr.put(z);
            out.put("zones", zArr);
            JSONArray thArr = new JSONArray();
            for (int t : activeThresholds) thArr.put(t);
            out.put("thresholds", thArr);
            out.put("dbMiB", Math.round((bytes / (double)MIB) * 10.0) / 10.0);
            out.put("unsent", Math.max(0, totalFrames - ack));
            out.put("lastMacSync", lastMacSync);
            out.put("verified", verified);
            out.put("totalFrames", totalFrames);
            out.put("driveStatus", drive.status().trim());
            out.put("syncMessage", syncMessage.trim());
            out.put("historyStatus", historyMessage);
            out.put("historyStopped", hold.stopped());
            out.put("warning", (warning + lost).trim());
            JSONObject assessment = wellness(now);
            if (assessment != null) out.put("wellness", assessment);
            else out.put("savedWellness", wellness.saved(now, zone, thresholds, cutoff));
            Workouts.Session workout = openWorkout;
            if (workout == null) openPulses.clear();
            out.put("workout", workout == null ? JSONObject.NULL : openPulses.field(workout, now,
                    activeThresholds, cutoff, (from, to, into) -> readPulses(db, from, to, into)));
            metrics = localMetrics;
            return out.toString();
        } catch (RuntimeException | JSONException unavailable) {
            return null;
        }
    }

    private static final String CREATE_WORKOUTS = "CREATE TABLE IF NOT EXISTS workouts(" +
            "id INTEGER PRIMARY KEY, type TEXT, start INTEGER, end INTEGER NULL, state TEXT, " +
            "pauses TEXT, sets TEXT, summary TEXT)";
    private static final String OPEN_WORKOUT = "SELECT id,type,start,end,state,pauses,sets,summary " +
            "FROM workouts WHERE state IN ('live','paused') ORDER BY id DESC LIMIT 1";
    private static final String WORKOUT_ROW = "SELECT id,type,start,end,state,pauses,sets,summary " +
            "FROM workouts WHERE id=? AND state NOT IN ('dismissed','mark')";
    private static final String LIST_WORKOUTS = "SELECT id,type,start,end,state,pauses,sets,summary " +
            "FROM workouts WHERE start>=? AND state IN ('done','suggested') ORDER BY start DESC,id DESC";
    private static final String INSERT_WORKOUT = "INSERT INTO workouts" +
            "(type,start,end,state,pauses,sets,summary) VALUES(?,?,?,?,?,?,?)";
    private static final String UPDATE_WORKOUT = "UPDATE workouts " +
            "SET end=?,state=?,pauses=?,sets=?,summary=? WHERE id=?";
    // The start guards against a reused id, the state against a later delete.
    private static final String SAVE_SUMMARY = "UPDATE workouts " +
            "SET summary=? WHERE id=? AND start=? AND state<>'dismissed'";
    // Naming the type of a suggestion also keeps it.
    private static final String CHANGE_TYPE = "UPDATE workouts SET type=?," +
            "state=CASE state WHEN 'suggested' THEN 'done' ELSE state END WHERE id=? AND state<>'dismissed'";
    private static final String KEEP_WORKOUT = "UPDATE workouts " +
            "SET state='done' WHERE id=? AND state='suggested'";
    private static final String DISMISS_WORKOUT = "UPDATE workouts " +
            "SET state='dismissed' WHERE id=? AND state='suggested'";
    // A deleted workout stays as a label, so the finder cannot suggest it again.
    private static final String DELETE_WORKOUT = "UPDATE workouts " +
            "SET state='dismissed',end=coalesce(end,max(start,?)),sets='[]',summary=NULL " +
            "WHERE id=? AND state<>'dismissed'";
    private static final String SLEEP_MARKS = "SELECT start,end,type FROM workouts " +
            "WHERE state='mark' AND end>? ORDER BY id";
    // A correction replaces earlier ones that it covers completely.
    private static final String REPLACE_MARKS = "DELETE FROM workouts " +
            "WHERE state='mark' AND start>=? AND end<=?";
    private static final String CLEAR_MARKS = "DELETE FROM workouts " +
            "WHERE state='mark' AND start<? AND end>?";
    private static final String DISCARD_WORKOUT = "DELETE FROM workouts WHERE id=?";
    // rawQuery binds text. Compare columns directly so integer affinity applies.
    private static final String COVERED = "SELECT start,end FROM workouts " +
            "WHERE state<>'mark' AND (end IS NULL OR end>?)";
    private static final String OVERLAPS = "SELECT count(*) " +
            "FROM workouts WHERE start<? AND (end IS NULL OR end>?) AND state<>'mark'";
    private static final String PULSES = "SELECT sec,bpm FROM samples WHERE sec>=? AND sec<=? " +
            "AND bpm BETWEEN 30 AND 240 ORDER BY sec";
    private static final String LAST_PULSE = "SELECT coalesce(max(sec),-1) FROM samples " +
            "WHERE sec>=? AND sec<=? AND bpm BETWEEN 30 AND 240";
    private static final String BLOCK_ROWS = "SELECT t,observed,total,active,weight FROM blocks " +
            "WHERE t>=? AND t<?";
    private static final String PENDING_IN = "SELECT t FROM pending_blocks WHERE t>=? AND t<?";
    // For a block not yet rolled up.
    private static final String SAMPLE_SUMS = "SELECT count(*),sum(bpm),sum(bpm>=?)," +
            "sum(CASE WHEN bpm<? THEN 0 WHEN bpm<? THEN 1 WHEN bpm<? THEN 2 WHEN bpm<? THEN 3 " +
            "WHEN bpm<? THEN 5 ELSE 8 END) FROM samples WHERE sec>=? AND sec<? " +
            "AND bpm BETWEEN 30 AND 240";
    private static final String HELD = "SELECT coalesce(sum(observed),0) FROM blocks WHERE t>=? AND t<=?";

    private static Workouts.Session session(Cursor row) throws JSONException {
        return Workouts.Session.read(row.getLong(0), row.getString(1), row.getLong(2),
                row.isNull(3) ? null : row.getLong(3), row.getString(4), row.getString(5),
                row.getString(6));
    }

    // Workout rows change only on the writer, in order with recording. Callers
    // are background threads which hold no lock on this store.
    private <T> T onWriter(Callable<T> work, T failed) {
        try {
            return writer.submit(work).get();
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        } catch (ExecutionException | RuntimeException unavailable) {
            // Report the action as not done.
        }
        return failed;
    }

    private static int change(SQLiteDatabase db, String sql, Object... values) {
        try (SQLiteStatement stmt = db.compileStatement(sql)) {
            for (int i = 0; i < values.length; i++) {
                if (values[i] == null) stmt.bindNull(i + 1);
                else if (values[i] instanceof String) stmt.bindString(i + 1, (String)values[i]);
                else stmt.bindLong(i + 1, ((Number)values[i]).longValue());
            }
            return stmt.executeUpdateDelete();
        }
    }

    private static long insert(SQLiteDatabase db, Workouts.Session s, String summary) throws JSONException {
        try (SQLiteStatement stmt = db.compileStatement(INSERT_WORKOUT)) {
            stmt.bindString(1, s.type);
            stmt.bindLong(2, s.start);
            if (s.end == null) stmt.bindNull(3); else stmt.bindLong(3, s.end);
            stmt.bindString(4, s.state);
            stmt.bindString(5, s.pausesJson().toString());
            stmt.bindString(6, s.setsJson().toString());
            if (summary == null) stmt.bindNull(7); else stmt.bindString(7, summary);
            long id = stmt.executeInsert();
            if (id < 0) throw new IllegalStateException("Workout insert failed");
            return id;
        }
    }

    // Both ends inclusive. Nothing from before the collection start.
    private Workouts.Pulses pulses(SQLiteDatabase db, long from, long to) {
        Workouts.Pulses result = new Workouts.Pulses();
        readPulses(db, from, to, result);
        return result;
    }

    private void readPulses(SQLiteDatabase db, long from, long to, Workouts.Pulses into) {
        try (Cursor rows = db.rawQuery(PULSES, args(Math.max(from, (cutoff + 999) / 1000), to))) {
            while (rows.moveToNext()) into.add(rows.getLong(0), rows.getInt(1));
        }
    }

    // Reads and shapes on the caller, so that a long workout does not hold up
    // recording, then commits on the writer. Returns the saved id, 0 when
    // discarded or not saved, or null when the workout changed meanwhile.
    private Long closeWorkout(Workouts.Session open, long at) throws JSONException {
        SQLiteDatabase reader = getReadableDatabase();
        Workouts.Close close = new Workouts.Close(open, at, thresholds,
                (from, to, into) -> readPulses(reader, from, to, into));
        return onWriter(() -> {
            if (!close.fits(openWorkout)) return null;
            SQLiteDatabase db = getWritableDatabase();
            Workouts.Session done = close.done;
            long id = 0;
            if (close.summary == null) {
                change(db, DISCARD_WORKOUT, done.id);
            } else {
                if (change(db, UPDATE_WORKOUT, done.end, done.state, done.pausesJson().toString(),
                        done.setsJson().toString(), close.summary, done.id) != 1) {
                    throw new IllegalStateException("Missing workout");
                }
                id = done.id;
            }
            openWorkout = null;
            return id;
        }, 0L);
    }

    // A forgotten workout ends the next time the store is read.
    private void closeStale(long now) {
        Workouts.Session open = openWorkout;
        if (open == null || !open.stale(now)) return;
        try {
            long last = scalar(getReadableDatabase(), LAST_PULSE,
                    Math.max(open.start, (cutoff + 999) / 1000), open.start + Workouts.STALE);
            closeWorkout(open, Workouts.closeAt(open.start, last));
        } catch (RuntimeException | JSONException unavailable) {
            // Still open. The next read tries again.
        }
    }

    private long readClock() {
        long now = System.currentTimeMillis() / 1000;
        getReadableDatabase(); // loads the open workout
        closeStale(now);
        return now;
    }

    boolean workoutOpen() {
        try {
            readClock();
            return openWorkout != null;
        } catch (RuntimeException unavailable) {
            return false;
        }
    }

    boolean workoutLive() {
        try {
            readClock();
            Workouts.Session open = openWorkout;
            return open != null && Workouts.LIVE.equals(open.state);
        } catch (RuntimeException unavailable) {
            return false;
        }
    }

    boolean workoutStart(String type) {
        if (type == null || !Workouts.TYPES.contains(type)) return false;
        try {
            long now = readClock();
            return onWriter(() -> {
                if (openWorkout != null) return false;
                Workouts.Session next = Workouts.Session.begin(0, type, now);
                long id = insert(getWritableDatabase(), next, null);
                openWorkout = Workouts.Session.begin(id, type, now);
                return true;
            }, false);
        } catch (RuntimeException unavailable) {
            return false;
        }
    }

    private boolean changeOpen(UnaryOperator<Workouts.Session> step) {
        return onWriter(() -> {
            Workouts.Session open = openWorkout;
            Workouts.Session next = open == null ? null : step.apply(open);
            if (next == null || change(getWritableDatabase(), UPDATE_WORKOUT, null, next.state,
                    next.pausesJson().toString(), next.setsJson().toString(), null, next.id) != 1) {
                return false;
            }
            openWorkout = next;
            return true;
        }, false);
    }

    boolean workoutPause() {
        try {
            long now = readClock();
            return changeOpen(open -> open.pause(now));
        } catch (RuntimeException unavailable) {
            return false;
        }
    }

    boolean workoutResume() {
        try {
            long now = readClock();
            return changeOpen(open -> open.resume(now));
        } catch (RuntimeException unavailable) {
            return false;
        }
    }

    boolean workoutSet(int reps) {
        try {
            long now = readClock();
            return changeOpen(open -> open.addSet(reps, now));
        } catch (RuntimeException unavailable) {
            return false;
        }
    }

    long workoutFinish() {
        try {
            long now = readClock();
            for (Workouts.Session open = openWorkout; open != null; open = openWorkout) {
                Long id = closeWorkout(open, now);
                if (id != null) return id;
            }
            return 0;
        } catch (RuntimeException | JSONException unavailable) {
            return 0;
        }
    }

    boolean workoutType(long id, String type) {
        if (type == null || !Workouts.TYPES.contains(type)) return false;
        return onWriter(() -> {
            if (change(getWritableDatabase(), CHANGE_TYPE, type, id) != 1) return false;
            Workouts.Session open = openWorkout;
            if (open != null && open.id == id) openWorkout = open.retype(type);
            return true;
        }, false);
    }

    boolean workoutKeep(long id) {
        return onWriter(() -> change(getWritableDatabase(), KEEP_WORKOUT, id) == 1, false);
    }

    boolean workoutDismiss(long id) {
        return onWriter(() -> change(getWritableDatabase(), DISMISS_WORKOUT, id) == 1, false);
    }

    boolean workoutDelete(long id) {
        long now = System.currentTimeMillis() / 1000;
        return onWriter(() -> {
            if (change(getWritableDatabase(), DELETE_WORKOUT, now, id) != 1) return false;
            Workouts.Session open = openWorkout;
            if (open != null && open.id == id) openWorkout = null;
            return true;
        }, false);
    }

    /** Saves the owner's sleep times together, or none of them. */
    boolean sleepMarks(List<SleepModel.Mark> marks) {
        long now = System.currentTimeMillis() / 1000;
        if (!SleepModel.valid(marks, Math.max((cutoff + 999) / 1000, now - 30 * DAY), now)) return false;
        return changeSleep(db -> {
            for (SleepModel.Mark m : marks) {
                change(db, REPLACE_MARKS, m.start, m.end);
                insert(db, new Workouts.Session(0, m.asleep ? Workouts.ASLEEP : Workouts.AWAKE, m.start,
                        m.end, Workouts.MARK, new ArrayList<>(), new ArrayList<>()), null);
            }
        });
    }

    /** Back to the app's own times for one stretch. */
    boolean sleepAuto(long from, long to) {
        return from < to && changeSleep(db -> change(db, CLEAR_MARKS, to, from));
    }

    private interface SleepChange { void run(SQLiteDatabase db) throws JSONException; }

    private boolean changeSleep(SleepChange step) {
        return onWriter(() -> {
            SQLiteDatabase db = getWritableDatabase();
            db.beginTransactionNonExclusive();
            try {
                step.run(db);
                db.setTransactionSuccessful();
            } finally { db.endTransaction(); }
            wellness.coverageChanged();
            corrected++;
            return true;
        }, false);
    }

    /** One view of stored data for the page, or null when it can be retried. */
    String view(String name) {
        if (name == null) return null;
        try {
            long now = readClock();
            SQLiteDatabase db = getReadableDatabase();
            JSONObject out;
            if (name.equals("day")) out = dayView(db, now);
            else if (name.equals("workouts")) out = workoutsView(db, now);
            else if (name.matches("night:\\d{4}-\\d\\d-\\d\\d")) out = nightView(db, now, name.substring(6));
            else if (name.matches("workout:\\d{1,12}")) {
                out = workoutView(db, now, Long.parseLong(name.substring(8)));
            } else return null;
            return out == null ? null : out.put("view", name).put("asOf", now).toString();
        } catch (RuntimeException | JSONException unavailable) {
            return null;
        }
    }

    // Start or reuse the report's analysis. Null until one exists for today
    // under the current time zone, thresholds and collection start.
    private Nightly nightly(long now, ZoneId zone) {
        wellness(now);
        Nightly last = nightly;
        return last != null && last.corrected == corrected && last.zone.equals(zone) && last.limits == thresholds
                && last.cutoff == cutoff && Instant.ofEpochSecond(last.asOf).atZone(zone).toLocalDate()
                .equals(Instant.ofEpochSecond(now).atZone(zone).toLocalDate()) ? last : null;
    }

    // {observed, sum, zone 1 or higher, weight} by five-minute block, from the
    // rollups. Those assume default zones, so reuse the analysis's personalized
    // weights otherwise. Sum samples only for blocks not yet rolled up.
    private TreeMap<Long, int[]> blockSums(SQLiteDatabase db, long from, long to, int[] limits) {
        from = Math.max(from, (cutoff + 999) / 1000);
        TreeMap<Long, int[]> result = new TreeMap<>();
        try (Cursor rows = db.rawQuery(BLOCK_ROWS, args(from, to))) {
            while (rows.moveToNext()) {
                result.put(rows.getLong(0), new int[]{rows.getInt(1), rows.getInt(2), rows.getInt(3),
                        rows.getInt(4)});
            }
        }
        if (!Arrays.equals(limits, PixelMetrics.DEFAULT_ZONES)) personalize(db, result, limits);
        if (deferOpenBlock) {
            try (Cursor pending = db.rawQuery(PENDING_IN, args(from, to))) {
                while (pending.moveToNext()) {
                    long t = pending.getLong(0);
                    try (Cursor row = db.rawQuery(SAMPLE_SUMS, args(limits[0], limits[0], limits[1],
                            limits[2], limits[3], limits[4], t, t + 300))) {
                        if (row.moveToFirst() && row.getInt(0) > 0) {
                            result.put(t, new int[]{row.getInt(0), row.getInt(1), row.getInt(2),
                                    row.getInt(3)});
                        }
                    }
                }
            }
        }
        return result;
    }

    // The derived slots belong to the analysis worker, so fill them there.
    private void personalize(SQLiteDatabase db, TreeMap<Long, int[]> sums, int[] limits) {
        List<PixelWellness.Bin> bins = new ArrayList<>();
        for (Map.Entry<Long, int[]> block : sums.entrySet()) {
            PixelWellness.Bin b = new PixelWellness.Bin(block.getKey());
            b.seconds = block.getValue()[0];
            bins.add(b);
        }
        try {
            analysis.submit(() -> derived.weights(bins, limits,
                    (dirty, zones) -> readWeights(db, dirty, zones))).get();
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("Zones unavailable", interrupted);
        } catch (ExecutionException unavailable) {
            throw new IllegalStateException("Zones unavailable", unavailable);
        }
        for (PixelWellness.Bin b : bins) {
            int[] sum = sums.get(b.t);
            sum[2] = b.active;
            sum[3] = Math.max(0, b.weight);
        }
    }

    private JSONObject dayView(SQLiteDatabase db, long now) throws JSONException {
        ZoneId zone = ZoneId.systemDefault();
        int[] limits = thresholds;
        long end = now / 300 * 300;
        LocalDate today = Instant.ofEpochSecond(now).atZone(zone).toLocalDate();
        long midnight = today.atStartOfDay(zone).toEpochSecond();
        long seen = pastDays.open(zone, limits, cutoff, today.minusDays(7));
        List<DayViews.Past> previous = new ArrayList<>();
        for (int back = 7; back >= 1; back--) {
            LocalDate date = today.minusDays(back);
            DayViews.Past past = pastDays.get(date);
            if (past == null) {
                past = DayViews.past(date, zone, blockSums(db, date.atStartOfDay(zone).toEpochSecond(),
                        date.plusDays(1).atStartOfDay(zone).toEpochSecond(), limits));
                pastDays.put(seen, past);
            }
            previous.add(past);
        }
        Nightly analysed = nightly(now, zone);
        JSONArray stress = null;
        if (analysed != null) {
            stress = new JSONArray();
            for (double[] s : analysed.result.stressToday) {
                stress.put(new JSONArray().put((long)s[0]).put(s[1]));
            }
        }
        return DayViews.day(now, zone, blockSums(db, Math.min(midnight, end - DAY), end, limits),
                loadBins(db, Math.max(end - DAY, (cutoff + 999) / 1000), end, cutoff), stress, previous);
    }

    private JSONObject nightView(SQLiteDatabase db, long now, String wake) throws JSONException {
        JSONObject out = new JSONObject().put("start", JSONObject.NULL).put("end", JSONObject.NULL)
                .put("episodes", new JSONArray()).put("bins", new JSONArray());
        LocalDate date;
        try {
            date = LocalDate.parse(wake);
        } catch (DateTimeException impossible) {
            return out;
        }
        Nightly analysed = nightly(now, ZoneId.systemDefault());
        if (analysed == null) return null;
        List<PixelWellness.Day> days = new ArrayList<>(analysed.result.priorDays);
        days.addAll(analysed.result.days);
        for (PixelWellness.Day day : days) {
            if (!day.date.equals(date)) continue;
            out.put("episodes", episodesJson(day.episodes));
            long from = day.restMin == null ? Long.MAX_VALUE : day.start, to = day.restMin == null ? 0 : day.end;
            for (List<PixelWellness.Episode> sleeps : Arrays.asList(day.episodes, day.unsure)) {
                for (PixelWellness.Episode e : sleeps) {
                    from = Math.min(from, e.start);
                    to = Math.max(to, e.end);
                }
            }
            if (to == 0) continue;
            Map<Long, double[]> vitals = new TreeMap<>();
            for (double[] v : day.vitals) vitals.put((long)v[0], new double[]{v[1], v[2]});
            long lo = Math.max((from - 1800) / 300 * 300, (cutoff + 999) / 1000);
            if (day.restMin != null) out.put("start", day.start).put("end", day.end);
            out.put("bins", DayViews.night(from, to, now, loadBins(db, lo, to + 1800, cutoff), vitals));
        }
        return out;
    }

    // Recompute only while the figures can still change: for two days, after the
    // zones change, or when a summary has gaps and more pulse has arrived around
    // it. Keep the better summary for when the samples expire.
    private JSONObject workoutDetail(SQLiteDatabase db, Cursor row, long now) throws JSONException {
        Workouts.Session s = session(row);
        String saved = row.getString(7);
        JSONObject kept = saved == null ? null : new JSONObject(saved);
        // Counted before reading samples, so a later commit is noticed.
        long from = s.start / 300 * 300, to = s.until(now) + Workouts.DROP_TAIL;
        int[] limits = thresholds;
        if (Workouts.reuse(s, kept, now, limits, () -> scalar(db, HELD, from, to))) {
            return Workouts.current(kept, s);
        }
        long held = s.open() ? 0 : scalar(db, HELD, from, to);
        JSONObject fresh = Workouts.detail(s, pulses(db, s.start, to), now, limits);
        if (!s.open()) fresh.put("motion", Workouts.json(Workouts.motion(s, minutes(db, s.start / 60 * 60, s.end))));
        JSONObject result = Workouts.latest(fresh, kept);
        if (!s.open()) {
            String text = result.put("held", held).toString();
            if (!text.equals(saved)) {
                writer.execute(() -> {
                    try {
                        change(getWritableDatabase(), SAVE_SUMMARY, text, s.id, s.start);
                    } catch (RuntimeException unavailable) {
                        // The next read recomputes it.
                    }
                });
            }
        }
        return Workouts.shown(result);
    }

    private JSONObject workoutView(SQLiteDatabase db, long now, long id) throws JSONException {
        try (Cursor row = db.rawQuery(WORKOUT_ROW, args(id))) {
            return new JSONObject().put("item",
                    row.moveToFirst() ? workoutDetail(db, row, now) : JSONObject.NULL);
        }
    }

    private JSONObject workoutsView(SQLiteDatabase db, long now) throws JSONException {
        try {
            findWorkouts(db, now);
        } catch (RuntimeException unavailable) {
            // Suggestions are optional. Show the saved workouts.
        }
        JSONArray items = new JSONArray();
        try (Cursor row = db.rawQuery(LIST_WORKOUTS, args(now - 60 * DAY))) {
            while (row.moveToNext()) items.put(Workouts.brief(workoutDetail(db, row, now)));
        }
        return new JSONObject().put("items", items);
    }

    private List<ExerciseModel.Minute> minutes(SQLiteDatabase db, long from, long to) {
        List<ExerciseModel.Minute> result = new ArrayList<>();
        if (!hasMinutes) return result;
        try (Cursor row = db.rawQuery("SELECT t,windows,kind,steps,gym FROM exercise_minutes " +
                "WHERE t>=? AND t<? ORDER BY t", args(from, to))) {
            while (row.moveToNext()) {
                result.add(new ExerciseModel.Minute(row.getLong(0), row.getInt(1), row.getInt(2),
                        row.getInt(3), row.getInt(4)));
            }
        }
        return result;
    }

    // At most once per completed five-minute boundary, and only with rests
    // analysed in that same slot. Reads here, then inserts on the writer.
    private void findWorkouts(SQLiteDatabase db, long now) throws JSONException {
        long slot = now / 300;
        ZoneId zone = ZoneId.systemDefault();
        if (searched == slot) return;
        Nightly analysed = nightly(now, zone);
        if (analysed == null || analysed.asOf / 300 != slot) return;
        int[] limits = thresholds;
        long hi = slot * 300, lo = Math.max(hi - 2 * DAY, (cutoff + 999) / 1000);
        List<PixelWellness.Day> days = new ArrayList<>(analysed.result.priorDays);
        days.addAll(analysed.result.days);
        List<long[]> excluded = new ArrayList<>();
        Double resting = null;
        for (PixelWellness.Day day : days) {
            if (day.rhr != null) resting = day.rhr;
            if (day.restMin != null) excluded.add(new long[]{day.start, day.end});
            for (PixelWellness.Episode e : day.episodes) excluded.add(new long[]{e.start, e.end});
        }
        try (Cursor row = db.rawQuery(COVERED, args(lo))) {
            while (row.moveToNext()) {
                excluded.add(new long[]{row.getLong(0), row.isNull(1) ? Long.MAX_VALUE : row.getLong(1)});
            }
        }
        Map<Long, PixelWellness.Bin> motion = loadBins(db, lo, hi, cutoff);
        List<WorkoutFinder.Window> windows = new ArrayList<>();
        for (Map.Entry<Long, int[]> block : blockSums(db, lo, hi, limits).entrySet()) {
            int[] p = block.getValue();
            PixelWellness.Bin b = motion.get(block.getKey());
            windows.add(new WorkoutFinder.Window(block.getKey(),
                    p[0] == 0 ? null : (double)p[1] / p[0], p[0], p[2],
                    b == null || b.motion < 60 ? null : b.activeFraction()));
        }
        for (WorkoutFinder.Found found : WorkoutFinder.find(minutes(db, lo, hi), windows, resting,
                excluded, limits, hi)) {
            Workouts.Session s = new Workouts.Session(0, found.type, found.start, found.end,
                    Workouts.SUGGESTED, new ArrayList<>(), new ArrayList<>());
            Workouts.Pulses pulses = pulses(db, s.start, s.end + Workouts.DROP_TAIL);
            JSONObject wrist = Workouts.motion(s, minutes(db, s.start / 60 * 60, s.end));
            if (!onWriter(() -> {
                SQLiteDatabase out = getWritableDatabase();
                // A workout may have been saved since the covered spans were read.
                if (scalar(out, OVERLAPS, s.end, s.start) == 0) {
                    long id = insert(out, s, null);
                    Workouts.Session stored = new Workouts.Session(id, s.type, s.start, s.end, s.state,
                            s.pauses, s.sets);
                    change(out, SAVE_SUMMARY, Workouts.detail(stored, pulses, now, limits)
                            .put("motion", Workouts.json(wrist)).toString(), id, s.start);
                }
                return true;
            }, false)) return;
        }
        searched = slot;
    }

    private void refresh(long delay) {
        if (!refreshPending.compareAndSet(false, true)) return;
        writer.schedule(() -> {
            stats.count(RecorderStats.Count.REFRESHES);
            try {
                SQLiteDatabase db = getReadableDatabase();
                long pages = scalar(db, "PRAGMA page_count") - scalar(db, "PRAGMA freelist_count");
                long bytes = pages * scalar(db, "PRAGMA page_size");
                long free = database.getUsableSpace();
                pulseAllowed = free >= 512 * MIB;
                rawAllowed = bytes < 500 * MIB && free >= 2048 * MIB;
                // Rolling RR/HR is computed by the visible snapshot worker.
                // Storage admission on the recorder queue needs only counters.
                try (Cursor row = db.rawQuery("SELECT seq,ack,verified,since FROM state", null)) {
                    row.moveToFirst();
                    cutoff = row.getLong(3);
                    long total = row.getLong(0);
                    status = (bytes / MIB) + " MiB · " + (total - row.getLong(1)) + " unsent"
                            + (row.getLong(2) == 0 ? " · Drive unverified" :
                            " · Drive verified " + row.getLong(2) + "/" + total)
                            + (rawAllowed ? "" : pulseAllowed ? "\nStorage limit · high rate paused"
                                    : "\nLow disk space · recording paused");
                }
            } catch (RuntimeException unavailable) {
                rawAllowed = pulseAllowed = false;
                status = "Storage unavailable · local data retained";
            } finally {
                refreshPending.set(false);
            }
        }, delay, TimeUnit.MILLISECONDS);
    }
}
