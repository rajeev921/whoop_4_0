package local.straplab.phone;

import java.util.ArrayList;
import java.util.List;

/** Possible unlogged workouts from completed five-minute windows. With no
 * labelled workouts its accuracy is unknown, so it only ever suggests. */
final class WorkoutFinder {
    static final int BIN = 300;

    static final class Window {
        final long t;
        final Double meanBpm, moving; // null when not measured
        final int observed, active;   // seconds, active being zone 1 or higher

        Window(long t, Double meanBpm, int observed, int active, Double moving) {
            this.t = t;
            this.meanBpm = meanBpm;
            this.observed = observed;
            this.active = active;
            this.moving = moving;
        }
    }

    static final class Found {
        final long start, end;
        final String type;

        Found(long start, long end, String type) {
            this.start = start;
            this.end = end;
            this.type = type;
        }
    }

    static boolean qualifies(Window w, Double resting) {
        return w.observed >= 210 && w.moving != null && w.moving >= .35
                && (w.active >= 150 || resting != null && w.meanBpm != null && w.meanBpm >= resting + 35);
    }

    /** Windows are in time order. Excluded spans {start, end} are rests,
     * workouts and dismissals. Nothing after until has been completed. */
    static List<Found> find(List<Window> windows, Double resting, List<long[]> excluded,
                            int[] thresholds, long until) {
        List<Window> good = new ArrayList<>();
        for (Window w : windows) if (qualifies(w, resting)) good.add(w);
        List<Found> result = new ArrayList<>();
        for (int i = 0, j; i < good.size(); i = j + 1) {
            boolean bridged = false;
            for (j = i; j + 1 < good.size(); j++) {
                long step = good.get(j + 1).t - good.get(j).t;
                if (step == 2 * BIN && !bridged) bridged = true;
                else if (step != BIN) break;
            }
            long start = good.get(i).t, end = good.get(j).t + BIN;
            // A run which may still grow would be suggested too short, and
            // its own row would then stop the longer one.
            if (j - i + 1 < 3 || end + 2 * BIN > until || overlaps(excluded, start, end)) continue;
            double sum = 0;
            int observed = 0;
            for (Window w : windows) {
                if (w.t < start || w.t >= end || w.meanBpm == null) continue;
                sum += w.meanBpm * w.observed;
                observed += w.observed;
            }
            result.add(new Found(start, end, sum / observed < thresholds[1] ? "Walk" : "Other"));
        }
        return result;
    }

    private static boolean overlaps(List<long[]> spans, long start, long end) {
        for (long[] span : spans) {
            if (start < span[1] && end > span[0]) return true;
        }
        return false;
    }
}
