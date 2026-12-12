package local.straplab.phone;

import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;
import android.os.Build;

import org.json.JSONException;

import java.io.File;
import java.time.LocalDate;
import java.time.ZoneId;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

/** App-private, offline-first journal. The DB owns the source identity and both
 * cursors. No preference write or UI refresh can advance either cursor. */
final class PixelStore extends SQLiteOpenHelper {
    private static final long MIB = 1024L * 1024, DAY = 86400;
    private static final String NAME = "pixel-v1.sqlite";
    private static PixelStore instance;

    static synchronized PixelStore get(Context app) {
        if (instance == null) instance = new PixelStore(app.getApplicationContext());
        return instance;
    }

    private final File database;
    private final DriveBackup drive;
    private final ScheduledExecutorService writer = Executors.newSingleThreadScheduledExecutor();
    private final ArrayDeque<Reading> queue = new ArrayDeque<>();
    private boolean draining;
    private final AtomicBoolean refreshPending = new AtomicBoolean();
    private volatile long cutoff;
    private volatile boolean rawAllowed, pulseAllowed;
    private volatile String metrics = "Loading local history…", status = "", warning = "", lost = "";
    private volatile String syncMessage = "";
    private long nextPrune;

    private PixelStore(Context app) {
        // Android's default corruption handler can delete a damaged database.
        // Leave the original intact so that it remains recoverable.
        super(app, NAME, null, 2, db -> { throw new IllegalStateException("Recorder needs recovery"); });
        database = app.getDatabasePath(NAME);
        setWriteAheadLoggingEnabled(true);
        drive = new DriveBackup(this, app);
        refresh(0);
    }

    @Override public void onConfigure(SQLiteDatabase db) {
        if (Build.VERSION.SDK_INT >= 30) db.execPerConnectionSQL("PRAGMA synchronous=FULL", null);
        else db.execSQL("PRAGMA synchronous=FULL");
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

    String summary() {
        refresh(0);
        return metrics + "\n" + status + syncMessage + drive.status() + warning + lost;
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

    private void drain() {
        List<Reading> group = new ArrayList<>();
        synchronized (queue) {
            for (Reading frame : queue) {
                group.add(frame);
                if (group.size() >= 32) break;
            }
        }
        try {
            SQLiteDatabase db = getWritableDatabase();
            db.beginTransactionNonExclusive();
            try {
                long seq = scalar(db, "SELECT seq FROM state");
                Set<Long> dirty = new HashSet<>();
                for (Reading frame : group) {
                    if (frame.ms < cutoff) continue;
                    db.execSQL("INSERT INTO frames VALUES(?,?,?,?,?)", new Object[]{++seq,
                            frame.ms, frame.channel, frame.raw.length, PixelMetrics.pack(frame.raw)});
                    int rank = "hr".equals(frame.channel) ? 3 : 2;
                    merge(db, dirty, frame.ms, frame.pulse, frame.rr, rank, frame.battery, seq, 0);
                }
                rollup(db, dirty);
                db.execSQL("UPDATE state SET seq=?", new Object[]{seq});
                db.setTransactionSuccessful();
            } finally { db.endTransaction(); }
        } catch (RuntimeException failed) {
            warning = "\nWrite stalled · check free space";
            writer.schedule(this::drain, 3, TimeUnit.SECONDS);
            return;
        }
        warning = "";
        refresh(3000);
        synchronized (queue) {
            for (int i = 0; i < group.size(); i++) queue.removeFirst();
            draining = !queue.isEmpty();
            if (draining) writer.execute(this::drain);
        }
    }

    // One preferred pulse per second (standard, compact, then Mac). Keep both
    // source coordinates so a mixed observation survives until BOTH are safe.
    private static void merge(SQLiteDatabase db, Set<Long> dirty, long ms, Integer pulse,
                              byte[] rr, int rank, Number charge, long localId, long macId) {
        if (pulse == null || pulse < 30 || pulse > 240) {
            if (charge == null && rr == null) return;
            pulse = null;
            if (rr == null) rank = 0;
        }
        long sec = ms / 1000;
        db.execSQL("INSERT INTO samples VALUES(?,?,?,?,?,?,?) ON CONFLICT(sec) DO UPDATE SET " +
                "bpm=CASE WHEN excluded.rank>=rank THEN coalesce(excluded.bpm,bpm) ELSE bpm END," +
                "rr=CASE WHEN excluded.rank>=rank THEN excluded.rr ELSE rr END," +
                "rank=max(rank,excluded.rank),charge=coalesce(excluded.charge,charge)," +
                "localId=max(localId,excluded.localId),macId=max(macId,excluded.macId)",
                new Object[]{sec, pulse, rr, rank, charge, localId, macId});
        if (pulse != null || rr != null) dirty.add(sec / 300 * 300);
    }

    private static PixelMetrics window(SQLiteDatabase db, long start) {
        PixelMetrics result = new PixelMetrics();
        try (Cursor rows = db.rawQuery("SELECT sec,bpm,rr,rank FROM samples " +
                "WHERE sec>=? AND sec<? ORDER BY sec", args(start, start + 300))) {
            while (rows.moveToNext()) {
                result.add(rows.getLong(0), rows.getInt(1), rows.getBlob(2), rows.getInt(3));
            }
        }
        return result;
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

    private static long scalar(SQLiteDatabase db, String query, long... params) {
        try (Cursor row = db.rawQuery(query, args(params))) {
            if (!row.moveToFirst()) throw new IllegalStateException("Missing database state");
            return row.getLong(0);
        }
    }

    private static final class RestoreRequired extends IllegalStateException {
        private static final long serialVersionUID = 1L;
    }

    String source() {
        try (Cursor row = getReadableDatabase().rawQuery("SELECT source FROM state", null)) {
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

    private static ArrayList<PixelSync.Frame> frames(SQLiteDatabase db, long after, long highest,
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
    PixelSync.Request request(String mode) {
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
        for (int i = 0; i < frames.size(); ++i) {
            if (frames.get(i).seq != ack + i + 1) throw new RestoreRequired();
        }
        if (frames.isEmpty() && ack < highest) throw new RestoreRequired();
        return new PixelSync.Request(source, mode, ack, after, frames, DriveBackup.used(db));
    }

    PixelSync.Reply accept(PixelSync.Request request, String payload) throws JSONException {
        SQLiteDatabase db = getWritableDatabase();
        PixelSync.Reply reply = new PixelSync.Reply(request, payload, scalar(db,"SELECT seq FROM state"));
        long now = System.currentTimeMillis() / 1000;
        boolean prune = now >= nextPrune && (reply.verified > 0 || reply.macVerified > 0);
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
            Set<Long> dirty = new HashSet<>();
            for (PixelSync.Observation row : reply.rows) {
                if (row.time < Math.max(reply.since, cutoff)) continue;
                merge(db, dirty, row.time, row.bpm, PixelMetrics.encode(row.rr), 1,
                        row.battery, 0, row.id);
            }
            rollup(db, dirty);
            db.execSQL("UPDATE state SET ack=?,verified=?,remote=?,since=max(since,?)",
                    new Object[]{reply.ack, reply.verified, reply.after, reply.since});
            if (prune) prune(db, reply, now);
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
        cutoff = Math.max(cutoff, reply.since);
        if (prune) nextPrune = now + 60;
        syncMessage = "";
        drive.offer(reply.drive);
        refresh(500);
        return reply;
    }

    // Only the authenticated Mac can supply these two independent verified
    // prefixes. They mean a downloaded, restored Drive copy, never a local ACK.
    // Keep five-minute blocks indefinitely and reuse free pages in place.
    private static void prune(SQLiteDatabase db, PixelSync.Reply reply, long now) {
        long through = Math.min(reply.ack, reply.verified);
        if (through > 0) {
            db.execSQL("DELETE FROM frames WHERE seq IN (SELECT seq FROM frames " +
                    "WHERE seq<=? AND ms<? ORDER BY seq LIMIT 8192)",
                    new Object[]{through, (now - DAY) * 1000});
        }
        db.execSQL("DELETE FROM samples WHERE sec IN (SELECT sec FROM samples " +
                "WHERE sec<? AND localId<=? AND macId<=? ORDER BY sec LIMIT 4096)",
                new Object[]{(now - 30 * DAY) / 300 * 300, through, reply.macVerified});
    }

    private void refresh(long delay) {
        if (!refreshPending.compareAndSet(false, true)) return;
        writer.schedule(() -> {
            try {
                SQLiteDatabase db = getReadableDatabase();
                long pages = scalar(db, "PRAGMA page_count") - scalar(db, "PRAGMA freelist_count");
                long bytes = pages * scalar(db, "PRAGMA page_size");
                long free = database.getUsableSpace();
                pulseAllowed = free >= 512 * MIB;
                rawAllowed = bytes < 500 * MIB && free >= 2048 * MIB;
                long end = System.currentTimeMillis() / 1000 + 1;
                long midnight = LocalDate.now().atStartOfDay(ZoneId.systemDefault()).toEpochSecond();
                String rolling = window(db, end - 300).window(window(db, end - 600));
                try (Cursor row = db.rawQuery("SELECT sum(observed),sum(active),sum(weight) " +
                        "FROM blocks WHERE t>=? AND t<?", args(midnight, end))) {
                    row.moveToFirst();
                    metrics = rolling + "\n" + PixelMetrics.day(
                            row.getInt(0), row.getInt(1), row.getInt(2));
                }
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
