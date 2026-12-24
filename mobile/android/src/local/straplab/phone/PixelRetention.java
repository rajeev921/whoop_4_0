package local.straplab.phone;

import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteStatement;
import org.json.JSONException;
import org.json.JSONObject;

/** Removes frames in small slices, so the recorder never waits long for the database.
 * Only a Drive copy that was read back, by the Mac or by the owner's script, permits it. */
final class PixelRetention {
    private static final long DAY = 86400;
    /** Raw frames stay this long even when they are proven to be in Drive. */
    static final long KEEP = 6 * 3600;
    private static final int FRAME_LIMIT = 512, SAMPLE_LIMIT = 256;
    private static final String FRAMES_SQL = "DELETE FROM frames WHERE seq IN (SELECT seq FROM frames " +
            "WHERE seq<=? AND ms<? ORDER BY ms,seq LIMIT ?)";
    private static final String SAMPLES_SQL = "DELETE FROM samples WHERE sec IN (SELECT sec FROM samples " +
            "WHERE sec<? AND localId<=? AND macId<=? ORDER BY sec LIMIT ?)";

    // A Drive PUT alone is never permission to delete. Count actual rows, even
    // when verified, late history makes holes in the retained sequence range.
    private static final String WAITING_SQL = "SELECT count(*) FROM frames INDEXED BY frames_by_ms " +
            "WHERE ms<? AND seq>(SELECT max(min(ack,verified),coalesce((SELECT through FROM phone_drive " +
            "WHERE slot=1 AND source=state.source),0)) FROM state)";
    // Display only. The reader runs on LOCAL_IO. Never reuse this estimate
    // in the writer, receipt protocol or cleanup decision.
    private long countedAt, waiting;

    JSONObject snapshot(SQLiteDatabase db, long now, DriveBackup drive) throws JSONException {
        JSONObject data = new JSONObject();
        data.put("retryAt", drive.retryAt());
        data.put("ownLinks", drive.independent(db));
        // Never send keys, slot IDs or URLs to the UI. A nominally valid
        // slot can expire server-side, so display a count, not a promise.
        try (Cursor row = db.rawQuery("SELECT count(*) FROM drive_slots WHERE " +
                "url IS NOT NULL AND secret IS NOT NULL AND expires>?",
                new String[]{Long.toString(now + 60)})) {
            if (row.moveToFirst()) data.put("uploadSlots", row.getLong(0));
        }
        if (countedAt == 0 || now < countedAt || now-countedAt >= 60) {
            try (Cursor count = db.rawQuery(WAITING_SQL, new String[]{Long.toString((now - KEEP)*1000)})) {
                if (count.moveToFirst()) {
                    waiting = count.getLong(0);
                    countedAt = now;
                }
            }
        }
        try (Cursor row = db.rawQuery("SELECT seq-prior-removed,checked,removed,uploaded," +
                "(SELECT min(ms) FROM frames),uploadedAt FROM retention_state,state,drive_progress", null)) {
            if (row.moveToFirst()) {
                data.put("rawFrames", row.getLong(0));
                data.put("checked", row.getLong(1) > 0 ? row.getLong(1) : JSONObject.NULL);
                data.put("removed", row.getLong(2));
                data.put("uploaded", row.getLong(3));
                data.put("oldest", row.getLong(4) > 0 ? row.getLong(4) / 1000 : JSONObject.NULL);
                data.put("waiting", waiting);
                data.put("countedAt", countedAt);
                data.put("uploadedAt", row.getLong(5) > 0 ? row.getLong(5) : JSONObject.NULL);
            }
        }
        return data;
    }

    // Both prefixes mean a Drive copy that was read back and compared, never an
    // upload receipt or a local ACK. Only the authenticated Mac supplies the second.
    // Keep five-minute blocks indefinitely and reuse free pages in place.
    static boolean prune(SQLiteDatabase db, long through, long macVerified, long now, long pending) {
        if (!db.inTransaction()) throw new IllegalStateException("Retention needs a transaction");
        boolean more = false;
        if (through > 0) {
            int removed = trim(db, FRAMES_SQL, through, (now - KEEP) * 1000, FRAME_LIMIT);
            more = removed == FRAME_LIMIT;
            db.execSQL("UPDATE retention_state SET checked=?,removed=removed+?",
                    new Object[]{now, removed});
        }
        long cutoff = (now - 30 * DAY) / 300 * 300;
        int samples = trim(db, SAMPLES_SQL, pending < 0 ? cutoff : Math.min(cutoff, pending),
                through, macVerified, SAMPLE_LIMIT);
        return more || samples == SAMPLE_LIMIT;
    }

    private static int trim(SQLiteDatabase db, String sql, long... values) {
        try (SQLiteStatement stmt = db.compileStatement(sql)) {
            for (int i = 0; i < values.length; i++) stmt.bindLong(i+1, values[i]);
            return stmt.executeUpdateDelete();
        }
    }
}
