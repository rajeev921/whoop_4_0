package local.straplab.phone;

import java.util.ArrayList;
import java.util.List;

/** Possible unlogged workouts. Movement names walks, runs and rides and sets
 * their times. Pulse finds the rest in completed five-minute windows. It only
 * ever suggests, and the owner decides. */
final class WorkoutFinder {
    static final int BIN = 300, MIN = 60;
    private static final int WALK = 10, RUN = 3, RIDE = 8, SETTLE = 2 * BIN;
    private static final double SHARE = .6, RUN_SHARE = .3, SETS = .25;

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

    // On a fixed bicycle the wrist rests while the pulse works.
    private static boolean hard(Window w, int[] thresholds) {
        return w.observed >= 210 && w.meanBpm != null && w.meanBpm >= thresholds[1];
    }

    /** Minutes and windows are in time order. Excluded spans {start, end} are
     * rests, workouts and dismissals. Nothing after until has been completed. */
    static List<Found> find(List<ExerciseModel.Minute> minutes, List<Window> windows, Double resting,
                            List<long[]> excluded, int[] thresholds, long until) {
        List<Found> moved = new ArrayList<>();
        moves(minutes, true, moved);
        moves(minutes, false, moved);
        List<Found> result = new ArrayList<>();
        List<long[]> taken = new ArrayList<>(excluded);
        for (Found f : moved) {
            // A bus or a car shakes the wrist like a road, without raising the pulse.
            if ("Ride".equals(f.type)) {
                Double bpm = mean(windows, f.start, f.end);
                if (bpm == null || resting == null || bpm < resting + 15) continue;
            }
            if (overlaps(taken, f.start, f.end)) continue;
            // One which may still grow would be suggested too short, and its
            // own row would then stop the longer one.
            taken.add(new long[]{f.start, f.end});
            if (f.end + SETTLE <= until) result.add(f);
        }
        byPulse(minutes, windows, resting, taken, thresholds, until, result);
        result.sort((a, b) -> Long.compare(a.start, b.start));
        return result;
    }

    // Minutes of steps, or of riding, with up to two others in between.
    private static void moves(List<ExerciseModel.Minute> minutes, boolean steps, List<Found> out) {
        long start = 0, last = 0;
        int count = 0, ran = 0;
        for (int i = 0; i <= minutes.size(); i++) {
            ExerciseModel.Minute m = i < minutes.size() ? minutes.get(i) : null;
            boolean run = m != null && m.is(ExerciseModel.RUN);
            if (m != null && !(steps ? run || m.is(ExerciseModel.WALK) : m.is(ExerciseModel.RIDE))) continue;
            if (count > 0 && (m == null || m.t - last > 3 * MIN)) {
                int length = (int)((last - start) / MIN) + 1;
                boolean dense = count >= SHARE * length;
                if (dense && !steps && length >= RIDE) out.add(new Found(start, last + MIN, "Ride"));
                else if (dense && steps && ran >= RUN && ran >= RUN_SHARE * length) {
                    out.add(new Found(start, last + MIN, "Run"));
                } else if (dense && steps && length >= WALK) out.add(new Found(start, last + MIN, "Walk"));
                count = ran = 0;
            }
            if (m == null) break;
            if (count++ == 0) start = m.t;
            if (run) ran++;
            last = m.t;
        }
    }

    private static void byPulse(List<ExerciseModel.Minute> minutes, List<Window> windows, Double resting,
                                List<long[]> taken, int[] thresholds, long until, List<Found> out) {
        List<Window> good = new ArrayList<>();
        for (Window w : windows) {
            if (overlaps(taken, w.t, w.t + BIN)) continue;
            if (qualifies(w, resting) || hard(w, thresholds)
                    && 2 * MIN * new Moved(minutes, w.t, w.t + BIN).known >= BIN) good.add(w);
        }
        for (int i = 0, j; i < good.size(); i = j + 1) {
            boolean bridged = false;
            for (j = i; j + 1 < good.size(); j++) {
                long step = good.get(j + 1).t - good.get(j).t;
                if (step == 2 * BIN && !bridged) bridged = true;
                else if (step != BIN) break;
            }
            long start = good.get(i).t, end = good.get(j).t + BIN;
            if (j - i + 1 < 3 || end + SETTLE > until || overlaps(taken, start, end)) continue;
            Moved moved = new Moved(minutes, start, end);
            if (2 * MIN * moved.known >= end - start) {
                // Movement was recorded and holds no steps. Housework raises
                // the pulse a little, exercise a lot.
                if (moved.gym >= SETS * moved.windows) out.add(new Found(start, end, "Strength"));
                else if (mean(windows, start, end) >= thresholds[1]) out.add(new Found(start, end, "Other"));
            } else {
                // Without detailed motion the kind stays open, and only a
                // pulse which clearly rose is worth a question.
                for (int k = i; k <= j; k++) {
                    if (!hard(good.get(k), thresholds)) continue;
                    out.add(new Found(start, end, "Other"));
                    break;
                }
            }
        }
    }

    private static final class Moved {
        int known, windows, gym;

        Moved(List<ExerciseModel.Minute> minutes, long start, long end) {
            for (ExerciseModel.Minute m : minutes) {
                if (m.t < start || m.t >= end || !m.known()) continue;
                known++;
                windows += m.windows;
                gym += m.gym;
            }
        }
    }

    // Mean pulse of the windows that touch the span, by observed seconds.
    private static Double mean(List<Window> windows, long start, long end) {
        double sum = 0;
        int observed = 0;
        for (Window w : windows) {
            if (w.t + BIN <= start || w.t >= end || w.meanBpm == null) continue;
            sum += w.meanBpm * w.observed;
            observed += w.observed;
        }
        return observed == 0 ? null : sum / observed;
    }

    private static boolean overlaps(List<long[]> spans, long start, long end) {
        for (long[] span : spans) {
            if (start < span[1] && end > span[0]) return true;
        }
        return false;
    }
}
