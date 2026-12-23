package local.straplab.phone;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.NavigableMap;

/** Shapes stored five-minute figures into the day and night views. */
final class DayViews {
    private static final int BIN = 300, OBSERVED = 0, SUM = 1, ACTIVE = 2, WEIGHT = 3;
    private static final int USUAL_OBSERVED = 8 * 3600;

    /** Figures of one completed local day. */
    static final class Past {
        final LocalDate date;
        final int observed;
        final int[] minutes;  // active minutes by local hour
        final double[] load;  // cumulative load at each half hour

        private Past(LocalDate date, int observed, int[] minutes, double[] load) {
            this.date = date;
            this.observed = observed;
            this.minutes = minutes;
            this.load = load;
        }
    }

    /** Completed days, kept until one of their blocks or a setting changes. */
    static final class Cache {
        private final Map<LocalDate, Past> days = new HashMap<>();
        private ZoneId zone;
        private int[] limits;
        private long boundary, generation;

        /** Call before reading blocks, and give the result to put(). */
        synchronized long open(ZoneId tz, int[] thresholds, long cutoff, LocalDate oldest) {
            if (!tz.equals(zone) || limits != thresholds || boundary != cutoff) {
                zone = tz;
                limits = thresholds;
                boundary = cutoff;
                generation++;
                days.clear();
            }
            days.keySet().removeIf(date -> date.isBefore(oldest));
            return generation;
        }

        synchronized Past get(LocalDate date) { return days.get(date); }

        synchronized void put(long seen, Past past) {
            if (seen == generation) days.put(past.date, past);
        }

        synchronized void changed(long block) {
            generation++;
            if (zone != null) days.remove(Instant.ofEpochSecond(block).atZone(zone).toLocalDate());
        }
    }

    /** Pulse is {observed, sum, active, weight} by five-minute block. */
    static Past past(LocalDate date, ZoneId zone, NavigableMap<Long, int[]> pulse) {
        long from = date.atStartOfDay(zone).toEpochSecond();
        long to = date.plusDays(1).atStartOfDay(zone).toEpochSecond();
        double[] load = new double[48];
        for (int i = 0; i < load.length; i++) {
            long until = date.atStartOfDay().plusSeconds((i + 1) * 1800L).atZone(zone).toEpochSecond();
            load[i] = Workouts.score(sum(pulse, from, until, WEIGHT));
        }
        return new Past(date, sum(pulse, from, to, OBSERVED), minutes(from, to, zone, pulse), load);
    }

    private static int[] minutes(long from, long to, ZoneId zone, NavigableMap<Long, int[]> pulse) {
        int[] result = new int[24];
        for (Map.Entry<Long, int[]> block : pulse.subMap(from, true, to, false).entrySet()) {
            // Both runs of a repeated clock hour belong to that hour.
            result[Instant.ofEpochSecond(block.getKey()).atZone(zone).getHour()] += block.getValue()[ACTIVE];
        }
        for (int i = 0; i < result.length; i++) result[i] /= 60;
        return result;
    }

    /** Pulse covers today and the last 24 hours. Previous holds the seven days
     * before today, oldest first. Motion comes from the nightly analysis bins. */
    static JSONObject day(long now, ZoneId zone, NavigableMap<Long, int[]> pulse,
                          Map<Long, PixelWellness.Bin> motion, JSONArray stress, List<Past> previous)
            throws JSONException {
        LocalDate today = Instant.ofEpochSecond(now).atZone(zone).toLocalDate();
        long end = now / BIN * BIN, first = end - 86400;
        long midnight = today.atStartOfDay(zone).toEpochSecond();
        int weight = sum(pulse, midnight, Math.max(midnight, first), WEIGHT);
        int observed = sum(pulse, midnight, Math.max(midnight, first), OBSERVED);
        JSONArray bins = new JSONArray(), coverage = new JSONArray();
        int covered = 0;
        for (long t = first; t < end; t += BIN) {
            int[] p = pulse.get(t);
            if (p != null) covered += p[OBSERVED];
            if (p != null && t >= midnight) {
                weight += p[WEIGHT];
                observed += p[OBSERVED];
            }
            bins.put(new JSONArray().put(t).put(mean(p == null ? 0 : p[SUM], p == null ? 0 : p[OBSERVED]))
                    .put(moving(motion.get(t)))
                    .put(t < midnight ? JSONObject.NULL : Workouts.json(Workouts.load(weight, observed))));
            if ((t - first) / BIN % 3 == 2) {
                coverage.put(Math.min(100, Math.round(covered / 9.0)));
                covered = 0;
            }
        }
        JSONArray hours = new JSONArray();
        for (Past day : previous.subList(1, previous.size())) hours.put(hours(day.date, day.minutes));
        hours.put(hours(today, minutes(midnight, today.plusDays(1).atStartOfDay(zone).toEpochSecond(),
                zone, pulse)));
        return new JSONObject().put("bins", bins).put("usualLoad", Workouts.json(usualLoad(previous)))
                .put("hours", hours).put("stress", Workouts.json(stress)).put("coverage", coverage);
    }

    private static JSONObject hours(LocalDate date, int[] minutes) throws JSONException {
        JSONArray active = new JSONArray();
        for (int m : minutes) active.put(m);
        return new JSONObject().put("date", date.toString()).put("active", active);
    }

    private static JSONArray usualLoad(List<Past> previous) throws JSONException {
        List<Past> days = new ArrayList<>();
        for (Past day : previous) if (day.observed >= USUAL_OBSERVED) days.add(day);
        if (days.size() < 3) return null;
        JSONArray result = new JSONArray();
        for (int i = 0; i < 48; i++) {
            List<Double> loads = new ArrayList<>();
            for (Past day : days) loads.add(day.load[i]);
            Collections.sort(loads);
            double median = (loads.get((loads.size() - 1) / 2) + loads.get(loads.size() / 2)) / 2;
            result.put(new JSONArray().put((i + 1) * 1800).put(Math.round(median * 10) / 10.0));
        }
        return result;
    }

    private static int sum(NavigableMap<Long, int[]> pulse, long from, long to, int field) {
        int total = 0;
        if (to > from) {
            for (int[] p : pulse.subMap(from, true, to, false).values()) total += p[field];
        }
        return total;
    }

    /** Blocks from 30 minutes before the rest to 30 minutes after it. Vitals
     * are {hrv, breathing or NaN} for the windows the nightly summary used. */
    static JSONArray night(long start, long end, long until, Map<Long, PixelWellness.Bin> bins,
                           Map<Long, double[]> vitals) throws JSONException {
        JSONArray result = new JSONArray();
        long last = Math.min(until / BIN * BIN, end + 1800);
        for (long t = (start - 1800) / BIN * BIN; t < last; t += BIN) {
            PixelWellness.Bin b = bins.get(t);
            double[] v = vitals.get(t);
            result.put(new JSONArray().put(t)
                    .put(mean(b == null ? 0 : b.sum, b == null ? 0 : b.seconds)).put(moving(b))
                    .put(v == null ? JSONObject.NULL : Math.round(v[0] * 10) / 10.0)
                    .put(v == null || Double.isNaN(v[1]) ? JSONObject.NULL : Math.round(v[1] * 10) / 10.0));
        }
        return result;
    }

    private static Object mean(long sum, int observed) {
        return observed == 0 ? JSONObject.NULL : Math.round((double)sum / observed);
    }

    // Unknown below the same minute of coverage the analysis requires.
    static Object moving(PixelWellness.Bin b) {
        return b == null || b.motion < 60 ? JSONObject.NULL : Math.round(b.activeFraction() * 100) / 100.0;
    }
}
