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
    static JSONObject snapshot(SQLiteDatabase db, long now, DriveBackup drive) throws JSONException {
        JSONObject data = new JSONObject();
        data.put("retryAt", drive.retryAt());
        try (Cursor row = db.rawQuery("SELECT seq-prior-removed,checked,removed,uploaded," +
                "(SELECT min(ms) FROM frames)," +
                "(SELECT count(*) FROM frames WHERE ms<? AND seq>min(ack,verified)), uploadedAt" +
                " FROM retention_state,state,drive_progress", new String[]{Long.toString((now - DAY) * 1000)})) {
            if (row.moveToFirst()) {
                data.put("rawFrames", row.getLong(0));
                data.put("checked", row.getLong(1) > 0 ? row.getLong(1) : JSONObject.NULL);
                data.put("removed", row.getLong(2));
                data.put("uploaded", row.getLong(3));
                data.put("oldest", row.getLong(4) > 0 ? row.getLong(4) / 1000 : JSONObject.NULL);
                data.put("waiting", row.getLong(5));
                data.put("uploadedAt", row.getLong(6) > 0 ? row.getLong(6) : JSONObject.NULL);
            }
        }
        return data;
    }

    // Only the authenticated Mac can supply these two independent verified
    // prefixes. They mean a downloaded, restored Drive copy, never a local ACK.
    // Keep five-minute blocks indefinitely and reuse free pages in place.
    static boolean prune(SQLiteDatabase db, PixelSync.Reply reply, long now) {
        if (!db.inTransaction()) throw new IllegalStateException("Retention needs a verified sync");
        long through = Math.min(reply.ack, reply.verified);
        boolean more = false;
        if (through > 0) {
            int removed = trim(db, FRAMES_SQL, through, (now - DAY) * 1000, FRAME_LIMIT);
            more = removed == FRAME_LIMIT;
            db.execSQL("UPDATE retention_state SET checked=?,removed=removed+?",
                    new Object[]{now, removed});
        }
        int samples = trim(db, SAMPLES_SQL, (now - 30 * DAY) / 300 * 300,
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
