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
    // Eight comparison dates each require seven complete earlier wake dates.
    static final int LOOKBACK_DAYS = 15;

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
        int seconds, weight, sum, motion, moving, paired, pairs, active;
        boolean historyMotion, macMotion;

        // Only supplement a missing motion window. Never overwrite usable phone
        // motion, dilute observed movement or manufacture pulse or paired waves.
        void supplement(int covered, int active) {
            if (motion >= 60 || covered < 120 || covered > BIN || active < 0 || active > covered) return;
            liveFraction = activeFraction();
            motion = covered;
            moving = active;
            historyMotion = false;
            macMotion = true;
        }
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
        private T report, lastPublished;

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

        // A refresh may be in flight when the Activity is created. Keep one
        // display-only snapshot with its original timestamp, never a sync
        // decision. No reuse across a day, clock reset or settings change.
        synchronized T saved(long now, ZoneId tz, int[] thresholds, long boundary) {
            return lastPublished != null && now >= asOf && now - asOf < 86400
                    && zone.equals(tz) && limits == thresholds && cutoff == boundary
                    && Instant.ofEpochSecond(asOf).atZone(tz).toLocalDate().equals(
                        Instant.ofEpochSecond(now).atZone(tz).toLocalDate())
                    ? lastPublished : null;
        }

        synchronized void publish(long expected, long now, ZoneId tz, int[] thresholds,
                                  long boundary, T value) {
            if (expected != generation) return;
            asOf = now;
            zone = tz;
            limits = thresholds;
            cutoff = boundary;
            report = lastPublished = value;
        }
    }

    /** One analysis worker populates these slots. Either writer can detach
     * a slot during a read. Never look it up again to publish that read. */
    static final class Derived {
        static final class Entry {
            Double rate;
            int[] limits;
            int weight, active;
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
                    b.active = slot.active;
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
                slot.active = dirty.get(i).active;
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
        int breakMin, periods;
        long start, end;
        int observedMin, dayMotionMin, motionMin, historyMotionMin, macMotionMin, baselineNights, nextBaselineNights;
        int hrvWindows, respWindows;
        // {block time, HRV, breathing or NaN} for the windows behind the night's figures.
        final List<double[]> vitals = new ArrayList<>();
        Integer restMin, rawMin, recovery;
        double[] recoveryInputs;
        Double rhr, hrv, resp, cardio;
        boolean provisional, wakeWindowClosed;
        Day(LocalDate date) { this.date = date; }
        boolean eligible() {
            return !provisional && restMin != null && restMin >= 180
                    && rhr != null && hrv != null && resp != null;
        }
        String recoveryReason() {
            if (restMin == null) return observedMin == 0 ? "No recorded pulse for this day." :
                    "No main rest detected yet. Short naps stay separate.";
            if (provisional) return wakeWindowClosed
                    ? "Insufficient evidence of waking after this rest. Saved readings can still fill gaps."
                    : "Rest end unconfirmed. Checking for sustained waking activity.";
            if (restMin < 180) return restMin + "/180 recorded minutes of overnight rest.";
            if (motionMin == 0) return "Pulse only. No movement coverage during rest.";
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
    final List<double[]> stressToday = new ArrayList<>(); // {window end, score}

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
            int seconds = 0, weight = 0, paired = 0, motion = 0;
            boolean completeWeight = true;
            for (int j = lowerBound(bins, midnight); j < bins.size(); ++j) {
                Bin b = bins.get(j);
                if (b.t >= tomorrow) break;
                seconds += b.seconds;
                motion += b.motion;
                if (b.weight < 0) completeWeight = false;
                else weight += b.weight;
                paired += b.paired;
            }
            day.observedMin = seconds / 60;
            day.dayMotionMin = motion / 60;
            if (paired > 0) day.rawMin = paired / 60;
            if (seconds >= 60 && completeWeight) day.cardio = tenth(100 * (1 - Math.exp(-weight / 7200.0)));
            candidate(day, rests, bins, midnight, tomorrow, now, respiratory);
            recover(day);
            days.add(day);
        }
        priorDays.addAll(days.subList(days.size() - 14, days.size() - 7));
        days.subList(0, days.size() - 7).clear();
        stress(bins, now, today.atStartOfDay(zone).toEpochSecond());
    }

    /** Raw clocks define rest boundaries. The user's coaching plan does not
     * constrain the search. Keep observed bins separate from elapsed time so a
     * bathroom break is never counted as rest or fed to the vital estimates. */
    private static final class Rest {
        final List<Bin> rows = new ArrayList<>();
        long start, end;
        int seconds, stillSeconds;
        int tail, periods = 1;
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
                // Excluded transport gaps still consume elapsed time.
                int lo = 0, hi = rows.size();
                while (rows.get(first).t - rows.get(lo).t > 4 * 3600) lo++;
                while (rows.get(hi-1).t - rows.get(last).t > 4 * 3600) hi--;
                if (lo > 0 || hi < rows.size()) {
                    List<Bin> retained = new ArrayList<>(rows.subList(lo, hi));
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
            // A turn isn't proof of waking. Link the flanks only when both
            // have sustained quiet coverage, even if a recent mild turn reset
            // the consecutive tail. Never credit the intervening minutes.
            if (n == 1 && raised && tail >= 6 && next.rows.size() >= 6) return true;
            if (n <= 2 && tail >= 2 && quietEdge(false) && next.quietEdge(true)) {
                boolean turn = false, measured = true;
                for (int j = 0; j < n; j++) {
                    Bin b = bins.get(i+j);
                    measured &= b.motion >= 180 && b.activeFraction() <= .60 && b.pulse() <= base + 9;
                    turn |= b.activeFraction() > .20;
                }
                if (turn && measured) return true;
            }
            if (n == 1) return false;
            // A 15 minute interruption starting off the five-minute grid
            // touches four blocks. Require two partial outer blocks whose
            // combined activity fits one typical inner block. Reject 20 min.
            boolean partial = middleMotion > 0 ? edgeMotion * (n-2) <= 1.10 * middleMotion
                    : middlePulse > 0 && edgePulse * (n-2) <= 1.10 * middlePulse;
            if (n == 4 && !partial) return false;
            int need = n == 2 || (n == 3 && partial) ? 6 : 12;
            return (tail >= need || (quietEdge(false) && rows.size() >= need)) && next.rows.size() >= need &&
                    stillSeconds >= need * 240 && next.stillSeconds >= need * 240;
        }

        private boolean quietEdge(boolean first) {
            long edge = first ? start : end;
            int quiet = 0;
            for (int i = 0; i < rows.size(); i++) {
                Bin b = rows.get(first ? i : rows.size() - 1 - i);
                if ((first ? b.t - edge : edge - b.t - BIN) >= 8 * BIN) break;
                if (b.still() && b.motion >= 180 && ++quiet == 6) return true;
            }
            return false;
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
            return transitionAt(bins, edge, after);
        }

        // A gradual wake can outlast the first six bins. Only confirm the
        // existing boundary. Every intervening bin must have measured pulse
        // and movement above the quiet band. Look for an uninterrupted
        // 20-minute active finish, stricter than the immediate movement rule.
        // Never bridge sleep, pulse-only intervals or gaps to a later workout.
        boolean gradualWake(List<Bin> bins, long now) {
            if (seconds < 10800 || stillSeconds < 7200 || now < end + 6*BIN) return false;
            int first = lowerBound(bins, end), strongRun = 0;
            for (int j = 0; j < WAKE_BINS && first+j < bins.size(); j++) {
                Bin b = bins.get(first+j);
                if (b.t != end+j*BIN || b.t+BIN > now || !b.usable() ||
                        b.motion < 180 || b.activeFraction() <= .12) return false;
                strongRun = b.activeFraction() > .35 ? strongRun + 1 : 0;
                if (j >= 5 && strongRun >= 4) return true;
            }
            return false;
        }

        boolean transitionAt(List<Bin> bins, long edge, boolean after) {
            int index = lowerBound(bins, edge);
            int awake = 0, missing = 0, movingRun = 0, strongMotion = 0, elevatedSeconds = 0;
            int lowRun = 0;
            boolean strongRise = false;
            boolean corroborated = false;
            for (int j = 0; j < 6; j++) {
                int i = after ? index + j : index - j - 1;
                if (i < 0 || i >= bins.size()) break;
                Bin b = bins.get(i);
                if (b.t != edge + (after ? j : -j-1) * BIN) break;
                if (!b.usable()) {
                    movingRun = strongMotion = 0;
                    // A partially received block can corroborate an already
                    // observed wake rise. Never treat missing pulse as waking.
                    boolean sustainedRise = after && elevatedSeconds >= 480 && b.seconds >= 150
                            && elevatedSeconds + b.seconds >= 3 * 240;
                    if (awake > 0 && (b.seconds >= 210 || sustainedRise) && b.seconds < 240 &&
                            b.pulse() <= 240 && b.pulse() >= floor + Math.max(10, floor * .15)) {
                        corroborated = true;
                        continue;
                    }
                    elevatedSeconds = 0;
                    if (++missing > 1) break;
                    continue;
                }
                // Sustained activity can mark waking before pulse rises.
                // Require 20 consecutive well-observed minutes, with strong
                // movement in at least two blocks. Isolated turns don't count.
                if (after && b.motion >= 180 && b.activeFraction() >= .20) {
                    movingRun++;
                    if (b.activeFraction() > .35) strongMotion++;
                    if (movingRun >= 4 && strongMotion >= 2) return true;
                } else {
                    movingRun = strongMotion = 0;
                }
                boolean high = b.pulse() >= floor + Math.max(10, floor * .15);
                elevatedSeconds = high ? elevatedSeconds + b.seconds : 0;
                strongRise |= high;
                if (b.pulse() >= floor + Math.max(6, floor * .10)
                        || (b.motion >= 60 && b.activeFraction() > .35)) {
                    awake++;
                    lowRun = 0;
                } else if (b.motion < 60 && awake < 3 &&
                        !(after && j == 0 && b.pulse() >= floor + 3)) {
                    if (!strongRise || ++lowRun >= 2) return false;
                }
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
        // A single mild turn can remain in the same pulse band as the
        // still blocks around it. Do not extend this allowance to sustained
        // movement, patchy coverage or a rise above both flanks.
        Bin turn = bins.get(i);
        boolean isolated = turn.usable() && turn.motion >= 180 && turn.activeFraction() <= .20 &&
                run.rows.get(size-1).motion >= 180 && run.rows.get(size-2).motion >= 180 &&
                i+2 < bins.size() && bins.get(i+1).still() && bins.get(i+1).usable() &&
                bins.get(i+1).motion >= 180 && bins.get(i+2).motion >= 180 &&
                turn.pulse() <= Math.max(run.rows.get(size-1).pulse(), bins.get(i+1).pulse()) + 5;
        int ceiling = Math.min(90, floor + (isolated ? 9 : 5));
        for (int j = 0; j <= 2 && i+j < bins.size(); j++) {
            Bin b = bins.get(i+j);
            if (b.t != start + j*BIN || b.seconds < 180 || b.seconds > BIN ||
                    b.motion < 120 || b.activeFraction() > .35 || b.pulse() < 30 ||
                    b.pulse() > ceiling) return 0;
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

    // A brief transport loss during a pulse-only tail needs evidence on
    // BOTH edges. Never bridge a missing whole block in motion-supported
    // rest, a completely silent edge, or an interruption containing activity.
    private static int resumedTail(Rest run, List<Bin> bins, int i, int floor) {
        int size = run.rows.size();
        if (run.stillSeconds < 180*60 || run.tail < 3 || bins.get(i).motion >= 60) return 0;
        double base = 0;
        for (int j = size-3; j < size; j++) {
            Bin b = run.rows.get(j);
            if (b.motion >= 60 || !b.usable()) return 0;
            base += b.pulse()/3;
        }
        double ceiling = Math.min(90, Math.min(floor + 9, base + 6));
        int j = i, observed = 0;
        while (j < bins.size() && !bins.get(j).usable()) {
            Bin b = bins.get(j++);
            if (b.t >= run.end + 4*BIN || b.seconds < 90 || b.seconds >= 240 ||
                    b.motion >= 60 || b.activeFraction() > .12 ||
                    b.pulse() < 30 || b.pulse() > ceiling) return 0;
            observed += b.seconds;
        }
        if (j-i < 2 || j+2 >= bins.size() || bins.get(j).t != bins.get(j-1).t + BIN) return 0;
        if (bins.get(j).t - run.end - observed > 960) return 0;
        for (int k = j; k < j+3; k++) {
            Bin b = bins.get(k);
            if (!b.usable() || b.motion >= 60 || b.activeFraction() > .12 || b.t != bins.get(j).t + (k-j)*BIN ||
                    b.pulse() > ceiling) return 0;
        }
        return j-i;
    }

    // Two substantial anchors can be separated by several short stretches
    // that are too small to qualify alone. Require a fully observed bridge,
    // with regular quiet readings. Never count turns or active minutes.
    private static boolean fragmentedBridge(Rest left, Rest right, List<Bin> bins) {
        long gap = right.start - left.end;
        if (gap <= 4*BIN || gap > 2*3600 || left.stillSeconds < 2*3600 ||
                right.stillSeconds < 40*60 || Math.abs(left.floor-right.floor) > 8) return false;
        int i = lowerBound(bins, left.end);
        double ceiling = Math.min(90, Math.max(left.floor, right.floor) + 8);
        int interruptions = 0, turns = 0;
        List<Bin> quiet = new ArrayList<>();
        for (long t = left.end; t < right.start; t += BIN) {
            Bin b = bins.get(i++);
            if (b.t != t || !b.usable() || b.motion < 180) return false;
            if (b.activeFraction() > .35 || b.pulse() > ceiling) {
                if (++interruptions > 3) return false;
            }
            if (b.still() && b.pulse() <= ceiling) {
                quiet.add(b);
                turns = 0;
            } else if (++turns > 6) return false;
        }
        if (quiet.size()*4L*BIN < gap || (interruptions > 0 && right.stillSeconds < 3600))
            return false;
        for (Bin b : quiet) left.add(b);
        return true;
    }

    // A long, measured rest may start above the rolling low-pulse band.
    // Require sustained stillness, an observed drop at onset and subsequent
    // lower pulse. Stop before an active period or an independent earlier rest.
    private static void settling(Rest rest, List<Bin> bins, long limit) {
        if (rest.stillSeconds < 3*3600 || !rest.rows.get(0).still()) return;
        int start = lowerBound(bins, rest.start), best = start, still = 0, turns = 0;
        double ceiling = Math.min(90, rest.floor + Math.max(12, .20 * rest.floor));
        for (int i = start-1; i >= 2 && start-i <= 36; i--) {
            Bin b = bins.get(i);
            if (b.t < limit || b.t + BIN != bins.get(i+1).t || !b.usable() ||
                    b.motion < 180 || b.activeFraction() > .35 || b.pulse() > ceiling) break;
            if (!b.still()) {
                if (++turns > 2 || b.pulse() > Math.max(bins.get(i-1).pulse(), bins.get(i+1).pulse())+5)
                    break;
                continue;
            }
            turns = 0;
            still++;
            Bin next = bins.get(i+1);
            if (still < 2 || still*4 < 3*(start-i) || !next.still() ||
                    Math.max(b.pulse(), next.pulse()) > rest.floor+9) continue;
            // A gradual transition can include a last quiet turn. Look for
            // joint evidence within the preceding 20 observed minutes.
            int active = 0;
            double raised = (b.pulse()+next.pulse())/2 + 3;
            for (int j = 1; j <= 4 && i >= j; j++) {
                Bin prior = bins.get(i-j);
                if (prior.t != b.t-j*BIN || !prior.usable() || prior.motion < 180) break;
                if (prior.activeFraction() > .12 && prior.pulse() >= raised) active++;
            }
            if (active >= 2) best = i;
        }
        if (best == start) return;
        Rest head = new Rest();
        for (int i = best; i < start; i++) if (bins.get(i).still()) head.add(bins.get(i));
        rest.rows.addAll(0, head.rows);
        rest.start = head.start;
        rest.seconds += head.seconds;
        rest.stillSeconds += head.stillSeconds;
    }

    // The first pass may reach a transport hole before a bathroom break
    // has been joined. Retry once with the full anchor, keeping the same
    // evidence and elapsed-time limits. Require subsequent observed waking.
    private static void resumeAfterJoin(Rest rest, List<Bin> bins, long limit) {
        int i = lowerBound(bins, rest.end);
        if (i >= bins.size() || bins.get(i).t != rest.end || bins.get(i).usable()) return;
        int skip = resumedTail(rest, bins, i, (int)rest.floor);
        if (skip == 0) return;
        int last = rest.rows.size()-1;
        while (last >= 0 && !rest.rows.get(last).still()) last--;
        if (last < 0) return;
        long max = Math.min(limit, rest.rows.get(last).t + 4*3600 + BIN);
        int start = i+skip;
        for (i = start; i < bins.size(); i++) {
            Bin b = bins.get(i);
            if (b.t > max || b.t != bins.get(i-1).t+BIN || !b.usable()) return;
            if (b.motion >= 60 || b.pulse() >= rest.floor + Math.max(6,rest.floor*.10)) {
                if (i-start >= 3 && rest.transitionAt(bins,b.t,true)) {
                    rest.tail = 0;
                    for (int j = start; j < i; j++) rest.add(bins.get(j));
                }
                return;
            }
            if (b.activeFraction() > .12) return;
        }
    }

    // Seek a corroborated wake after a restless tail. Additional movement
    // windows are gaps, and only fully observed low still bins earn credit.
    private static boolean sustainedWake(Rest rest, List<Bin> bins, int i) {
        if (rest.stillSeconds < 3*3600 || i+3 >= bins.size()) return false;
        for (int j = 1; j <= 3; j++) {
            Bin b = bins.get(i+j);
            if (b.t != bins.get(i).t+j*BIN || !b.usable() || b.motion < 180
                    || b.activeFraction() < .5 || b.pulse() < rest.floor+10) return false;
        }
        return true;
    }

    private static void waking(Rest rest, List<Bin> bins, long limit) {
        if (rest.stillSeconds < 2*3600 || !rest.rows.get(rest.rows.size()-1).still()) return;
        List<Bin> quiet = new ArrayList<>();
        long t = rest.end;
        int turns = 0;
        for (int i = lowerBound(bins,t); i < bins.size() && t <= rest.end+5400 && t < limit; i++, t+=BIN) {
            Bin b = bins.get(i);
            if (b.t != t || !b.usable() || b.motion < 180) return;
            boolean turn = b.activeFraction() < .50 && i+1 < bins.size() &&
                    bins.get(i+1).still() && bins.get(i+1).pulse() <= rest.floor+6;
            if ((b.activeFraction() > .35 && !turn) || b.pulse() > rest.floor + 9) {
                if (b.activeFraction() > .35 && rest.transitionAt(bins,t,true)) {
                    if (quiet.isEmpty()) return;
                    // One measured still window among up to five can bridge a
                    // restless tail only with another 15 min of strong wake evidence.
                    if (quiet.size()*4L*BIN < t-rest.end && (t-rest.end > 5L*BIN
                            || !sustainedWake(rest, bins, i))) return;
                    for (Bin q : quiet) rest.add(q);
                    rest.end = t;
                    return;
                }
                return;
            }
            if (b.still()) {
                quiet.add(b);
                turns = 0;
            } else if (++turns > 3) return;
        }
    }

    // A restless night can have several well-observed rests, each too short
    // to qualify alone. Do not treat the intervening minutes as quiet rest.
    // Require uninterrupted observation throughout, low pulse, recurring
    // stillness, independent flanks and a corroborated final wake.
    private static Rest interruptedNight(List<Rest> rests, int first, int last, List<Bin> bins) {
        Rest a = rests.get(first), c = rests.get(last);
        long span = c.end-a.start;
        if (span < 5*3600 || span > 12*3600 || !c.transition(bins,true)) return null;
        int still = 0;
        for (int j=first; j<=last; j++) {
            Rest r = rests.get(j);
            if (r.stillSeconds < 3600 || r.seconds >= 3*3600 || r.seconds != r.stillSeconds
                    || Math.abs(r.floor-a.floor)>6) return null;
            still += r.stillSeconds;
        }
        if (still*3L < 2*span) return null;
        // Inspect even the uncredited bins inside a period. A radio gap or
        // sustained wake cannot be hidden by high aggregate coverage.
        int pos=lowerBound(bins,a.start), active=0, vigorous=0;
        for (long t=a.start; t<c.end; t+=BIN) {
            if (pos>=bins.size()) return null;
            Bin row=bins.get(pos++);
            if (row.t!=t || !row.usable() || row.motion<60) return null;
            if (row.activeFraction()>=.20) {
                active++;
                if (row.activeFraction()>.35) vigorous++;
                if (active>=4 && vigorous>=2) return null;
            } else active=vigorous=0;
        }
        for (int j=first; j<last; j++) {
            Rest left=rests.get(j), right=rests.get(j+1);
            long gap=right.start-left.end;
            if (gap<=0 || gap>90*60) return null;
            double ceiling=Math.min(90, Math.max(left.floor,right.floor)+8);
            int i=lowerBound(bins,left.end), strong=0, quiet=0, turns=0;
            for (long t=left.end; t<right.start; t+=BIN) {
                if (i>=bins.size()) return null;
                Bin row=bins.get(i++);
                if (row.t!=t || !row.usable() || row.motion<180 || row.pulse()>ceiling) return null;
                strong = row.activeFraction()>.35 ? strong+1 : 0;
                if (strong>=3) return null;
                if (row.still()) { quiet++; turns=0; }
                else if (++turns>6) return null;
            }
            if (quiet*4L*BIN<gap) return null;
        }
        Rest whole = new Rest();
        for (int j=first; j<=last; j++) for (Bin row : rests.get(j).rows) whole.add(row);
        whole.finish();
        if (!whole.transition(bins,true)) return null;
        whole.periods=last-first+1;
        return whole;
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
            // A single still block just beyond the rolling pulse band can
            // fragment a gradual descent. Exclude it and require adjacent
            // measured stillness within the normal band on both sides.
            if (!low && still && b.usable() && b.motion >= 180 && b.pulse() <= Math.min(90, floor + 10)
                    && run != null && run.end == b.t && run.tail >= 1 && i + 1 < bins.size()) {
                Bin prior = bins.get(i - 1), next = bins.get(i + 1);
                if (prior.still() && prior.motion >= 180 && next.t == b.t + BIN && next.usable()
                        && next.still() && next.motion >= 180 && next.pulse() <= Math.min(90, floor + 9)
                        && b.pulse() <= Math.min(prior.pulse(), next.pulse()) + 3
                        && 4L*(run.rows.size()+1) >= 3L*((next.t-run.start)/BIN+1)) {
                    run.tail = 0;
                    run.add(next);
                    i++;
                    continue;
                }
            }
            // At a motion stream shutdown the partial handoff block has
            // pulse but often no usable motion. Require two complete quiet
            // pulse blocks after it. Exclude the partial block entirely.
            if (!low && b.motion < 60 && b.seconds >= 150 && b.seconds < 240 &&
                    b.pulse() >= 30 && b.pulse() <= Math.min(90, floor+5) && run != null &&
                    run.end == b.t && run.quietEdge(false) && i+2 < bins.size()) {
                Bin a = bins.get(i+1), c = bins.get(i+2);
                if (a.t == b.t+BIN && c.t == b.t+2*BIN && a.usable() && c.usable()
                        && a.motion < 60 && c.motion < 60 && Math.max(a.pulse(), c.pulse()) <= Math.min(90, floor+5)) {
                    run.tail = 0;
                    run.add(a);
                    i++;
                    continue;
                }
            }
            // A single mild pulse rise when motion stops is not sustained
            // waking. Require observed low pulse immediately on both sides.
            if (!low && b.usable() && b.motion < 60 && b.pulse() <= Math.min(90, floor + 9)
                    && run != null && run.end == b.t && i + 1 < bins.size()) {
                Bin next = bins.get(i + 1);
                low = bins.get(i - 1).pulse() <= floor + 5 && next.t == b.t + BIN
                        && next.usable() && next.pulse() <= floor + 5;
            }
            int skip = 0;
            if (!low && run != null && run.end == b.t) {
                skip = b.usable() || b.motion >= 60 ? quietBridge(run, bins, i, floor)
                        : resumedTail(run, bins, i, floor);
            }
            if (skip > 0) {
                // Excluded blocks never enter the duration or vital windows.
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
        // Short turns on the right can supply the missing support for a
        // longer interruption on the left. Recheck after consolidation.
        List<Rest> joined = new ArrayList<>();
        for (Rest r : rests) {
            Rest left = joined.isEmpty() ? null : joined.get(joined.size()-1);
            if (r.seconds < 30 * 60) appendShort(left, r, bins);
            else if (left != null && (left.joins(r, bins) || fragmentedBridge(left, r, bins))) left.join(r);
            else joined.add(r);
        }
        for (int i = 0; i < joined.size(); i++) {
            Rest r = joined.get(i);
            Rest prior = i == 0 ? null : joined.get(i-1);
            boolean fragment = prior != null && prior.seconds < 3600 && !prior.transition(bins,true);
            Rest next = i+1 == joined.size() ? null : joined.get(i+1);
            long limit = next == null ? Long.MAX_VALUE : next.start;
            // Recompute the pulse reference across the entire joined rest.
            // The final fragment alone may lie above or below the normal band.
            r.finish();
            // A long pulse-only tail can already be listed as a separate
            // fragment. Absorb it only when its observed wake is confirmed.
            resumeAfterJoin(r, bins, next != null && next.stillSeconds == 0 ? next.end : limit);
            if (next != null && r.end >= next.end) joined.remove(i+1);
            int previous = fragment ? i-2 : i-1;
            settling(r, bins, previous >= 0 ? joined.get(previous).end : 0);
            if (fragment && r.start < prior.end) {
                joined.remove(i-1);
                i--;
            }
            waking(r, bins, limit);
        }
        // Require at least three independent anchors, prefer the longest
        // supported sequence, and never replace an already qualifying rest.
        for (int i=0; i+2<joined.size(); i++) {
            int end=i+2;
            while (end+1<joined.size() && joined.get(end+1).end-joined.get(i).start<=12*3600) end++;
            for (int j=end; j>=i+2; --j) {
                Rest night = interruptedNight(joined,i,j,bins);
                if (night==null) continue;
                joined.set(i,night);
                joined.subList(i+1,j+1).clear();
                break;
            }
        }
        return joined;
    }

    private static void appendRest(List<Rest> rests, Rest run, List<Bin> bins) {
        if (run.seconds < 15 * 60) return;
        run.finish();
        Rest previous = rests.isEmpty() ? null : rests.get(rests.size() - 1);
        if (previous != null && previous.seconds >= 30*60 && run.seconds >= 30*60
                && run.start - previous.end == BIN && previous.joins(run, bins)) previous.join(run);
        else rests.add(run);
    }

    private static void appendShort(Rest previous, Rest run, List<Bin> bins) {
        // A short final quiet stretch can mark the last observed rest
        // after a turn. Require subsequent waking, not just lost signal.
        if (previous != null && previous.stillSeconds >= 3*3600 &&
                run.stillSeconds == run.seconds && run.start - previous.end == 2*BIN &&
                previous.quietEdge(false) && run.transition(bins, true) &&
                Math.abs(previous.floor-run.floor) <= 8) {
            int i = lowerBound(bins, previous.end);
            for (int j = 0; j < 2; j++) {
                Bin b = bins.get(i+j);
                if (b.t != previous.end+j*BIN || !b.usable() || b.motion < 180 ||
                        b.activeFraction() > .35 || b.pulse() > previous.floor+6) return;
            }
            previous.join(run);
        }
    }

    // A return to bed can follow sustained activity at a relatively low
    // pulse. Require three consecutive active blocks with a pulse contrast
    // on that side. A turn, missing data or quiet sitting cannot supply it.
    private static boolean activeFlank(Rest r, List<Bin> bins, boolean after) {
        long edge = after ? r.end : r.start;
        int index = lowerBound(bins, edge);
        int active = 0, strong = 0, elevated = 0;
        for (int j = 0; j < 6; ++j) {
            int offset = after ? j : -j - 1;
            if (index + offset < 0 || index + offset >= bins.size()) break;
            Bin b = bins.get(index + offset);
            if (b.t != edge + offset * BIN || !b.usable() || b.motion < 180) break;
            if (b.activeFraction() < .20) {
                active = strong = elevated = 0;
                continue;
            }
            ++active;
            if (b.activeFraction() > .35) ++strong;
            if (b.pulse() >= r.floor + Math.max(4, .06 * r.floor)) ++elevated;
            if (active >= 3 && strong >= 2 && elevated >= 2) return true;
        }
        return false;
    }

    // Only reconsider secondary intervals. Never change which rest provides
    // the baseline, and keep the original transition on at least one side.
    private static boolean secondaryRest(Rest r, List<Bin> bins, long now) {
        if (now < r.end + 1800 || r.seconds < 1800 || r.stillSeconds != r.seconds
                || 5L * r.seconds < 4L * (r.end - r.start)) return false;
        for (Bin b : r.rows) if (b.motion < 180) return false;
        return (r.transition(bins, true) && activeFlank(r, bins, false))
                || (r.transition(bins, false) && activeFlank(r, bins, true));
    }

    private static final int WAKE_BINS = 90 * 60 / BIN;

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
            if (bounded || secondaryRest(r, bins, now)) confirmed.add(r);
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
        // Keep this fallback out of segmentation, nap selection and vitals.
        if (day.provisional && main.gradualWake(bins, now)) day.provisional = false;
        day.wakeWindowClosed = now >= main.end + WAKE_BINS*BIN;
        day.periods = main.periods;
        day.start = main.start;
        day.end = main.end;
        day.confidence = !day.provisional && main.stillSeconds * 2 >= main.seconds
                ? "moderate" : "limited";
        int motion = 0, historyMotion = 0, macMotion = 0;
        List<Double> pulse = new ArrayList<>(), hrv = new ArrayList<>(), resp = new ArrayList<>();
        for (Bin b : main.rows) {
            motion += b.motion;
            if (b.historyMotion) historyMotion += b.motion;
            if (b.macMotion) macMotion += b.motion;
            if (!b.still()) continue;
            pulse.add(b.pulse());
            if (b.hrv != null) {
                hrv.add(b.hrv);
                // Evaluate every suitable block. The store caches estimates
                // until a late merge or backfill invalidates its source.
                Double value = respiratory.estimate(b);
                if (value != null) resp.add(value);
                day.vitals.add(new double[]{b.t, b.hrv, value == null ? Double.NaN : value});
            }
        }
        day.restMin = main.seconds / 60;
        // Include uncovered seconds inside otherwise usable blocks so that
        // quiet + active/unobserved minutes always matches the shown span.
        day.breakMin = (int)((day.end - day.start) / 60) - day.restMin;
        day.motionMin = motion / 60;
        day.historyMotionMin = historyMotion / 60;
        day.macMotionMin = macMotion / 60;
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
        // Use the very same inputs for the phone score and its paired audit.
        // Entries are normalized changes followed by native-unit deltas.
        double[] x = day.recoveryInputs = new double[]{
                z(day.hrv,hrv,8), z(day.rhr,rhr,4), z(day.resp,resp,1.5), z(day.restMin,duration,60),
                day.hrv-median(hrv), day.rhr-median(rhr), day.resp-median(resp), day.restMin-median(duration)};
        double change = (x[0] - x[1] - x[2]) / 3;
        // Use prior observed rest as a personal reference. Missing recording
        // time is never treated as an exact number of hours slept.
        day.recovery = (int)Math.round(clamp(50 + 14 * change
                + 5 * x[3], 100));
    }

    private void stress(List<Bin> bins, long now, long midnight) {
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
            boolean recent = b.t + BIN >= now - 86400;
            // Past the last estimate, continue only to list today's windows.
            if (b.t < midnight && (!recent || lastStress != null)) break;
            if (quiet.get(i - 4).t < b.t - 86400) continue;
            List<Double> hr = new ArrayList<>(), hrv = new ArrayList<>();
            for (int j = lowerBound(quiet, b.t - 86400); j < i; ++j) {
                hr.add(quiet.get(j).pulse());
                hrv.add(quiet.get(j).hrv);
            }
            double score = tenth(clamp(1 + .45 * z(b.pulse(), hr, 5) - .35 * z(b.hrv, hrv, 8), 3));
            if (b.t >= midnight) stressToday.add(0, new double[]{b.t + BIN, score});
            if (b.t == current) {
                stress = score;
                stressAt = b.t + BIN;
                stressHistory = b.historyMotion;
            } else if (lastStress == null && recent) {
                lastStress = score;
                lastStressAt = b.t + BIN;
                lastStressHistory = b.historyMotion;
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
