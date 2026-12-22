package local.straplab.phone;

import java.util.ArrayDeque;
import java.util.function.Consumer;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Whole-handset discharge. Wall time labels results, elapsed time measures them.
 * Only summaries survive a restart. Never join separate lock periods. */
final class PhoneDrain {
    static final long MINIMUM = 15 * 60_000L;
    private static final long CHECKPOINT = 5 * 60_000L;
    private static final int LIMIT = 7;
    private final ArrayDeque<JSONObject> history = new ArrayDeque<>();
    private final Consumer<String> save;
    private String state = "off";
    private long first = -1, last, ended, saved, shortMs, startedWall;
    private int startLevel, endLevel, startCharge, endCharge;
    private long startCpu, endCpu;
    private final int build;
    private boolean checkpointed;
    private final RecorderStats stats;
    private RecorderStats.Sample startStats, endStats;

    PhoneDrain(String stored, Consumer<String> save) {
        this(stored, save, null);
    }

    PhoneDrain(String stored, Consumer<String> save, RecorderStats stats) {
        this(stored, save, stats, 0);
    }

    PhoneDrain(String stored, Consumer<String> save, RecorderStats stats, int build) {
        this.build = build;
        this.stats = stats;
        this.save = save;
        try {
            JSONArray rows = new JSONArray(stored);
            for (int i = 0; i < Math.min(rows.length(), LIMIT); i++) {
                JSONObject row = rows.optJSONObject(i);
                if (row != null && row.optLong("durationMs") >= MINIMUM)
                    history.addLast(row);
            }
        } catch (JSONException ignored) { /* An unreadable display cache is optional. */ }
    }

    static String condition(boolean bluetooth, boolean plugged, boolean interactive, boolean locked) {
        if (!bluetooth) return "bluetooth";
        if (plugged) return "plugged";
        if (interactive || !locked) return "ready";
        return "measuring";
    }

    void sample(long elapsed, long wall, int percent, int microAh) {
        sample(elapsed, wall, percent, microAh, -1);
    }

    synchronized void sample(long elapsed, long wall, int percent, int microAh, long cpuMs) {
        if (elapsed < 0 || percent < 0 || percent > 100) {
            pause("unavailable");
            return;
        }
        // Gauge recalibration or a missed charging interval must never
        // create a negative result or extend the previous discharge.
        if (first >= 0 && (elapsed < last || percent > endLevel)) pause("unavailable");
        if (stats != null) endStats = stats.lockSample(elapsed, first < 0);
        if (first < 0) {
            startStats = endStats;
            first = saved = elapsed;
            startedWall = wall;
            startLevel = percent;
            startCharge = microAh;
            startCpu = cpuMs;
        } else if (cpuMs < endCpu) startCpu = -1;
        endCpu = cpuMs;
        state = "measuring";
        last = elapsed;
        ended = wall;
        endLevel = percent;
        endCharge = microAh;
        if (last - first >= MINIMUM && last - saved >= CHECKPOINT) checkpoint(false);
    }

    synchronized void pause(String why) {
        state = why;
        if (first < 0) return;
        if (last - first >= MINIMUM) {
            // A live checkpoint (including one left by a process death) is
            // never a completed comparison. Finalize even on the same tick.
            if (last != saved || stats != null) checkpoint("ready".equals(why) || "plugged".equals(why));
            shortMs = 0;
        } else {
            shortMs = last - first;
        }
        first = -1;
        checkpointed = false;
    }

    // Only totals leave the process, in the existing seven local battery rows.
    // In particular, never attach sensor times, connection identities or payloads.
    static JSONObject summary(RecorderStats.Sample end, RecorderStats.Sample start) throws JSONException {
        long duration = end.elapsed - (start == null ? 0 : start.elapsed);
        // A disconnect clears the connection, not the last mode observed while
        // locked. Never borrow a report from before an already-disconnected start.
        boolean observed = start != null && (start.tx > 0 && start.rx > 0
                || end.phyReports > start.phyReports);
        JSONObject data = new JSONObject().put("schema", 4).put("durationMs", duration)
                .put("tx", observed ? end.lastTx : end.tx).put("rx", observed ? end.lastRx : end.rx);
        if (observed && (end.tx == 0 || end.rx == 0)) data.put("lastKnown", true);
        for (RecorderStats.Count key : RecorderStats.Count.values()) {
            long delta = end.get(key) - (start == null ? 0 : start.get(key));
            if (delta > 0) data.put(key.name(), delta);
        }
        return data;
    }

    private void checkpoint(boolean complete) {
        long duration = last - first;
        double hours = duration / 3_600_000.0;
        try {
            JSONObject row = new JSONObject().put("end", ended / 1000).put("start", startedWall)
                    .put("durationMs", duration).put("from", startLevel).put("to", endLevel)
                    .put("complete", complete);
            // Local only. CPU milliseconds cannot be converted into phone mAh.
            if (build > 0) row.put("build", build);
            if (startCpu >= 0 && endCpu >= startCpu) row.put("cpuMs", endCpu - startCpu);
            // A whole-percent gauge that never ticked cannot prove zero drain.
            if (startLevel > endLevel) row.put("perHour", (startLevel - endLevel) / hours);
            // Distinguish a flat gauge from unavailable or rising counters.
            if (startCharge == endCharge && endCharge > 0) row.put("chargeFlat", true);
            if (startCharge > endCharge && endCharge > 0) {
                row.put("mahPerHour", (startCharge - endCharge) / 1000.0 / hours);
            }
            if (startStats != null && endStats != null) row.put("recorder", summary(endStats, startStats));
            if (checkpointed) history.removeFirst();
            history.addFirst(row);
            if (history.size() > LIMIT) history.removeLast();
            checkpointed = true;
            saved = last;
            shortMs = 0;
            save.accept(new JSONArray(history).toString());
        } catch (JSONException | RuntimeException ignored) {
            // Phone diagnostics must never prevent strap recording.
        }
    }

    // Sync context is useful even when a sensor gap rules out a controlled comparison.
    // 0 unknown, 1 regular exchanges, 2 none, 3 mixed.
    static int syncGroup(JSONObject row) {
        JSONObject s = row.optJSONObject("recorder");
        long ms = row.optLong("durationMs");
        if (s == null || s.optInt("schema") < 3 || ms != s.optLong("durationMs")) return 0;
        long recent = s.optLong("SYNC_RECENT_MS");
        // Build 27 included a possible pre-lock tail of up to 15 seconds.
        if (s.optLong("SYNC")==0 && recent>=0 && recent<=15_000) return 2;
        return s.optLong("SYNC")>0 && recent>=.9*ms && recent<=ms ? 1 : 3;
    }

    // Stable numeric reasons shared with the paired Mac. Never gate the actual
    // battery drop on the radio statistics. Old saved locks are reclassified too.
    static int comparisonReason(JSONObject row) {
        if (!row.optBoolean("complete")) return 8;
        JSONObject s = row.optJSONObject("recorder");
        long ms = row.optLong("durationMs");
        if (s == null || s.optInt("schema") < 3 || ms != s.optLong("durationMs")) return 6;
        if (ms < 3_600_000) return 1;
        if (s.optLong("RUNS") != 0 || s.optLong("RUN_ENDS") != 0) return 2;
        if (s.optLong("RUN_MS") < .95*ms || s.optLong("RUN_MS") > ms
                || s.optLong("MATCHED") < .95*(ms*32768.0/(1000*31504))) return 3;
        for (String key : new String[]{"BREAK_COMPACT","BREAK_MOTION","BREAK_OPTICAL",
                "INVALID_CLOCK","FAULTS","STALLS","WRITE_ERRORS"})
            if (s.optLong(key) != 0) return 4;
        if (s.optLong("SYNC_ERRORS") != 0) return 5;
        return syncGroup(row) == 3 ? 7 : 0;
    }

    static int comparisonGroup(JSONObject row) {
        int reason = comparisonReason(row);
        return reason == 0 || reason == 7 ? syncGroup(row) : 0;
    }

    // Negotiated on the paired link only. Do not copy arbitrary stored JSON,
    // phone levels, raw observations or identifiers into the report.
    synchronized JSONArray pairedReport(int build, long now, boolean details) throws JSONException {
        RecorderStats.Sample sample = stats.sample(now);
        JSONArray counters = new JSONArray();
        for (RecorderStats.Count key : new RecorderStats.Count[]{
                RecorderStats.Count.DISCONNECTS, RecorderStats.Count.TIMEOUT_DROPS,
                RecorderStats.Count.EARLY_ARMED, RecorderStats.Count.EARLY_TRIALS,
                RecorderStats.Count.EARLY_RECOVERED, RecorderStats.Count.EARLY_FAILED})
            counters.put(sample.get(key));
        JSONArray locks = new JSONArray();
        for (JSONObject row : history) {
            long ms = row.optLong("durationMs");
            int from = row.optInt("from",-1), to = row.optInt("to",-1);
            if (from<to || from>100 || to<0 || ms<MINIMUM) continue;
            double rate = row.optDouble("mahPerHour", -1);
            long micro = row.optBoolean("chargeFlat") ? 0
                    : rate > 0 ? Math.max(1, Math.round(rate*ms/3600.0)) : -1;
            JSONArray summary = new JSONArray().put(row.optLong("end")).put(ms).put(from-to)
                    .put(micro).put(comparisonGroup(row));
            if (details) summary.put(row.optBoolean("complete") ? 2 : 1)
                    .put(comparisonReason(row)).put(syncGroup(row));
            locks.put(summary);
        }
        return new JSONArray().put(build).put(sample.elapsed).put(counters).put(locks);
    }

    synchronized JSONObject snapshot() throws JSONException {
        return new JSONObject().put("state", state).put("shortMs", shortMs)
                .put("rows", new JSONArray(history));
    }
}
