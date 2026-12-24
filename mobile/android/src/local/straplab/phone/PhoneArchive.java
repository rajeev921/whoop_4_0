package local.straplab.phone;

import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import java.util.Arrays;
import org.json.JSONException;

/** Drive enrollment and verified boundaries, stored beside the recording. */
final class PhoneArchive {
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

    static long through(SQLiteDatabase db) {
        return PixelStore.scalar(db,"SELECT through FROM phone_drive WHERE slot=1 " +
                "AND source=(SELECT source FROM state)");
    }
}
