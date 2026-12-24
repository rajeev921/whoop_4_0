package local.straplab.phone;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.LongSupplier;

/** Workout state changes and figures over plain values. Times are epoch
 * seconds. Paused spans count for nothing. No storage or device access. */
final class Workouts {
    static final String LIVE = "live", PAUSED = "paused", DONE = "done";
    static final String SUGGESTED = "suggested", DISMISSED = "dismissed";
    // The owner's sleep corrections share the table, but are never workouts.
    static final String MARK = "mark", ASLEEP = "Asleep", AWAKE = "Awake";
    static final List<String> TYPES = Collections.unmodifiableList(
            Arrays.asList("Run", "Walk", "Ride", "Strength", "Other"));
    static final long STALE = 12 * 3600, MIN_ACTIVE = 60;
    static final int DROP_TAIL = 180, SERIES_STEPS = 240, TRACE_STEPS = 50;
    static final long SETTLE = 48 * 3600; // every ended workout is recomputed this long

    /** Today's cardio load. Null until a minute of pulse has been observed. */
    static Double load(int weight, int observed) {
        return observed < 60 ? null : score(weight);
    }

    static double score(int weight) {
        return Math.round(1000.0 * (1.0 - Math.exp(-weight / 7200.0))) / 10.0;
    }

    static Object json(Object value) { return value == null ? JSONObject.NULL : value; }

    /** Immutable. A change returns a new session, or null when not allowed.
     * A pause is {from, to}, with to=-1 while it runs. A set is {reps, at}. */
    static final class Session {
        final long id, start;
        final Long end;
        final String type, state;
        final List<long[]> pauses, sets;

        Session(long id, String type, long start, Long end, String state,
                List<long[]> pauses, List<long[]> sets) {
            this.id = id;
            this.type = type;
            this.start = start;
            this.end = end;
            this.state = state;
            this.pauses = pauses;
            this.sets = sets;
        }

        static Session begin(long id, String type, long now) {
            return new Session(id, type, now, null, LIVE, new ArrayList<>(), new ArrayList<>());
        }

        static Session read(long id, String type, long start, Long end, String state,
                            String pauses, String sets) throws JSONException {
            List<long[]> spans = new ArrayList<>(), done = new ArrayList<>();
            JSONArray saved = new JSONArray(pauses);
            for (int i = 0; i < saved.length(); i++) {
                JSONArray span = saved.getJSONArray(i);
                spans.add(new long[]{span.getLong(0), span.isNull(1) ? -1 : span.getLong(1)});
            }
            saved = new JSONArray(sets);
            for (int i = 0; i < saved.length(); i++) {
                JSONObject set = saved.getJSONObject(i);
                done.add(new long[]{set.getLong("reps"), set.getLong("at")});
            }
            return new Session(id, type, start, end, state, spans, done);
        }

        JSONArray pausesJson() {
            JSONArray result = new JSONArray();
            for (long[] p : pauses) {
                result.put(new JSONArray().put(p[0]).put(p[1] < 0 ? JSONObject.NULL : (Object)p[1]));
            }
            return result;
        }

        JSONArray setsJson() throws JSONException {
            JSONArray result = new JSONArray();
            for (long[] s : sets) result.put(new JSONObject().put("reps", s[0]).put("at", s[1]));
            return result;
        }

        boolean open() { return LIVE.equals(state) || PAUSED.equals(state); }

        Session pause(long now) {
            if (!LIVE.equals(state)) return null;
            List<long[]> next = new ArrayList<>(pauses);
            next.add(new long[]{notBefore(now), -1});
            return new Session(id, type, start, end, PAUSED, next, sets);
        }

        Session resume(long now) {
            if (!PAUSED.equals(state)) return null;
            return new Session(id, type, start, end, LIVE, closed(notBefore(now)), sets);
        }

        Session addSet(int reps, long now) {
            if (!open() || reps < 0 || reps > 999) return null;
            List<long[]> next = new ArrayList<>(sets);
            next.add(new long[]{reps, notBefore(now)});
            return new Session(id, type, start, end, state, pauses, next);
        }

        Session retype(String other) {
            if (!TYPES.contains(other) || DISMISSED.equals(state)) return null;
            return new Session(id, other, start, end, state, pauses, sets);
        }

        Session finish(long at) {
            if (!open()) return null;
            long stop = notBefore(at);
            return new Session(id, type, start, stop, DONE, closed(stop), sets);
        }

        // The wall clock can step back. Nothing is stamped before the start
        // or anything already recorded.
        private long notBefore(long time) {
            long result = Math.max(start, time);
            for (long[] p : pauses) result = Math.max(result, Math.max(p[0], p[1]));
            for (long[] s : sets) result = Math.max(result, s[1]);
            return result;
        }

        // Close a running pause and drop whatever lies beyond the given time.
        private List<long[]> closed(long at) {
            List<long[]> next = new ArrayList<>();
            for (long[] p : pauses) {
                if (p[0] >= at) continue;
                next.add(new long[]{p[0], p[1] < 0 ? at : Math.min(p[1], at)});
            }
            return next;
        }

        boolean stale(long now) { return open() && now - start >= STALE; }

        long until(long now) { return end == null ? Math.max(start, now) : end; }

        Long pausedAt() {
            if (!PAUSED.equals(state) || pauses.isEmpty()) return null;
            return pauses.get(pauses.size() - 1)[0];
        }

        boolean paused(long t) {
            for (long[] p : pauses) {
                if (t >= p[0] && (p[1] < 0 || t < p[1])) return true;
            }
            return false;
        }

        // Paused seconds between the start and t.
        private long pausedBefore(long t) {
            long total = 0;
            for (long[] p : pauses) {
                long hi = p[1] < 0 ? t : Math.min(p[1], t);
                total += Math.max(0, hi - Math.max(p[0], start));
            }
            return total;
        }

        long pausedSec(long now) { return pausedBefore(until(now)); }

        long activeSec(long now) { return until(now) - start - pausedSec(now); }

        // Epoch second of the given offset into active time.
        private long wall(long offset) {
            long t = start + offset;
            for (long[] p : pauses) {
                if (p[1] >= 0 && p[0] <= t) t += p[1] - Math.max(p[0], start);
            }
            return t;
        }
    }

    /** Where to close a session left open for twelve hours. lastPulse is the
     * latest pulse within those hours, or negative when there is none. */
    static long closeAt(long start, long lastPulse) {
        return lastPulse < 0 ? start + STALE : Math.min(lastPulse, start + STALE);
    }

    /** A finished workout, read and shaped before it is committed. */
    static final class Close {
        private final Session open;
        final Session done;
        final String summary; // null when too short to keep

        Close(Session open, long at, int[] thresholds, Tail.Reader reader) throws JSONException {
            this.open = open;
            done = open.finish(at);
            if (done.activeSec(at) < MIN_ACTIVE) {
                summary = null;
                return;
            }
            Pulses pulses = new Pulses();
            reader.read(done.start, done.end, pulses);
            summary = detail(done, pulses, at, thresholds).toString();
        }

        // Every change of the open workout replaces its Session.
        boolean fits(Session current) { return current == open; }
    }

    /** One preferred pulse per second, in time order. */
    static final class Pulses {
        private long[] at = new long[256];
        private int[] bpm = new int[256];
        private int count;

        void add(long second, int pulse) {
            if (pulse < 30 || pulse > 240) return;
            if (count == at.length) {
                at = Arrays.copyOf(at, count * 2);
                bpm = Arrays.copyOf(bpm, count * 2);
            }
            at[count] = second;
            bpm[count++] = pulse;
        }

        private int first(long second) {
            int i = Arrays.binarySearch(at, 0, count, second);
            return i < 0 ? -i - 1 : i;
        }
    }

    /** The open workout's pulses kept between snapshots, so that a long one is
     * not read again every few seconds. The result equals a full read: the last
     * three minutes are read each time, older writes are reported to wrote(),
     * and everything is read again once a minute or after a change. */
    static final class Tail {
        static final long RECENT = 180, REBUILD = 60;

        interface Reader { void read(long from, long to, Pulses into); } // both ends inclusive

        private final AtomicReference<long[]> written = new AtomicReference<>();
        private Session session;
        private Pulses kept;
        private JSONObject sent;
        private long settled, built, floor;

        /** Call after committing pulses between first and last. */
        void wrote(long first, long last) { wrote(first, last, System.currentTimeMillis() / 1000); }

        /** now must not be earlier than the commit. Lock free. A write wholly
         * within the last three minutes is read anyway. */
        void wrote(long first, long last, long now) {
            if (first > last || first >= now - RECENT) return;
            written.accumulateAndGet(new long[]{first, last}, (a, b) -> a == null ? b
                    : new long[]{Math.min(a[0], b[0]), Math.max(a[1], b[1])});
        }

        synchronized JSONObject snapshot(Session s, long now, int[] thresholds, long from, Reader reader)
                throws JSONException {
            long[] span = written.getAndSet(null);
            // A change of state arrives as another Session object.
            if (kept == null || s != session || floor != from || now < built || now - built >= REBUILD
                    || span != null && span[1] >= s.start && span[0] < settled) {
                kept = new Pulses();
                session = s;
                floor = from;
                built = now;
                settled = s.start;
            }
            long edge = Math.max(s.start, now - RECENT);
            boolean complete = false;
            try {
                if (edge > settled) {
                    reader.read(settled, edge - 1, kept);
                    settled = edge;
                }
                int mark = kept.count;
                reader.read(settled, now, kept);
                JSONObject result = Workouts.snapshot(s, kept, now, thresholds);
                kept.count = mark;
                complete = true;
                return result;
            } finally {
                if (!complete) kept = null;
            }
        }

        /** The snapshot field. The page takes null to mean the workout ended, so
         * a failure sends this workout's last figures, or empty ones. */
        synchronized JSONObject field(Session s, long now, int[] thresholds, long from, Reader reader)
                throws JSONException {
            try {
                sent = snapshot(s, now, thresholds, from, reader);
                return sent;
            } catch (JSONException | RuntimeException failed) {
                if (sent == null || sent.getLong("id") != s.id || sent.getLong("start") != s.start) {
                    return bare(s, now);
                }
                return new JSONObject(sent.toString()).put("state", s.state).put("type", s.type)
                        .put("pausedAt", json(s.pausedAt()));
            }
        }

        synchronized void clear() {
            kept = null;
            session = null;
            sent = null;
        }
    }

    // Every active second has a pulse, and the whole drop tail is there.
    static boolean complete(JSONObject saved) throws JSONException {
        return saved.getInt("observedSec") >= saved.getInt("activeSec") && !saved.isNull("drop")
                && saved.getJSONObject("drop").getJSONArray("series").length() == DROP_TAIL + 1;
    }

    private static boolean under(JSONObject saved, String key, int[] thresholds) throws JSONException {
        JSONArray used = saved.optJSONArray(key);
        if (used == null || used.length() != thresholds.length) return false;
        for (int i = 0; i < thresholds.length; i++) {
            if (used.getInt(i) != thresholds[i]) return false;
        }
        return true;
    }

    /** Whether a saved summary can be shown without reading samples again. Its
     * zones must be for the active thresholds, unless a recomputation for them
     * already found the samples expired. held counts the pulse seconds now stored around the workout, and is only
     * asked for an old summary with gaps. */
    static boolean reuse(Session s, JSONObject saved, long now, int[] thresholds, LongSupplier held)
            throws JSONException {
        if (saved == null || s.open() || now - s.end < SETTLE) return false;
        if (!under(saved, "limits", thresholds) && !under(saved, "checked", thresholds)) return false;
        return complete(saved) || saved.optLong("held", -1) == held.getAsLong();
    }

    // Removes what is stored with a summary but never sent to the page.
    static JSONObject shown(JSONObject summary) {
        summary.remove("held");
        summary.remove("limits");
        summary.remove("checked");
        return summary;
    }

    /** A saved summary under the row's current fields. */
    static JSONObject current(JSONObject saved, Session s) throws JSONException {
        return shown(saved).put("id", s.id).put("type", s.type).put("start", s.start).put("end", json(s.end))
                .put("state", s.state).put("sets", s.setsJson());
    }

    static JSONObject item(Session s, Pulses pulses, long now, int[] thresholds) throws JSONException {
        long end = s.until(now), active = s.activeSec(now), sum = 0, maxAt = 0;
        int observed = 0, weight = 0, max = 0;
        int[] zones = new int[6];
        for (int i = pulses.first(s.start); i < pulses.count && pulses.at[i] < end; i++) {
            if (s.paused(pulses.at[i])) continue;
            int bpm = pulses.bpm[i], zone = PixelMetrics.zone(bpm, thresholds);
            observed++;
            sum += bpm;
            zones[zone]++;
            weight += PixelMetrics.WEIGHTS[zone];
            if (bpm > max) { max = bpm; maxAt = pulses.at[i]; }
        }
        JSONArray seconds = new JSONArray();
        for (int z : zones) seconds.put(z);
        JSONArray trace = new JSONArray();
        for (Object[] step : steps(s, pulses, now, TRACE_STEPS)) trace.put(step[1]);
        return new JSONObject().put("id", s.id).put("type", s.type).put("start", s.start)
                .put("end", json(s.end)).put("state", s.state).put("pausedSec", s.pausedSec(now))
                .put("activeSec", active).put("observedSec", observed)
                .put("avg", observed == 0 ? JSONObject.NULL : Math.round((double)sum / observed))
                .put("max", observed == 0 ? JSONObject.NULL : max)
                .put("maxAt", observed == 0 ? JSONObject.NULL : maxAt)
                .put("zones", seconds).put("load", json(load(weight, observed)))
                .put("trace", trace).put("sets", s.setsJson());
    }

    // Stands in when the figures cannot be computed.
    static JSONObject bare(Session s, long now) throws JSONException {
        JSONArray zones = new JSONArray();
        for (int i = 0; i < 6; i++) zones.put(0);
        return new JSONObject().put("id", s.id).put("type", s.type).put("start", s.start)
                .put("end", JSONObject.NULL).put("state", s.state).put("pausedSec", 0).put("activeSec", 0)
                .put("observedSec", 0).put("avg", JSONObject.NULL).put("max", JSONObject.NULL)
                .put("maxAt", JSONObject.NULL).put("zones", zones).put("load", JSONObject.NULL)
                .put("trace", new JSONArray()).put("sets", new JSONArray())
                .put("pausedAt", json(s.pausedAt())).put("now", now);
    }

    static JSONObject snapshot(Session s, Pulses pulses, long now, int[] thresholds)
            throws JSONException {
        return item(s, pulses, now, thresholds).put("pausedAt", json(s.pausedAt())).put("now", now);
    }

    static JSONObject detail(Session s, Pulses pulses, long now, int[] thresholds)
            throws JSONException {
        JSONArray series = new JSONArray();
        for (Object[] step : steps(s, pulses, now, SERIES_STEPS)) {
            series.put(new JSONArray().put(step[0]).put(step[1]));
        }
        return item(s, pulses, now, thresholds).put("series", series)
                .put("five", five(s, pulses, now)).put("drop", json(drop(s, pulses)))
                .put("limits", new JSONArray().put(thresholds[0]).put(thresholds[1]).put(thresholds[2])
                        .put(thresholds[3]).put(thresholds[4]));
    }

    // Equal steps of active time as {epoch second, mean bpm or JSON null}.
    private static List<Object[]> steps(Session s, Pulses pulses, long now, int most) {
        long active = s.activeSec(now), end = s.until(now);
        int n = (int)Math.max(0, Math.min(most, active));
        long[] sum = new long[n];
        int[] seen = new int[n];
        for (int i = pulses.first(s.start); n > 0 && i < pulses.count && pulses.at[i] < end; i++) {
            long t = pulses.at[i];
            if (s.paused(t)) continue;
            int step = (int)((t - s.start - s.pausedBefore(t)) * n / active);
            sum[step] += pulses.bpm[i];
            seen[step]++;
        }
        List<Object[]> result = new ArrayList<>();
        for (int i = 0; i < n; i++) {
            result.add(new Object[]{s.wall((i * active + n - 1) / n),
                    seen[i] == 0 ? JSONObject.NULL : Math.round((double)sum[i] / seen[i])});
        }
        return result;
    }

    // Offsets are seconds of elapsed time from the start, pauses included.
    private static JSONArray five(Session s, Pulses pulses, long now) {
        long length = s.until(now) - s.start;
        JSONArray result = new JSONArray();
        int i = pulses.first(s.start);
        for (long from = 0; from < length; from += 300) {
            long to = Math.min(from + 300, length), sum = 0;
            int seen = 0, max = 0;
            for (; i < pulses.count && pulses.at[i] < s.start + to; i++) {
                if (s.paused(pulses.at[i])) continue;
                sum += pulses.bpm[i];
                seen++;
                max = Math.max(max, pulses.bpm[i]);
            }
            result.put(new JSONArray().put(from).put(to)
                    .put(seen == 0 ? JSONObject.NULL : Math.round((double)sum / seen))
                    .put(seen == 0 ? JSONObject.NULL : max));
        }
        return result;
    }

    // Median pulse of the seconds in [from, to), ignoring paused ones.
    private static Double median(Session s, Pulses pulses, long from, long to) {
        int lo = pulses.first(from), hi = pulses.first(to), n = 0;
        int[] values = new int[hi - lo];
        for (int i = lo; i < hi; i++) {
            if (!s.paused(pulses.at[i])) values[n++] = pulses.bpm[i];
        }
        if (n == 0) return null;
        Arrays.sort(values, 0, n);
        return (values[(n - 1) / 2] + values[n / 2]) / 2.0;
    }

    private static JSONObject drop(Session s, Pulses pulses) throws JSONException {
        if (s.end == null) return null;
        long end = s.end;
        Double at0 = median(s, pulses, end - 10, end);
        JSONArray series = new JSONArray();
        for (int i = pulses.first(end); i < pulses.count && pulses.at[i] <= end + DROP_TAIL; i++) {
            series.put(new JSONArray().put(pulses.at[i] - end).put(pulses.bpm[i]));
        }
        if (at0 == null || series.length() == 0) return null;
        return new JSONObject().put("at0", at0)
                .put("after60", json(median(s, pulses, end + 55, end + 66)))
                .put("after120", json(median(s, pulses, end + 115, end + 126)))
                .put("series", series);
    }

    /** What the wrist did, one letter a minute, or null when nothing is known.
     * A dash is a minute without detailed motion or in a pause. */
    static JSONObject motion(Session s, List<ExerciseModel.Minute> minutes) throws JSONException {
        if (s.end == null) return null;
        long from = s.start / 60 * 60;
        char[] kinds = new char[(int)Math.min(STALE / 60 + 1, (s.end - from + 59) / 60)];
        Arrays.fill(kinds, '-');
        int known = 0;
        int[] count = new int[ExerciseModel.KINDS], pace = new int[ExerciseModel.KINDS], paced = new int[ExerciseModel.KINDS];
        for (ExerciseModel.Minute m : minutes) {
            long i = (m.t - from) / 60;
            if (!m.known() || m.t < from || i >= kinds.length || s.paused(Math.max(s.start, m.t))) continue;
            kinds[(int)i] = ExerciseModel.LETTERS.charAt(m.kind);
            known++;
            count[m.kind]++;
            if (m.steps > 0) {
                pace[m.kind] += m.steps;
                paced[m.kind]++;
            }
        }
        if (known == 0) return null;
        int walk = ExerciseModel.WALK, run = ExerciseModel.RUN;
        return new JSONObject().put("from", from).put("kinds", new String(kinds)).put("known", known)
                .put("walk", count[walk]).put("run", count[run]).put("ride", count[ExerciseModel.RIDE])
                .put("walkPace", paced[walk] == 0 ? JSONObject.NULL : Math.round((double)pace[walk] / paced[walk]))
                .put("runPace", paced[run] == 0 ? JSONObject.NULL : Math.round((double)pace[run] / paced[run]))
                .put("steps", pace[walk] + pace[run]);
    }

    // Minutes expire before pulses do, so the fuller record stays.
    private static void keepMotion(JSONObject fresh, JSONObject saved) throws JSONException {
        JSONObject now = fresh.optJSONObject("motion"), before = saved.optJSONObject("motion");
        if (before != null && (now == null || now.getInt("known") < before.getInt("known"))) {
            fresh.put("motion", before);
        }
    }

    /** Samples expire after 30 days. Fewer observed seconds than the saved
     * summary means some have gone, so the saved figures stay. */
    static JSONObject latest(JSONObject fresh, JSONObject saved) throws JSONException {
        if (saved == null) return fresh;
        keepMotion(fresh, saved);
        if (fresh.getInt("observedSec") >= saved.getInt("observedSec")) {
            if (fresh.isNull("drop") && !saved.isNull("drop")) fresh.put("drop", saved.get("drop"));
            return fresh;
        }
        for (String key : new String[]{"id", "type", "start", "end", "state", "sets", "motion"}) {
            if (fresh.has(key)) saved.put(key, fresh.get(key));
        }
        // The old figures stay. Do not try these thresholds on them again.
        return saved.put("checked", fresh.get("limits"));
    }

    static JSONObject brief(JSONObject detail) {
        detail.remove("series");
        detail.remove("five");
        detail.remove("drop");
        JSONObject motion = detail.optJSONObject("motion");
        if (motion != null) motion.remove("kinds");
        return shown(detail);
    }
}
