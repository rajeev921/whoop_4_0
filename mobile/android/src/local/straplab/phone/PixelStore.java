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
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Consumer;

/** App-private, offline-first journal. The DB owns the source identity and both
 * cursors. No preference write or UI refresh can advance either cursor. */
final class PixelStore extends SQLiteOpenHelper {
    // Checked against the packaged manifest by the offline builder.
    private static final int REPORT_BUILD = 42;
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
    private volatile boolean hasCoverage;
    private volatile boolean hasHistoryMotion;
    private volatile boolean deferOpenBlock;
    private boolean blockScheduled; // accessed only on writer
    private final ArrayDeque<Reading> queue = new ArrayDeque<>();
    private boolean draining;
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
    private boolean archiveReading;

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
        // Keep the existing journal and its version readable by older recorders.
        // A disabled grant keeps the independently verified interval for re-pairing.
        if (!db.isReadOnly()) {
            db.execSQL("CREATE TABLE IF NOT EXISTS history_access(slot INTEGER PRIMARY KEY," +
                    " since INTEGER NOT NULL, pageLimit INTEGER NOT NULL, cursor INTEGER NOT NULL," +
                    " pending INTEGER NOT NULL, wrap INTEGER NOT NULL," +
                    " previous INTEGER NOT NULL, next INTEGER NOT NULL)");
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
        try (Cursor row = db.rawQuery("SELECT since,pageLimit,cursor,pending,wrap,previous,next " +
                "FROM history_access WHERE slot=1 AND cursor>0 AND since=(SELECT since FROM state)", null)) {
            if (!row.moveToFirst()) return null;
            return new HistoryReader.Grant(row.getLong(0), row.getInt(1), row.getInt(2),
                    row.getInt(3), row.getInt(4), row.getInt(5), row.getInt(6));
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
        db.execSQL("INSERT INTO history_access VALUES(1,?,?,?,?,?,0,0) ON CONFLICT(slot) DO UPDATE SET " +
                "since=excluded.since,pageLimit=excluded.pageLimit,cursor=excluded.cursor," +
                "pending=excluded.pending,wrap=excluded.wrap," +
                "previous=CASE WHEN " + same + " THEN previous ELSE 0 END," +
                "next=CASE WHEN " + same + " THEN next ELSE 0 END",
                new Object[]{incoming.since, incoming.limit, incoming.cursor, incoming.pending, incoming.wrap});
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
            if (draining) return;
            draining = true;
        }
        writer.execute(this::drain);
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
        long start = PulseDecoder.u32(marker, 0), count = PulseDecoder.u32(marker, 4);
        long stop = PulseDecoder.u32(marker, 25);
        if (count < 1 || count > 256 || count >= seq || start <= active.limit || stop <= start
                || stop - start > 14 || stop > active.next || PulseDecoder.u32(marker, 29) != active.wrap) return;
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
                && batch.items.size() > 1 && batch.items.size() <= 257);
        // Validate the proposed endpoints before allocating any sequence
        // numbers. They do not become an authorized checkpoint until readback.
        HistoryReader.Grant proposed = new HistoryReader.Grant(active.since, active.limit,
                active.cursor, active.pending, active.wrap, batch.start, batch.stop);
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
                    requireHistory(item.raw.length == 40 && PulseDecoder.u32(item.raw, 0) == batch.start
                            && PulseDecoder.u32(item.raw, 4) == batch.items.size() - 1
                            && PulseDecoder.u32(item.raw, 25) == batch.stop
                            && PulseDecoder.u32(item.raw, 29) == active.wrap);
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
        if (deferred) scheduleBlock((open + 300) * 1000 - System.currentTimeMillis());
        invalidateCommitted(dirty, false);
        warning = "";
        // This cache must never participate in a frame commit or its retry.
        // Missing coverage is preferable to a failed or duplicated recording.
        if (hasCoverage) {
            try {
                for (Reading frame : group) {
                    if (frame.ms >= cutoff && "data".equals(frame.channel)) {
                        saveCoverage(waves.accept(frame.ms / 1000, frame.raw));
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
        if (b == null || b.motion + b.paired == 0) return;
        // At most 4,320 small rows, no raw bytes. Only this Pixel contributes.
        long slot = b.t / 300 % (15 * 288);
        getWritableDatabase().execSQL(
                "INSERT INTO wellness_motion VALUES(?,?,?,?,?) ON CONFLICT(slot) DO UPDATE SET " +
                "motion=MIN(300,excluded.motion + CASE WHEN t=excluded.t THEN motion ELSE 0 END)," +
                "moving=MIN(300,excluded.moving + CASE WHEN t=excluded.t THEN moving ELSE 0 END)," +
                "paired=MIN(300,excluded.paired + CASE WHEN t=excluded.t THEN paired ELSE 0 END)," +
                "t=excluded.t WHERE excluded.t>=t",
                new Object[]{slot, b.t, b.motion, b.moving, b.paired});
        stats.count(RecorderStats.Count.COVERAGE_WRITES);
        // A rollover can commit after analysis for the new slot has started.
        // Invalidate wellness independently of pulse/zone/timeline caches.
        wellness.coverageChanged();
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
            recoverable=PhoneArchive.through(db);
            if (recoverable<=ack || recoverable>highest) throw new RestoreRequired();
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
                reports.driveAware ? Boolean.valueOf(drive.independent()) : null,liveProof);
    }

    void backupMode(DriveBackup.Mode mode) { drive.select(mode); }

    // The single Drive worker sets this before selecting a range. Share
    // accept's monitor only for the transition, never across a transfer.
    synchronized void checkingArchive(boolean checking) { archiveReading=checking; }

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
        boolean prune = !archiveReading && mono >= nextPrune && (reply.verified > 0 || reply.macVerified > 0);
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
                moreDue = PixelRetention.prune(db, reply, now, pending);
            }
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
        stats.count(RecorderStats.Count.SYNC_WRITES);
        if (updated == null || grant == null || !updated.sameArchive(grant)) historyReady = false;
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
        // Existing blocks use default weights. Recompute only missing or
        // invalidated personalized weights in the visible and comparison weeks.
        if (!Arrays.equals(limits, PixelMetrics.DEFAULT_ZONES)) {
            long first = Math.max(lo, today.minusDays(PixelWellness.LOOKBACK_DAYS - 1)
                    .atStartOfDay(zone).toEpochSecond());
            derived.weights(bins.tailMap(first).values(), limits,
                    (dirty, zones) -> readWeights(db, dirty, zones));
        }
        PixelWellness result = new PixelWellness(new ArrayList<>(bins.values()), zone, now,
                b -> respiratory(db, b.t));
        int baselineNights = result.days.get(result.days.size()-1).baselineNights;
        Object stressVal = nullable(result.stress);
        Object stressAtVal = result.stress == null ? JSONObject.NULL : result.stressAt;
        return new JSONObject().put("asOf", now).put("zone", zone.getId()).put("phoneFirst", true)
                .put("days", daysJson(result.days)).put("priorDays", daysJson(result.priorDays))
                .put("baselineNights", baselineNights)
                .put("stress", stressVal).put("stressAt", stressAtVal)
                .put("stressSource", result.stress == null ? JSONObject.NULL :
                        result.stressHistory ? "history" : "pixel")
                .put("stressReason", result.stressReason).put("stressWindows", result.stressWindows)
                .put("lastStress", result.lastStress == null ? JSONObject.NULL :
                        new JSONObject().put("t", result.lastStressAt).put("v", result.lastStress)
                                .put("source", result.lastStressHistory ? "history" : "pixel"));
    }

    private static JSONArray daysJson(List<PixelWellness.Day> days) throws JSONException {
        JSONArray recent = new JSONArray();
        for (PixelWellness.Day d : days) {
            JSONArray episodes = new JSONArray();
            for (PixelWellness.Episode e : d.episodes) {
                episodes.put(new JSONObject().put("kind", e.kind).put("start", e.start)
                        .put("end", e.end).put("restMin", e.restMin));
            }
            JSONArray inputs = new JSONArray();
            if (d.recoveryInputs != null) for (double value : d.recoveryInputs) inputs.put(value);
            recent.put(new JSONObject().put("date", d.date.toString())
                    .put("periods",d.periods).put("recoveryInputs",inputs)
                    .put("start", d.restMin == null ? JSONObject.NULL : d.start)
                    .put("end", d.restMin == null ? JSONObject.NULL : d.end)
                    .put("episodes", episodes).put("breakMin", d.breakMin)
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

    // Both tables use an integer primary key. A batch of sparse repairs
    // should visit at most 300 sample seconds per affected block.
    private static void readWeights(SQLiteDatabase db, List<PixelWellness.Bin> dirty, int[] limits) {
        long[] params = new long[5 + dirty.size()];
        for (int i = 0; i < 5; i++) params[i] = limits[i];
        StringBuilder placeholders = new StringBuilder();
        for (int i = 0; i < dirty.size(); i++) {
            params[i + 5] = dirty.get(i).t;
            placeholders.append(i == 0 ? "?" : ",?");
        }
        String sql = "SELECT b.t, (SELECT SUM(CASE WHEN bpm<? THEN 0 " +
                "WHEN bpm<? THEN 1 WHEN bpm<? THEN 2 WHEN bpm<? THEN 3 WHEN bpm<? THEN 5 " +
                "ELSE 8 END) FROM samples WHERE sec>=b.t AND sec<b.t+300 AND bpm BETWEEN 30 AND 240) " +
                "FROM blocks b WHERE b.t IN (" + placeholders + ") ORDER BY b.t";
        try (Cursor rows = db.rawQuery(sql, args(params))) {
            for (PixelWellness.Bin b : dirty) {
                if (!rows.moveToNext() || rows.getLong(0) != b.t) {
                    throw new IllegalStateException("Missing personalized zone samples");
                }
                b.weight = rows.isNull(1) ? -1 : rows.getInt(1);
            }
        }
    }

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
            out.put("warning", (warning + lost).trim());
            JSONObject assessment = wellness(now);
            if (assessment != null) out.put("wellness", assessment);
            else out.put("savedWellness", wellness.saved(now, zone, thresholds, cutoff));
            metrics = localMetrics;
            return out.toString();
        } catch (RuntimeException | JSONException unavailable) {
            return null;
        }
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
