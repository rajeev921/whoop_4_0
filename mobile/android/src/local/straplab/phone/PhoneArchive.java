package local.straplab.phone;

import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import org.json.JSONException;

/**
 * Drive enrollment and verified boundaries, stored beside the recording.
 * `through` is the only permission to remove frames here. It covers frames whose
 * Drive copy was read back, by the paired Mac or by the owner's script, without a gap.
 */
final class PhoneArchive {
    static final String RECEIPT = "CREATE TABLE IF NOT EXISTS phone_files(" +
            "file TEXT PRIMARY KEY,first INTEGER NOT NULL,last INTEGER NOT NULL," +
            "hash TEXT NOT NULL,due INTEGER NOT NULL, UNIQUE(first))";
    // An upload waits here until its Drive copy was read back. That happens at
    // `due`, shortly before its frames may go. Zero means it was.
    static final String UPLOADED = "INSERT OR REPLACE INTO phone_files VALUES(?,?,?,?,?)";
    static final String DUE = "SELECT file,first,last,hash FROM phone_files " +
            "WHERE due<>0 AND (due<=? OR due>?) ORDER BY first LIMIT ?";
    static final String PROVEN = "UPDATE phone_files SET due=0 WHERE file=? AND hash=?";
    // rawQuery binds text. Only a plain column turns it into a number, `first-1<=?`
    // would always be true. Both take the first missing frame, then the last held one.
    static final String NEXT = "SELECT coalesce(max(last),0) FROM phone_files " +
            "WHERE due=0 AND first<=? AND last>?";
    static final String COVERED = "DELETE FROM phone_files WHERE last<=?";
    // A copy that is gone or differs. Everything from there on is sent again.
    static final String REWIND = "UPDATE drive_progress SET uploaded=min(uploaded,?-1)";
    static final String FORGET = "DELETE FROM phone_files WHERE first>=?";
    // Uploaded, but nobody here can prove it: it went through a link from the Mac,
    // or before the script was asked. Only the Mac or another upload closes it.
    static final String GAP = "SELECT count(*) FROM frames,drive_progress WHERE seq=? AND seq<=uploaded " +
            "AND NOT EXISTS(SELECT 1 FROM phone_files WHERE first<=? AND last>?)";
    static final String STATE = "CREATE TABLE IF NOT EXISTS phone_drive(" +
            "slot INTEGER PRIMARY KEY,source TEXT NOT NULL,owner TEXT,secret BLOB," +
            "folder TEXT NOT NULL DEFAULT '',through INTEGER NOT NULL DEFAULT 0," +
            "macBase INTEGER NOT NULL DEFAULT 0,pending TEXT,lo INTEGER,hi INTEGER," +
            "restored INTEGER NOT NULL DEFAULT 0)";
    static final String MAC_BASE = "UPDATE phone_drive SET macBase=max(macBase,?) " +
            "WHERE slot=1 AND source=(SELECT source FROM state) AND macBase<?";

    static void install(SQLiteDatabase db) {
        db.execSQL(STATE);
        db.execSQL(RECEIPT);
        db.execSQL(DriveAccess.TABLE);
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

    /** Seals files under this source. Null until the Mac has enrolled the phone. */
    static byte[] secret(SQLiteDatabase db) {
        try (Cursor c=db.rawQuery("SELECT secret FROM phone_drive WHERE slot=1 AND source=" +
                "(SELECT source FROM state)",null)) {
            return c.moveToFirst() && !c.isNull(0) ? c.getBlob(0) : null;
        }
    }

    static final class Upload {
        final String file, hash;
        final long first, last;
        Upload(String file, long first, long last, String hash) {
            this.file=file;
            this.first=first;
            this.last=last;
            this.hash=hash;
        }
    }

    /** Uploads to read back now. A clock that moved backwards must not postpone them. */
    static List<Upload> due(SQLiteDatabase db, long now, int limit) {
        List<Upload> result=new ArrayList<>();
        try (Cursor c=db.rawQuery(DUE,new String[]{Long.toString(now),
                Long.toString(now+PixelRetention.KEEP),Integer.toString(limit)})) {
            while (c.moveToNext()) result.add(new Upload(c.getString(0),c.getLong(1),c.getLong(2),c.getString(3)));
        }
        return result;
    }

    /** What the script read back from Drive, in the same order. True if every copy is right. */
    static boolean checked(SQLiteDatabase db, List<Upload> uploads, List<String> found) {
        db.beginTransactionNonExclusive();
        try {
            boolean right=true;
            for (int i=0; right && i<uploads.size(); i++) {
                Upload one=uploads.get(i);
                right=one.hash.equals(found.get(i));
                if (right) db.execSQL(PROVEN,new Object[]{one.file,one.hash});
                else again(db,one.first);
            }
            advance(db);
            db.setTransactionSuccessful();
            return right;
        } finally { db.endTransaction(); }
    }

    static void again(SQLiteDatabase db, long first) {
        db.execSQL(REWIND,new Object[]{first});
        db.execSQL(FORGET,new Object[]{first});
    }

    /** True if the boundary cannot move on without the Mac. */
    static boolean gap(SQLiteDatabase db, long end) {
        return PixelStore.scalar(db,GAP,end+1,end+1,end)>0;
    }

    /** Moves the boundary over everything proven, whoever proved it. Never across a gap. */
    static void advance(SQLiteDatabase db) {
        long held=through(db);
        long end=Math.max(held,PixelStore.scalar(db,"SELECT macBase FROM phone_drive WHERE slot=1 " +
                "AND source=(SELECT source FROM state)"));
        for (long next; (next=PixelStore.scalar(db,NEXT,end+1,end))>end; ) end=next;
        if (end>held) db.execSQL("UPDATE phone_drive SET through=? WHERE slot=1",new Object[]{end});
        db.execSQL(COVERED,new Object[]{end});
    }

    static long through(SQLiteDatabase db) {
        return PixelStore.scalar(db,"SELECT through FROM phone_drive WHERE slot=1 " +
                "AND source=(SELECT source FROM state)");
    }
}
