package local.straplab.phone;

import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteStatement;
import java.io.IOException;
import java.security.GeneralSecurityException;
import java.util.List;
import java.util.Arrays;
import org.json.JSONException;
import org.json.JSONObject;
import static local.straplab.phone.PhoneProof.require;

/** All network work stays on DriveBackup's single worker. Never hold a
 * recorder transaction across HTTPS, decryption or full-chunk verification. */
final class PhoneArchive {
    private static final long DAY = 86_400_000L;
    static final String TRIM = "DELETE FROM frames WHERE seq>=? AND seq<=? AND ms<?";
    static final String RECEIPT = "CREATE TABLE IF NOT EXISTS phone_files(" +
            "file TEXT PRIMARY KEY,first INTEGER NOT NULL,last INTEGER NOT NULL," +
            "hash TEXT NOT NULL,due INTEGER NOT NULL, UNIQUE(first))";
    static final String STATE = "CREATE TABLE IF NOT EXISTS phone_drive(" +
            "slot INTEGER PRIMARY KEY,source TEXT NOT NULL,owner TEXT,secret BLOB," +
            "folder TEXT NOT NULL DEFAULT '',through INTEGER NOT NULL DEFAULT 0," +
            "macBase INTEGER NOT NULL DEFAULT 0,pending TEXT,lo INTEGER,hi INTEGER," +
            "restored INTEGER NOT NULL DEFAULT 0)";
    static final String MAC_BASE = "UPDATE phone_drive SET macBase=max(macBase,?) " +
            "WHERE slot=1 AND source=(SELECT source FROM state) AND macBase<?";
    // Include retained frames even if the Mac already backed them up. Otherwise
    // these rows can never be rechecked or reclaimed during a long absence.
    // Only a prefix actually removed under a past Mac receipt may be skipped.
    static final String BASE = "SELECT max(through,min(macBase,coalesce(" +
            "(SELECT min(seq)-1 FROM frames WHERE seq>phone_drive.through),macBase))) " +
            "FROM phone_drive WHERE slot=1";
    // On first upgrade the last Mac verification can temporarily be zero.
    // Older rows can already have been retired. Reconcile only the *read*
    // boundary with the saved row ledger and the paired sequence. Never
    // publish a receipt for the missing prefix or change the Mac cursors.
    static final String RETIRED = "SELECT EXISTS(SELECT 1 FROM retention_state r " +
            "JOIN state s JOIN phone_drive d ON d.source=s.source " +
            "WHERE r.slot=1 AND d.slot=1 AND s.since=? AND s.ack>=? AND s.ack<=s.seq " +
            "AND r.prior>=0 AND r.checked>0 AND r.removed>0 " +
            "AND s.seq-r.prior-r.removed=(SELECT count(*) FROM frames) " +
            "AND (SELECT min(seq) FROM frames WHERE seq>?)=CAST(? AS INTEGER))";
    private final SQLiteDatabase db;
    private final String source, owner;
    private final byte[] key;
    private final long since;
    private String folder;
    // Fixed labels only. The worker may show the failed step, never a
    // provider exception, file identifier, account or local frame data.
    private String step="Backup enrollment";
    String step() { return step; }

    static void install(SQLiteDatabase db) {
        db.execSQL(STATE);
        db.execSQL(RECEIPT);
        db.execSQL("INSERT OR IGNORE INTO phone_drive(slot,source,macBase) " +
                "SELECT 1,source,min(ack,verified) FROM state");
    }

    static void enrollment(SQLiteDatabase db, String stamp, byte[] key) throws JSONException {
        if (!stamp.matches("[0-9a-f]{64}") || key.length!=32) throw new JSONException("Drive enrollment");
        try (Cursor c=db.rawQuery("SELECT owner,secret FROM phone_drive WHERE slot=1 AND source=" +
                "(SELECT source FROM state)",null)) {
            if (!c.moveToFirst()) throw new JSONException("Unknown source");
            if (!c.isNull(0)) {
                if (!stamp.equals(c.getString(0)) || !Arrays.equals(key,c.getBlob(1)))
                    throw new JSONException("Drive enrollment changed");
                return;
            }
        }
        // Same private per-source key as the paired single-use grants. No
        // vault master key, Google token or client secret goes into this DB.
        db.execSQL("UPDATE phone_drive SET owner=?,secret=? WHERE slot=1 AND owner IS NULL",
                new Object[]{stamp,key});
    }

    PhoneArchive(SQLiteDatabase db) throws IOException {
        this.db=db;
        try (Cursor c=db.rawQuery("SELECT d.source,owner,secret,folder,since FROM phone_drive d " +
                "JOIN state s ON s.source=d.source WHERE slot=1",null)) {
            require(c.moveToFirst() && !c.isNull(1) && !c.isNull(2));
            source=c.getString(0); owner=c.getString(1); key=c.getBlob(2); folder=c.getString(3);
            since=c.getLong(4);
            require(since>0 && key.length==32 && owner.matches("[a-f0-9]{64}"));
        }
    }

    void bind(ArchiveTransport drive) throws IOException {
        drive.bind(owner,folder);
        if (folder.isEmpty()) {
            db.execSQL("UPDATE phone_drive SET folder=? WHERE slot=1 AND folder='' AND source=?",
                    new Object[]{TaskerDrive.FOLDER,source});
            folder=TaskerDrive.FOLDER;
        }
    }

    static long through(SQLiteDatabase db) {
        return PixelStore.scalar(db,"SELECT through FROM phone_drive WHERE slot=1 " +
                "AND source=(SELECT source FROM state)");
    }

    static void snapshot(SQLiteDatabase db, JSONObject out) throws JSONException {
        try (Cursor c=db.rawQuery("SELECT owner IS NOT NULL,through,restored FROM phone_drive WHERE slot=1",null)) {
            if (c.moveToFirst()) {
                out.put("enrolled",c.getInt(0)!=0).put("cloudThrough",c.getLong(1))
                        .put("restoredAt",c.getLong(2));
            }
        }
    }

    static final class MissingPrefix extends IOException { }

    private long base() throws IOException {
        long after=PixelStore.scalar(db,BASE);
        long first=PixelStore.scalar(db,"SELECT coalesce(min(seq),0) FROM frames WHERE seq>?",after);
        if (first==0 || first==after+1) return after;
        if (PixelStore.scalar(db,RETIRED,since,first-1,after,first)!=1)
            throw new MissingPrefix();
        return first-1;
    }

    // Reserve the range before sending. Tasker assigns the actual Drive ID
    // on upload. Persist it before readback so a lost download can resume.
    long send(ArchiveTransport drive, long now, long target) throws IOException, GeneralSecurityException, JSONException {
        step="Local frame selection";
        require(!folder.isEmpty());
        String file;
        long lo,hi;
        try (Cursor c=db.rawQuery("SELECT pending,lo,hi FROM phone_drive WHERE slot=1",null)) {
            require(c.moveToFirst());
            file=c.getString(0); lo=c.getLong(1); hi=c.getLong(2);
        }
        long after=base();
        if (file!=null) {
            require(lo>0 && hi>=lo && hi-lo<8192 && hi<=target);
            // The previous attempt can span rows retired while waiting for
            // its retry. Late history is trimmed in time order, even inside
            // an otherwise intact pending range. Reseal retained runs only.
            if (after>=lo || (PixelStore.scalar(db,"SELECT macBase FROM phone_drive WHERE slot=1")>=hi &&
                    PixelStore.scalar(db,"SELECT count(*) FROM frames WHERE seq BETWEEN ? AND ?",lo,hi)!=hi-lo+1)) {
                db.execSQL("UPDATE phone_drive SET pending=NULL,lo=NULL,hi=NULL WHERE slot=1");
                file=null;
            } else require(lo==after+1);
        }
        if (file==null && after>=target) return 0;
        byte[] body;
        if (file!=null && !TaskerDrive.placeholder(file)) {
            step="Pending Drive download";
            body=drive.download(file,null);
        } else {
            step="Local archive preparation";
            long end=file==null?target:hi;
            DriveBackup.Chunk part=DriveBackup.seal(source,key,after,
                    (limit,skip)->PixelStore.frames(db,skip,end,limit));
            if (part.count==0 && file==null) return 0;
            require(part.count>0 && part.through==after+part.count);
            // Unknown outcome after a lost upload callback. Use a fresh
            // object name. The importer deduplicates by source + sequence.
            if (file!=null) require(hi==part.through);
            file=drive.allocate(); lo=after+1; hi=part.through;
            db.execSQL("UPDATE phone_drive SET pending=?,lo=?,hi=? WHERE slot=1",
                    new Object[]{file,lo,hi});
            step="Drive upload";
            String actual=drive.upload(file,part.body);
            step="Saving the upload ID";
            db.execSQL("UPDATE phone_drive SET pending=? WHERE slot=1 AND pending=?",
                    new Object[]{actual,file});
            file=actual;
            step="Drive download and checksum";
            body=drive.download(file,DriveBackup.hash(part.body));
        }
        step="Archive authentication";
        PhoneProof proof=new PhoneProof(source,key,body,lo,hi,since);
        step="Comparing the download with local frames";
        for (long start=lo; start<=hi; start+=128) {
            long stop=Math.min(start+127,hi);
            proof.compare(PixelStore.frames(db,start-1,stop,128),start,stop,false);
        }
        String digest=DriveBackup.hash(body);
        step="Saving the verified receipt";
        db.beginTransactionNonExclusive();
        try {
            // The first comparison covered every row. Do not rescan the
            // retention ledger under the SQLite writer lock.
            require(through(db)<lo && since==PixelStore.scalar(db,"SELECT since FROM state")
                    && PixelStore.scalar(db,"SELECT min(seq) FROM frames WHERE seq>?",after)==lo
                    && PixelStore.scalar(db,"SELECT count(*) FROM frames WHERE seq BETWEEN ? AND ?",lo,hi)==hi-lo+1);
            db.execSQL("INSERT INTO phone_files VALUES(?,?,?,?,?)",
                    new Object[]{file,lo,hi,digest,Math.addExact(proof.newest,DAY)});
            db.execSQL("UPDATE phone_drive SET through=?,restored=?,pending=NULL,lo=NULL,hi=NULL WHERE slot=1",
                    new Object[]{hi,now});
            db.execSQL("UPDATE drive_progress SET uploaded=max(uploaded,?)",new Object[]{hi});
            db.execSQL("UPDATE retention_state SET uploadedAt=?",new Object[]{now});
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
        return hi;
    }

    // Re-download after aging, before discarding even one row. Missing or
    // altered files, an incomplete first read or a failed local comparison
    // all leave the remaining original bytes in place.
    boolean reclaim(ArchiveTransport drive,long now) throws IOException, GeneralSecurityException, JSONException {
        step="24h backup lookup";
        String file,hash;
        long lo,hi;
        try (Cursor c=db.rawQuery("SELECT file,first,last,hash FROM phone_files WHERE due<? " +
                "ORDER BY due LIMIT 1", new String[]{Long.toString(now*1000)})) {
            if (!c.moveToFirst()) return false;
            file=c.getString(0); lo=c.getLong(1); hi=c.getLong(2); hash=c.getString(3);
        }
        step="24h Drive download and checksum";
        byte[] body=drive.download(file,hash);
        step="24h archive authentication";
        PhoneProof proof=new PhoneProof(source,key,body,lo,hi,since);
        long cutoff=now*1000-DAY;
        require(proof.newest<cutoff && hi<=through(db));
        step="24h frame comparison and cleanup";
        for (long start=lo; start<=hi; start+=128) {
            long stop=Math.min(hi,start+127);
            db.beginTransactionNonExclusive();
            try {
                require(hi<=through(db) && since==PixelStore.scalar(db,"SELECT since FROM state"));
                List<PixelSync.Frame> rows=PixelStore.frames(db,start-1,stop,128);
                proof.compare(rows,start,stop,true);
                try (SQLiteStatement stmt=db.compileStatement(TRIM)) {
                    stmt.bindLong(1,start); stmt.bindLong(2,stop); stmt.bindLong(3,cutoff);
                    require(stmt.executeUpdateDelete()==rows.size());
                }
                db.execSQL("UPDATE retention_state SET checked=?,removed=removed+?",
                        new Object[]{now,rows.size()});
                if (stop==hi) db.execSQL("DELETE FROM phone_files WHERE file=? AND hash=?",
                        new Object[]{file,hash});
                db.setTransactionSuccessful();
            } finally { db.endTransaction(); }
        }
        return true;
    }
}
