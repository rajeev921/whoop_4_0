package local.straplab.phone;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.ConcurrentHashMap;

/** Phone-only estimates. Overnight breathing uses cached results from
 * individual beat windows. No device access or writes in this layer. */
final class PixelWellness {
    static final int BIN = 300;
    static final int LOOKBACK_DAYS = 14;

    static Double pulseMedian(int[] histogram, int n) {
        if (n == 0) return null;
        int seen = 0, left = 0;
        for (int bpm = 30; bpm <= 240; bpm++) {
            seen += histogram[bpm];
            if (left == 0 && seen > (n - 1) / 2) left = bpm;
            if (seen > n / 2) return (left + bpm) / 2.0;
        }
        throw new IllegalStateException("Incomplete pulse histogram");
    }

    static final class Bin {
        final long t;
        int seconds, weight, sum, motion, moving, paired, pairs;
        boolean historyMotion;
        // A more complete history stream has no gyro. Preserve evidence of
        // movement in the live recording even when history fills its gaps.
        private double liveFraction;
        Double hrv;

        Bin(long t) { this.t = t; }
        double pulse() { return (double)sum / seconds; }
        double activeFraction() {
            return Math.max(liveFraction, motion == 0 ? 0 : (double)moving / motion);
        }
        boolean quiet() { return motion >= 60 && activeFraction() < .5; }
        boolean still() { return motion >= 60 && activeFraction() <= .12; }
        boolean usable() { return seconds >= 240 && seconds <= BIN && pulse() >= 30 && pulse() <= 240; }
        void preferHistoryMotion(int covered, int active) {
            if (covered <= motion || covered > BIN || active < 0 || active > covered) return;
            if (motion >= 60) liveFraction = activeFraction();
            motion = covered;
            moving = active;
            historyMotion = true;
        }
    }

    /** A computation can finish after a local commit or a Mac backfill. The
     * comparison and publication are atomic, with no SQL under the lock. */
    static final class Summary<T> {
        private long generation, pulseGeneration, asOf, cutoff;
        private ZoneId zone;
        private int[] limits;
        private T report;

        synchronized long generation() { return generation; }
        synchronized long pulseGeneration() { return pulseGeneration; }

        synchronized void coverageChanged() {
            generation++;
            report = null;
        }

        synchronized void pulseChanged() {
            pulseGeneration++;
            coverageChanged();
        }

        synchronized T current(long now, ZoneId tz, int[] thresholds, long boundary) {
            return report != null && now >= asOf && now - asOf < 60 && now / BIN == asOf / BIN
                    && zone.equals(tz) && limits == thresholds && cutoff == boundary ? report : null;
        }

        synchronized void publish(long expected, long now, ZoneId tz, int[] thresholds,
                                  long boundary, T value) {
            if (expected != generation) return;
            asOf = now;
            zone = tz;
            limits = thresholds;
            cutoff = boundary;
            report = value;
        }
    }

    /** One analysis worker populates these slots. Either writer can detach
     * a slot during a read. Never look it up again to publish that read. */
    static final class Derived {
        static final class Entry {
            Double rate;
            int[] limits;
            int weight;
        }

        interface WeightReader { void read(List<Bin> dirty, int[] limits); }

        private final ConcurrentHashMap<Long, Entry> entries = new ConcurrentHashMap<>();

        void invalidate(long t) { entries.remove(t); }
        void trim(long lo, long hi) { entries.keySet().removeIf(t -> t < lo || t >= hi); }
        Entry entry(long t) { return entries.computeIfAbsent(t, ignored -> new Entry()); }

        void weights(Iterable<Bin> bins, int[] limits, WeightReader reader) {
            List<Bin> dirty = new ArrayList<>();
            List<Entry> slots = new ArrayList<>();
            for (Bin b : bins) {
                if (b.seconds == 0) continue;
                Entry slot = entry(b.t);
                if (slot.limits == limits) {
                    b.weight = slot.weight;
                    continue;
                }
                dirty.add(b);
                slots.add(slot);
            }
            if (dirty.isEmpty()) return;
            // Bound SQL parameters even for a cold, fully populated week.
            for (int i = 0; i < dirty.size(); i += 128) {
                reader.read(dirty.subList(i, Math.min(i + 128, dirty.size())), limits);
            }
            for (int i = 0; i < dirty.size(); i++) {
                Entry slot = slots.get(i);
                if (dirty.get(i).weight < 0) continue;  // Retry missing source samples.
                slot.weight = dirty.get(i).weight;
                slot.limits = limits;
            }
        }
    }

    /** Only the two latest frame stamps and a rolling block are retained.
     * Match exact strap clocks, deduplicate by sensor second, and assign to
     * the phone receive-time block to align with its one-second pulse table. */
    static final class Waves {
        private long motionClock, opticalClock, lastPair, lastMotion;
        private double x, y, z;
        private Bin current;
        private boolean scheduled;

        Bin accept(long received, byte[] raw) {
            if (raw.length < 6 || raw[4] != 43 || !((raw.length == 1928 && raw[5] == 10)
                    || (raw.length == 1932 && raw[5] == 11 && raw[18] == 50 && raw[19] == 4
                        && raw[1293] == 50 && raw[1294] == 2 && (raw[1295] & 255) == 200))) return null;
            long sec = u16(raw, 11) + 65536L * u16(raw, 13);
            int ticks = u16(raw, 15);
            if (ticks >= 32768 || sec == 0) return null;
            long clock = sec * 32768 + ticks;
            long time = received / BIN * BIN;
            Bin finished = current != null && current.t != time ? take() : null;
            if (current == null) current = new Bin(time);
            if (raw[5] == 10) {
                motionClock = clock;
                if (sec > lastMotion) {
                    double a = axis(raw, 89), b = axis(raw, 289), c = axis(raw, 489);
                    // Like the Mac, compare consecutive one-second mean acceleration vectors.
                    if (sec == lastMotion + 1 && a*a + b*b + c*c > .01 && x*x + y*y + z*z > .01) {
                        current.motion++;
                        if (square(a - x) + square(b - y) + square(c - z) > square(.015)
                                || rotating(raw)) {
                            current.moving++;
                        }
                    }
                    x = a; y = b; z = c;
                    lastMotion = sec;
                }
            } else {
                opticalClock = clock;
            }
            if (motionClock == opticalClock && sec > lastPair) {
                current.paired++;
                lastPair = sec;
            }
            return finished;
        }

        Bin take() {
            Bin result = current;
            current = null;
            return result;
        }

        // The first pending count starts a one-minute timer. Subsequent
        // samples and five-minute rollovers never postpone that checkpoint.
        boolean armCheckpoint() {
            if (scheduled || current == null || current.motion + current.paired == 0) return false;
            scheduled = true;
            return true;
        }

        Bin checkpoint() {
            scheduled = false;
            return take();
        }

        private static int u16(byte[] b, int i) { return (b[i] & 255) | ((b[i+1] & 255) << 8); }
        private static boolean rotating(byte[] raw) {
            // Same 3 x 100 signed gyro counts and scale as protocol.py.
            // Compare RMS to 5 degrees/s without losing alternating turns to
            // a signed mean. Only the existing moving-second count persists.
            long energy = 0;
            for (int i = 692; i < 1292; i += 2) {
                int count = (short)u16(raw, i);
                energy += count * count;
            }
            return energy > 100 * square(5 * 32768.0 / 2000);
        }
        private static double axis(byte[] b, int offset) {
            int sum = 0;
            for (int i = offset; i < offset + 200; i += 2) sum += (short)u16(b, i);
            return sum / 409600.0;
        }
    }

    /** Derive movement from one independently verified history batch. Like
     * protocol.py use v24 gravity at byte 40 or v25 fixed-point at byte 73.
     * Require a contact-positive v24 for both, and never compare formats.
     * Byte marks are 0 unknown, 1 still, 2 moving. Replayed data is idempotent. */
    static final class HistoryMotion {
        private final TreeMap<Long, double[]> primary = new TreeMap<>(), secondary = new TreeMap<>();

        void accept(long second, byte[] raw) {
            if (raw.length < 6 || raw[4] != 47) return;
            ByteBuffer data = ByteBuffer.wrap(raw).order(ByteOrder.LITTLE_ENDIAN);
            if (raw[5] == 24 && raw.length == 104 && raw[55] != 0) {
                primary.put(second, vector(data.getFloat(40), data.getFloat(44), data.getFloat(48)));
            } else if (raw[5] == 25 && raw.length == 84) {
                secondary.put(second, vector(data.getShort(73)/16384., data.getShort(75)/16384.,
                        data.getShort(77)/16384.));
            }
        }

        private static double[] vector(double x, double y, double z) {
            double magnitude2 = x*x + y*y + z*z;
            return magnitude2 > .01 && magnitude2 <= 16*16 ? new double[]{x,y,z} : null;
        }

        Map<Long, byte[]> blocks() {
            Map<Long, byte[]> blocks = new TreeMap<>();
            for (long second : primary.keySet()) {
                if (!primary.containsKey(second - 1)) continue;
                double[] a = primary.get(second - 1), b = primary.get(second);
                if (a == null || b == null) {
                    a = secondary.get(second - 1);
                    b = secondary.get(second);
                }
                if (a == null || b == null) continue;
                double d = square(a[0]-b[0]) + square(a[1]-b[1]) + square(a[2]-b[2]);
                byte[] marks = blocks.computeIfAbsent(second / BIN * BIN, t -> new byte[BIN]);
                marks[(int)(second % BIN)] = (byte)(d > square(.015) ? 2 : 1);
            }
            return blocks;
        }

        static Bin combine(long start, byte[] marks, byte[] saved) {
            Bin b = new Bin(start);
            for (int i = 0; i < BIN; ++i) {
                if (saved != null && saved.length == BIN && (saved[i] == 1 || saved[i] == 2)) {
                    marks[i] = (byte)Math.max(marks[i], saved[i]);
                }
                if (marks[i] != 0) b.motion++;
                if (marks[i] == 2) b.moving++;
            }
            return b;
        }
    }

    /** Same two-half spectral agreement check as coach.py. Never bridge a
     * transport switch, implausible beat, artifact jump or reception gap. */
    static final class Breath {
        // At most 1000 plausible beats per five minutes. Reject longer streams.
        private final double[] rr = new double[1000];
        private long last;
        private int source, count, run, start, best;
        private boolean invalid;

        void add(long time, byte[] blob, int rank) {
            if (blob == null) return;
            if (blob.length == 0) { run = 0; return; }
            if (blob.length % 8 != 0) { invalid = true; return; }
            if (time - last > 3 || time < last || rank != source) run = 0;
            source = rank;
            last = time;
            ByteBuffer data = ByteBuffer.wrap(blob);
            while (data.hasRemaining()) {
                double v = data.getDouble();
                if (!PixelMetrics.plausible(v)) { run = 0; continue; }
                if (count == rr.length) { invalid = true; return; }
                if (run > 0 && Math.abs(v - rr[count-1]) > .25 * rr[count-1]) run = 0;
                rr[count++] = v;
                if (++run > best) { best = run; start = count - run; }
            }
        }

        Double estimate() {
            if (invalid || best < 70) return null;
            double span = 0;
            for (int i = start + 1; i < start + best; ++i) span += rr[i];
            if (span < 100000 || span > 305000) return null;
            int mid = start + best / 2;
            int a = peak(start, mid), b = peak(mid, start + best);
            return a > 0 && b > 0 && Math.abs(a-b) <= 1 ? (a+b)/2.0 : null;
        }

        private int peak(int lo, int hi) {
            double[] sorted = Arrays.copyOfRange(rr, lo, hi);
            Arrays.sort(sorted);
            double center = (sorted[(sorted.length-1)/2] + sorted[sorted.length/2])/2;
            int top = Math.min(25, (int)(28000 / center));
            double total = 0, highest = 0;
            int result = 0;
            for (int rate = 7; rate <= top; rate++) {
                double t = 0, a = 0, b = 0;
                int good = 0;
                for (int i = lo; i < hi; i++) {
                    t += rr[i];
                    double delta = rr[i] - center;
                    if (Math.abs(delta) >= center * .25) continue;
                    good++;
                    double angle = 2 * Math.PI * rate / 60000 * t;
                    a += delta * Math.sin(angle);
                    b += delta * Math.cos(angle);
                }
                if (good < .85 * (hi-lo)) return 0;
                double power = a*a + b*b;
                total += power;
                if (power > highest) { highest = power; result = rate; }
            }
            return highest > .28 * total ? result : 0;
        }
    }

    static final class Episode {
        final long start, end;
        final int restMin;
        final String kind;
        Episode(Rest rest) {
            start = rest.start;
            end = rest.end;
            restMin = rest.seconds / 60;
            kind = restMin < 180 ? "nap" : "rest";
        }
    }

    static final class Day {
        final LocalDate date;
        final List<Episode> episodes = new ArrayList<>();
        String confidence;
        int breakMin;
        long start, end;
        int observedMin, motionMin, historyMotionMin, baselineNights, nextBaselineNights;
        int hrvWindows, respWindows;
        Integer restMin, rawMin, recovery;
        Double rhr, hrv, resp, cardio;
        boolean provisional;
        Day(LocalDate date) { this.date = date; }
        boolean eligible() {
            return !provisional && restMin != null && restMin >= 180
                    && rhr != null && hrv != null && resp != null;
        }
        String recoveryReason() {
            if (restMin == null) return "No main rest detected yet. Short naps stay separate.";
            if (provisional) return "Rest end unconfirmed. Waiting for sustained waking activity.";
            if (restMin < 180) return restMin + "/180 recorded minutes of overnight rest.";
            if (hrv == null) return hrvWindows + "/3 overnight HRV windows with quiet movement data.";
            if (resp == null) return respWindows + "/3 stable overnight breathing estimates.";
            if (baselineNights < 3) {
                if (nextBaselineNights >= 3) return "3 of 3 nights collected. "
                        + "A score can appear after the next qualifying night.";
                return nextBaselineNights + " of 3 nights collected. "
                        + "Scoring needs three earlier qualifying nights within seven days.";
            }
            return "";
        }
    }

    interface Respiratory { Double estimate(Bin bin); }

    final List<Day> days = new ArrayList<>();
    final List<Day> priorDays = new ArrayList<>();
    Double stress, lastStress;
    boolean stressHistory, lastStressHistory;
    long stressAt, lastStressAt;
    int stressWindows;
    String stressReason = "";

    private static int lowerBound(List<Bin> bins, long target) {
        int lo = 0, hi = bins.size();
        while (lo < hi) {
            int mid = (lo + hi) >>> 1;
            if (bins.get(mid).t < target) lo = mid + 1;
            else hi = mid;
        }
        return lo;
    }

    // Input is in chronological order, exclusively completed bins.
    PixelWellness(List<Bin> bins, ZoneId zone, long now, Respiratory respiratory) {
        LocalDate today = Instant.ofEpochSecond(now).atZone(zone).toLocalDate();
        List<Rest> rests = findRest(bins);
        for (int i = LOOKBACK_DAYS - 1; i >= 0; --i) {
            Day day = new Day(today.minusDays(i));
            long midnight = day.date.atStartOfDay(zone).toEpochSecond();
            long tomorrow = day.date.plusDays(1).atStartOfDay(zone).toEpochSecond();
            int seconds = 0, weight = 0, paired = 0;
            boolean completeWeight = true;
            for (int j = lowerBound(bins, midnight); j < bins.size(); ++j) {
                Bin b = bins.get(j);
                if (b.t >= tomorrow) break;
                seconds += b.seconds;
                if (b.weight < 0) completeWeight = false;
                else weight += b.weight;
                paired += b.paired;
            }
            day.observedMin = seconds / 60;
            if (paired > 0) day.rawMin = paired / 60;
            if (seconds >= 60 && completeWeight) day.cardio = tenth(100 * (1 - Math.exp(-weight / 7200.0)));
            candidate(day, rests, bins, midnight, tomorrow, now, respiratory);
            recover(day);
            days.add(day);
        }
        priorDays.addAll(days.subList(0, days.size() - 7));
        days.subList(0, days.size() - 7).clear();
        stress(bins, now);
    }

    /** Raw clocks define rest boundaries. The user's coaching plan does not
     * constrain the search. Keep observed bins separate from elapsed time so a
     * bathroom break is never counted as rest or fed to the vital estimates. */
    private static final class Rest {
        final List<Bin> rows = new ArrayList<>();
        long start, end;
        int seconds, stillSeconds;
        int tail;
        double floor;

        void add(Bin b) {
            if (rows.isEmpty()) start = b.t;
            rows.add(b);
            end = b.t + BIN;
            seconds += b.seconds;
            if (b.still()) stillSeconds += b.seconds;
            tail++;
        }

        // Permit an observed low pulse to support the edge after losing the
        // motion stream, but don't infer an unlimited continuation from it.
        void finish() {
            if (stillSeconds > 0) {
                int first = 0, last = rows.size() - 1;
                while (!rows.get(first).still()) first++;
                while (!rows.get(last).still()) last--;
                int keep = 4 * 3600 / BIN;
                if (first > keep || last + keep < rows.size() - 1) {
                    List<Bin> retained = new ArrayList<>(rows.subList(Math.max(first - keep, 0),
                            Math.min(rows.size(), last + keep + 1)));
                    rows.clear();
                    seconds = stillSeconds = tail = 0;
                    for (Bin b : retained) add(b);
                }
            }
            List<Double> pulses = new ArrayList<>();
            for (Bin b : rows) pulses.add(b.pulse());
            floor = median(pulses);
        }

        boolean joins(Rest next, List<Bin> bins) {
            long gap = next.start - end;
            if (gap < BIN || gap > 4 * BIN || Math.abs(floor - next.floor) > 8) return false;
            int n = (int)(gap / BIN);
            int i = lowerBound(bins, end);
            double base = Math.max(floor, next.floor);
            double middleMotion = 0, edgeMotion = 0, middlePulse = 0, edgePulse = 0;
            boolean raised = false;
            for (int j = 0; j < n; j++) {
                Bin b = bins.get(i+j);
                if (b.t != end + j * BIN || !b.usable()) return false;
                raised |= b.pulse() > base + 8;
                double rise = Math.max(0, b.pulse() - base);
                if (j == 0 || j == n-1) {
                    edgeMotion += b.activeFraction();
                    edgePulse += rise;
                } else {
                    middleMotion += b.activeFraction();
                    middlePulse += rise;
                }
            }
            // A movement-only outlier cannot establish a waking transition.
            // Two or more active bins require substantial quiet on both sides.
            if (n == 1) return raised && tail >= 6 && next.rows.size() >= 6;
            // A 15 minute interruption starting off the five-minute grid
            // touches four blocks. Require two partial outer blocks whose
            // combined activity fits one typical inner block. Reject 20 min.
            boolean partial = middleMotion > 0 ? edgeMotion * (n-2) <= 1.10 * middleMotion
                    : middlePulse > 0 && edgePulse * (n-2) <= 1.10 * middlePulse;
            if (n == 4 && !partial) return false;
            int need = n == 2 || (n == 3 && partial) ? 6 : 12;
            return tail >= need && next.rows.size() >= need &&
                    stillSeconds >= need * 240 && next.stillSeconds >= need * 240;
        }

        void join(Rest next) {
            rows.addAll(next.rows);
            tail = next.tail;
            end = next.end;
            seconds += next.seconds;
            stillSeconds += next.stillSeconds;
            floor = next.floor;
        }

        boolean transition(List<Bin> bins, boolean after) {
            long edge = after ? end : start;
            int index = lowerBound(bins, edge);
            int awake = 0, missing = 0;
            boolean corroborated = false;
            for (int j = 0; j < 6; j++) {
                int i = after ? index + j : index - j - 1;
                if (i < 0 || i >= bins.size()) break;
                Bin b = bins.get(i);
                if (b.t != edge + (after ? j : -j-1) * BIN) break;
                if (!b.usable()) {
                    // A partially received block can corroborate an already
                    // observed wake rise. Never treat missing pulse as waking.
                    if (awake > 0 && b.seconds >= 210 && b.seconds < 240 &&
                            b.pulse() <= 240 && b.pulse() >= floor + Math.max(10, floor * .15)) {
                        corroborated = true;
                        continue;
                    }
                    if (++missing > 1) break;
                    continue;
                }
                if (b.pulse() >= floor + Math.max(6, floor * .10)
                        || (b.motion >= 60 && b.activeFraction() > .35)) awake++;
                else if (awake == 0 && b.motion < 60) return false;
            }
            return awake >= 3 || (awake >= 2 && corroborated);
        }
    }

    // Keep the strict stillness and pulse gates for every minute counted.
    // A wrist turn or a partially received block with measured quiet pulse
    // can connect adjacent stretches, without contributing time or vitals.
    private static int quietBridge(Rest run, List<Bin> bins, int i, int floor) {
        int size = run.rows.size();
        if (run.tail < 2 || !run.rows.get(size-1).still() || !run.rows.get(size-2).still()) return 0;
        long start = run.end;
        for (int j = 0; j <= 2 && i+j < bins.size(); j++) {
            Bin b = bins.get(i+j);
            if (b.t != start + j*BIN || b.seconds < 180 || b.seconds > BIN ||
                    b.motion < 120 || b.activeFraction() > .35 || b.pulse() < 30 ||
                    b.pulse() > Math.min(90, floor + 5)) return 0;
            if (b.usable() && b.still()) {
                if (j == 0 || i+j+1 >= bins.size()) return 0;
                Bin next = bins.get(i+j+1);
                // Repeated turns must not let a mostly active span pass.
                long span = (next.t - run.start) / BIN + 1;
                return next.t == b.t+BIN && next.still() && next.usable() &&
                        next.pulse() <= Math.min(90, floor + 9) && 4L*(size+2) >= 3L*span ? j : 0;
            }
        }
        return 0;
    }

    private static List<Rest> findRest(List<Bin> bins) {
        List<Rest> rests = new ArrayList<>();
        // A rolling lower pulse band, independent of midnight, adapts to
        // daytime sleep. Use a bounded histogram instead of sorting per bin.
        int[] pulse = new int[241];
        int lo = 0, hi = 0, count = 0;
        Rest run = null;
        for (int i = 0; i < bins.size(); i++) {
            Bin b = bins.get(i);
            while (hi < bins.size() && bins.get(hi).t < b.t + 43200) {
                Bin row = bins.get(hi++);
                if (row.usable()) { pulse[(int)Math.round(row.pulse())]++; count++; }
            }
            while (lo < hi && bins.get(lo).t < b.t - 43200) {
                Bin row = bins.get(lo++);
                if (row.usable()) { pulse[(int)Math.round(row.pulse())]--; count--; }
            }
            int floor = 30, k = count / 10;
            while (floor < 240 && k >= pulse[floor]) k -= pulse[floor++];
            boolean still = b.still();
            boolean low = b.usable() && (still || b.motion < 60)
                    && b.pulse() <= Math.min(90, floor + (still ? 9 : 5));
            // A single mild pulse rise when motion stops is not sustained
            // waking. Require observed low pulse immediately on both sides.
            if (!low && b.usable() && b.motion < 60 && b.pulse() <= Math.min(90, floor + 9)
                    && run != null && run.end == b.t && i + 1 < bins.size()) {
                Bin next = bins.get(i + 1);
                low = bins.get(i - 1).pulse() <= floor + 5 && next.t == b.t + BIN
                        && next.usable() && next.pulse() <= floor + 5;
            }
            int skip = !low && run != null && run.end == b.t ? quietBridge(run, bins, i, floor) : 0;
            if (skip > 0) {
                // Skip at most two observed but excluded blocks. The rolling
                // histogram will catch up at the next retained timestamp.
                i += skip;
                run.tail = 0;
                run.add(bins.get(i));
                continue;
            }
            if (run != null && (!low || run.end != b.t)) {
                appendRest(rests, run, bins);
                run = null;
            }
            if (low) {
                if (run == null) run = new Rest();
                run.add(b);
            }
        }
        if (run != null) appendRest(rests, run, bins);
        return rests;
    }

    private static void appendRest(List<Rest> rests, Rest run, List<Bin> bins) {
        if (run.seconds < 30 * 60) return;
        run.finish();
        Rest previous = rests.isEmpty() ? null : rests.get(rests.size() - 1);
        if (previous != null && previous.joins(run, bins)) previous.join(run);
        else rests.add(run);
    }

    private static void candidate(Day day, List<Rest> rests, List<Bin> bins,
                                  long midnight, long tomorrow, long now, Respiratory respiratory) {
        Rest main = null;
        List<Rest> confirmed = new ArrayList<>();
        for (Rest r : rests) {
            // Assign each interval once, by local wake date. Never split on
            // midnight or convert a short nap into a qualifying night.
            if (r.end < midnight || r.end >= tomorrow || r.end - r.start > 14 * 3600) continue;
            boolean woke = now >= r.end + 1800 && r.transition(bins, true);
            boolean supported = r.stillSeconds * 2 >= r.seconds;
            boolean bounded = woke && supported && r.transition(bins, false);
            if (bounded) confirmed.add(r);
            if (r.seconds < 3600 || (r.seconds < 10800 && bounded)) continue;
            // A longer pulse-only interval must not displace a main rest
            // supported by both pulse and movement on the same wake date.
            boolean anchored = supported && r.seconds >= 10800;
            boolean hadAnchor = main != null && main.stillSeconds * 2 >= main.seconds
                    && main.seconds >= 10800;
            if (main == null || (anchored != hadAnchor ? anchored : r.seconds > main.seconds)) {
                main = r;
                day.provisional = !woke;
            }
        }
        for (Rest r : confirmed) if (r != main) day.episodes.add(new Episode(r));
        if (main == null) return;
        day.start = main.start;
        day.end = main.end;
        day.breakMin = (int)(day.end - day.start - (long)main.rows.size() * BIN) / 60;
        day.confidence = !day.provisional && main.stillSeconds * 2 >= main.seconds
                ? "moderate" : "limited";
        int motion = 0, historyMotion = 0;
        List<Double> pulse = new ArrayList<>(), hrv = new ArrayList<>(), resp = new ArrayList<>();
        for (Bin b : main.rows) {
            motion += b.motion;
            if (b.historyMotion) historyMotion += b.motion;
            if (!b.still()) continue;
            pulse.add(b.pulse());
            if (b.hrv != null) {
                hrv.add(b.hrv);
                // Evaluate every suitable block. The store caches estimates
                // until a late merge or backfill invalidates its source.
                Double value = respiratory.estimate(b);
                if (value != null) resp.add(value);
            }
        }
        day.restMin = main.seconds / 60;
        day.motionMin = motion / 60;
        day.historyMotionMin = historyMotion / 60;
        if (!pulse.isEmpty()) day.rhr = tenth(median(pulse));
        day.hrvWindows = hrv.size();
        if (day.hrvWindows >= 3) day.hrv = tenth(median(hrv));
        day.respWindows = resp.size();
        if (day.respWindows >= 3) day.resp = tenth(median(resp));
    }

    private void recover(Day day) {
        List<Double> rhr = new ArrayList<>(), hrv = new ArrayList<>(), resp = new ArrayList<>();
        List<Double> duration = new ArrayList<>();
        for (Day prior : days.subList(Math.max(0, days.size() - 7), days.size())) {
            if (!prior.eligible()) continue;
            rhr.add(prior.rhr); hrv.add(prior.hrv); resp.add(prior.resp);
            duration.add((double)prior.restMin);
        }
        day.baselineNights = duration.size();
        // Progress for tomorrow includes this night, but today's estimate
        // must never compare a night with itself. Drop the expiring day.
        day.nextBaselineNights = day.baselineNights + (day.eligible() ? 1 : 0);
        if (days.size() >= 7 && days.get(days.size() - 7).eligible()) {
            day.nextBaselineNights--;
        }
        if (!day.eligible() || duration.size() < 3) return;
        double change = (z(day.hrv, hrv, 8) - z(day.rhr, rhr, 4) - z(day.resp, resp, 1.5)) / 3;
        // Use prior observed rest as a personal reference. Missing recording
        // time is never treated as an exact number of hours slept.
        day.recovery = (int)Math.round(clamp(50 + 14 * change
                + 5 * z(day.restMin, duration, 60), 100));
    }

    private void stress(List<Bin> bins, long now) {
        long current = now / BIN * BIN - BIN;
        Bin latest = bins.isEmpty() ? null : bins.get(bins.size() - 1);
        List<Bin> quiet = new ArrayList<>();
        // A saved estimate may be up to a day old. Its reference must use
        // only the day before that window, never later measurements.
        for (int i = lowerBound(bins, current - 2 * 86400); i < bins.size(); i++) {
            Bin b = bins.get(i);
            if (b.t > current || !b.usable() || !b.quiet() || b.hrv == null) continue;
            quiet.add(b);
            if (b.t < current && b.t >= current - 86400) stressWindows++;
        }
        if (latest == null || latest.t != current) stressReason = "No completed window in the last 5 min.";
        else if (!latest.usable()) stressReason = latest.seconds + "/240 seconds of pulse.";
        else if (latest.motion < 60) stressReason = latest.motion + "/60 seconds of movement data.";
        else if (!latest.quiet()) stressReason = "Too much movement in the last 5 min.";
        else if (latest.hrv == null) stressReason = latest.pairs + "/" + PixelMetrics.MIN_PAIRS
                + " clean RR pairs in the last 5 min.";
        else if (stressWindows < 4) stressReason = stressWindows + "/4 earlier quiet windows in 24 h.";

        for (int i = quiet.size() - 1; i >= 4; --i) {
            Bin b = quiet.get(i);
            if (b.t + BIN < now - 86400) break;
            if (quiet.get(i - 4).t < b.t - 86400) continue;
            List<Double> hr = new ArrayList<>(), hrv = new ArrayList<>();
            for (int j = lowerBound(quiet, b.t - 86400); j < i; ++j) {
                hr.add(quiet.get(j).pulse());
                hrv.add(quiet.get(j).hrv);
            }
            double score = tenth(clamp(1 + .45 * z(b.pulse(), hr, 5) - .35 * z(b.hrv, hrv, 8), 3));
            if (b.t == current) {
                stress = score;
                stressAt = b.t + BIN;
                stressHistory = b.historyMotion;
            } else {
                lastStress = score;
                lastStressAt = b.t + BIN;
                lastStressHistory = b.historyMotion;
                break;
            }
        }
    }

    private static double square(double x) { return x*x; }
    private static double clamp(double x, double limit) { return Math.min(limit, Math.max(0, x)); }
    private static double tenth(double x) { return Math.round(x*10) / 10.0; }
    private static double median(List<Double> values) {
        Collections.sort(values);
        return (values.get((values.size()-1)/2) + values.get(values.size()/2)) / 2;
    }
    private static double z(double value, List<Double> history, double floor) {
        double base = median(history);
        List<Double> deviations = new ArrayList<>();
        for (double x : history) deviations.add(Math.abs(x - base));
        double result = (value - base) / Math.max(floor, 1.4826 * median(deviations));
        return Math.max(-3, Math.min(3, result));
    }
}
