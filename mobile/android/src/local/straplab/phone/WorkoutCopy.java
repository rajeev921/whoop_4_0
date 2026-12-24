package local.straplab.phone;

import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** The paired Mac's second copy of the workout list. Triggers number every
 * change, so the phone sends only what the Mac does not hold. The Mac names
 * the last change it stored. A new installation asks once for the finished
 * workouts of earlier phones. None of this touches recordings or cursors. */
final class WorkoutCopy {
    static final int BUDGET = 96 * 1024, SUMMARY = 24 * 1024, DETAILS = 32 * 1024;
    static final long UNKNOWN = -1;

    static final String CREATE_CHANGES = "CREATE TABLE IF NOT EXISTS workout_changes(" +
            "id INTEGER PRIMARY KEY, rev INTEGER UNIQUE NOT NULL)";
    static final String CREATE_RESTORE = "CREATE TABLE IF NOT EXISTS workout_restore(next INTEGER NOT NULL)";
    // Next position in the Mac's list, or -1 when nothing is left to ask for.
    static final String BEGIN_RESTORE = "INSERT INTO workout_restore SELECT " +
            "CASE WHEN EXISTS(SELECT 1 FROM workouts) THEN -1 ELSE 0 END " +
            "WHERE NOT EXISTS(SELECT 1 FROM workout_restore)";
    static final String ADDED = "CREATE TRIGGER IF NOT EXISTS workout_added AFTER INSERT ON workouts " +
            "BEGIN INSERT OR REPLACE INTO workout_changes " +
            "SELECT NEW.id,coalesce(max(rev),0)+1 FROM workout_changes; END";
    static final String CHANGED = "CREATE TRIGGER IF NOT EXISTS workout_changed AFTER UPDATE ON workouts " +
            "WHEN OLD.type IS NOT NEW.type OR OLD.start IS NOT NEW.start OR OLD.end IS NOT NEW.end " +
            "OR OLD.state IS NOT NEW.state OR OLD.pauses IS NOT NEW.pauses OR OLD.sets IS NOT NEW.sets " +
            "OR OLD.summary IS NOT NEW.summary BEGIN INSERT OR REPLACE INTO workout_changes " +
            "SELECT NEW.id,coalesce(max(rev),0)+1 FROM workout_changes; END";
    static final String REMOVED = "CREATE TRIGGER IF NOT EXISTS workout_removed AFTER DELETE ON workouts " +
            "BEGIN INSERT OR REPLACE INTO workout_changes " +
            "SELECT OLD.id,coalesce(max(rev),0)+1 FROM workout_changes; END";
    // Workouts saved before the triggers existed.
    static final String EARLIER = "INSERT INTO workout_changes SELECT id," +
            "(SELECT coalesce(max(rev),0) FROM workout_changes)+id FROM workouts " +
            "WHERE id NOT IN (SELECT id FROM workout_changes)";
    static final String PENDING = "SELECT c.rev,c.id,w.type,w.start,w.end,w.state,w.pauses,w.sets,w.summary " +
            "FROM workout_changes c LEFT JOIN workouts w ON w.id=c.id WHERE c.rev>? ORDER BY c.rev LIMIT 64";
    static final String WANTED = "SELECT coalesce(max(next),-1) FROM workout_restore";
    static final String ADVANCE = "UPDATE workout_restore SET next=?";
    // A saved workout wins over a restored one, which wins over a suggestion.
    static final String TAKEN = "SELECT count(*) FROM workouts " +
            "WHERE start<? AND (end IS NULL OR end>?) AND state NOT IN ('suggested','mark')";
    static final String YIELD = "DELETE FROM workouts WHERE state='suggested' AND start<? AND end>?";

    private WorkoutCopy() { }

    static void install(SQLiteDatabase db) {
        db.beginTransactionNonExclusive();
        try {
            for (String sql : new String[]{CREATE_CHANGES, CREATE_RESTORE, BEGIN_RESTORE,
                    ADDED, CHANGED, REMOVED, EARLIER}) db.execSQL(sql);
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
    }

    /** Changes after the given one, or null when there is nothing to say. */
    static JSONObject part(SQLiteDatabase db, long held) throws JSONException {
        JSONArray rows = new JSONArray();
        int size = 0;
        try (Cursor c = db.rawQuery(PENDING, new String[]{Long.toString(held)})) {
            while (c.moveToNext()) {
                JSONArray row = c.isNull(2) ? removed(c.getLong(0), c.getLong(1))
                        : row(c.getLong(0), c.getLong(1), c.getString(2), c.getLong(3),
                        c.isNull(4) ? null : c.getLong(4), c.getString(5), c.getString(6),
                        c.getString(7), c.getString(8));
                size += row.toString().length();
                if (rows.length() > 0 && size > BUDGET) break;
                rows.put(row);
            }
        }
        long next;
        try (Cursor c = db.rawQuery(WANTED, null)) {
            next = c.moveToFirst() ? c.getLong(0) : -1;
        }
        return part(rows, next);
    }

    static JSONObject part(JSONArray rows, long next) throws JSONException {
        if (rows.length() == 0 && next < 0) return null;
        JSONObject result = new JSONObject();
        if (rows.length() > 0) result.put("rows", rows);
        return next < 0 ? result : result.put("want", next);
    }

    static JSONArray removed(long rev, long id) { return new JSONArray().put(rev).put(id); }

    static JSONArray row(long rev, long id, String type, long start, Long end, String state,
                         String pauses, String sets, String summary) {
        try {
            if (pauses.length() + sets.length() > DETAILS) throw new JSONException("Too large");
            // The figures can be computed again. The workout itself cannot.
            boolean kept = summary != null && summary.length() <= SUMMARY;
            return removed(rev, id).put(type).put(start).put(Workouts.json(end)).put(state)
                    .put(new JSONArray(pauses)).put(new JSONArray(sets))
                    .put(kept ? new JSONObject(summary) : JSONObject.NULL);
        } catch (JSONException | RuntimeException unreadable) {
            // Three fields: the Mac moves on and keeps the copy it has.
            return removed(rev, id).put(JSONObject.NULL);
        }
    }

    /** The last change held by the Mac after a reply. UNKNOWN stops copying
     * on this connection, so that a refused part is not sent every time. */
    static long held(long before, JSONObject sent, JSONObject reply) throws JSONException {
        if (reply == null) return sent == null ? before : UNKNOWN;
        Object value = reply.get("rev");
        if (!(value instanceof Integer || value instanceof Long)) throw new JSONException("Bad workout copy");
        long rev = ((Number)value).longValue();
        JSONArray rows = sent == null ? null : sent.optJSONArray("rows");
        long through = rows == null ? 0 : rows.getJSONArray(rows.length() - 1).getLong(0);
        return rev < through ? UNKNOWN : rev;
    }

    /** A finished workout of an earlier phone, or null for one not to keep. */
    static Workouts.Session restored(JSONArray row, long since, long now) throws JSONException {
        if (row.length() != 7) throw new JSONException("Bad workout copy");
        String type = row.getString(0), state = row.getString(3);
        if (row.isNull(2)) return null;
        long start = row.getLong(1), end = row.getLong(2);
        if (Workouts.MARK.equals(state)) {
            return (Workouts.ASLEEP.equals(type) || Workouts.AWAKE.equals(type)) && start >= since && end > start
                    && end <= now + 300 ? new Workouts.Session(0, type, start, end, state,
                    new java.util.ArrayList<>(), new java.util.ArrayList<>()) : null;
        }
        boolean closed = Workouts.DONE.equals(state) || Workouts.SUGGESTED.equals(state)
                || Workouts.DISMISSED.equals(state);
        if (!closed || !Workouts.TYPES.contains(type) || start < since || end < start || end > now + 300) {
            return null;
        }
        return Workouts.Session.read(0, type, start, end, state, row.getJSONArray(4).toString(),
                row.getJSONArray(5).toString());
    }
}
