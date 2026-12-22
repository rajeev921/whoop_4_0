package local.straplab.phone;

import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteStatement;
import org.json.JSONException;
import org.json.JSONObject;

/** Restrict write-lock time without ever scheduling deletion from a stale grant.
 * A full slice only asks the next authenticated sync to recheck eligibility. */
final class PixelRetention {
    private static final long DAY = 86400;
    private static final int FRAME_LIMIT = 512, SAMPLE_LIMIT = 256;
    private static final String FRAMES_SQL = "DELETE FROM frames WHERE seq IN (SELECT seq FROM frames " +
            "WHERE seq<=? AND ms<? ORDER BY ms,seq LIMIT ?)";
    private static final String SAMPLES_SQL = "DELETE FROM samples WHERE sec IN (SELECT sec FROM samples " +
            "WHERE sec<? AND localId<=? AND macId<=? ORDER BY sec LIMIT ?)";

    // A Drive PUT alone is never permission to delete. Count actual rows, even
    // when verified, late history makes holes in the retained sequence range.
    private static final String WAITING_SQL = "SELECT count(*) FROM frames INDEXED BY frames_by_ms " +
            "WHERE ms<? AND seq>(SELECT min(ack,verified) FROM state)";
    // Display only. The reader runs on LOCAL_IO. Never reuse this estimate
    // in the writer, receipt protocol or cleanup decision.
    private long countedAt, waiting;

    JSONObject snapshot(SQLiteDatabase db, long now, DriveBackup drive) throws JSONException {
        JSONObject data = new JSONObject();
        PhoneArchive.snapshot(db,data);
        data.put("ownDrive",drive.active());
        data.put("automate",drive.automate());
        data.put("helperVerified",drive.independent());
        data.put("taskerNext",drive.nextHour());
        data.put("retryAt", drive.retryAt());
        // Never send keys, slot IDs or URLs to the UI. A nominally valid
        // slot can expire server-side, so display a count, not a promise.
        try (Cursor row = db.rawQuery("SELECT count(*) FROM drive_slots WHERE " +
                "url IS NOT NULL AND secret IS NOT NULL AND expires>?",
                new String[]{Long.toString(now + 60)})) {
            if (row.moveToFirst()) data.put("uploadSlots", row.getLong(0));
        }
        if (countedAt == 0 || now < countedAt || now-countedAt >= 60) {
            try (Cursor count = db.rawQuery(WAITING_SQL, new String[]{Long.toString((now - DAY)*1000)})) {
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

    // Only the authenticated Mac can supply these two independent verified
    // prefixes. They mean a downloaded, restored Drive copy, never a local ACK.
    // Keep five-minute blocks indefinitely and reuse free pages in place.
    static boolean prune(SQLiteDatabase db, PixelSync.Reply reply, long now, long pending) {
        if (!db.inTransaction()) throw new IllegalStateException("Retention needs a verified sync");
        long through = Math.min(reply.ack, reply.verified);
        boolean more = false;
        if (through > 0) {
            int removed = trim(db, FRAMES_SQL, through, (now - DAY) * 1000, FRAME_LIMIT);
            more = removed == FRAME_LIMIT;
            db.execSQL("UPDATE retention_state SET checked=?,removed=removed+?",
                    new Object[]{now, removed});
        }
        long cutoff = (now - 30 * DAY) / 300 * 300;
        int samples = trim(db, SAMPLES_SQL, pending < 0 ? cutoff : Math.min(cutoff, pending),
                through, reply.macVerified, SAMPLE_LIMIT);
        return more || samples == SAMPLE_LIMIT;
    }

    private static int trim(SQLiteDatabase db, String sql, long... values) {
        try (SQLiteStatement stmt = db.compileStatement(sql)) {
            for (int i = 0; i < values.length; i++) stmt.bindLong(i+1, values[i]);
            return stmt.executeUpdateDelete();
        }
    }
}
