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
    // Eight comparison dates each compare with up to 21 earlier wake dates.
    // Beat intervals stay on the phone for 30 days, so a longer reference
    // would change saved scores as those intervals expire.
    static final int BASELINE_DAYS = 21, LOOKBACK_DAYS = BASELINE_DAYS + 8;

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
        SleepModel.Block block() {
            return new SleepModel.Block(t, seconds, seconds == 0 ? -1 : (20 * sum + seconds) / (2 * seconds),
                    motion < SleepModel.MOTION_SECONDS ? -1 : (int)Math.floor(activeFraction() * 1000 + .5));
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

        /** Whether this accepted frame is motion, and the strap's clock for it. */
        boolean motion(byte[] raw) { return raw.length == 1928 && raw[4] == 43 && raw[5] == 10 && motionClock > 0; }
        long clock() { return motionClock; }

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

    /** Another sleep on the same wake date. */
    static final class Episode {
        final long start, end;
        final int restMin;
        final String kind;
        final boolean marked;
        Episode(SleepModel.Sleep sleep) {
            start = sleep.start;
            end = sleep.end;
            restMin = sleep.seconds / 60;
            kind = restMin < 180 ? "nap" : "rest";
            marked = sleep.marked;
        }
    }

    static final class Day {
        final LocalDate date;
        // Naps count. Unsure ones wait for the owner's answer.
        final List<Episode> episodes = new ArrayList<>(), unsure = new ArrayList<>();
        final List<long[]> wakes = new ArrayList<>();
        final List<long[]> recoverySteps = new ArrayList<>(); // {when, minutes asleep so far, score}
        String confidence;
        int breakMin, periods, awakeMin;
        boolean marked;
        long start, end;
        int observedMin, dayMotionMin, motionMin, historyMotionMin, macMotionMin, baselineNights, nextBaselineNights;
        int hrvWindows, respWindows;
        // {block time, HRV, breathing or NaN} for the windows behind the night's figures.
        final List<double[]> vitals = new ArrayList<>();
        Integer restMin, totalMin, rawMin, recovery;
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
                    "No main sleep found for this day.";
            if (provisional) return wakeWindowClosed
                    ? "No readings after this sleep yet, so its end is not confirmed."
                    : "Still asleep, or awake for less than 30 minutes.";
            if (restMin < 180) return restMin + "/180 recorded minutes of main sleep.";
            if (motionMin == 0) return "Pulse only. No movement coverage during sleep.";
            if (hrv == null) return hrvWindows + "/3 overnight HRV windows with quiet movement data.";
            if (resp == null) return respWindows + "/3 stable overnight breathing estimates.";
            if (baselineNights < 3) {
                if (nextBaselineNights >= 3) return "3 of 3 nights collected. "
                        + "A score can appear after the next qualifying night.";
                return nextBaselineNights + " of 3 nights collected. "
                        + "Scoring needs three earlier qualifying nights within " + BASELINE_DAYS + " days.";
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
        this(bins, zone, now, Collections.emptyList(), respiratory);
    }

    PixelWellness(List<Bin> bins, ZoneId zone, long now, List<SleepModel.Mark> marks,
                  Respiratory respiratory) {
        LocalDate today = Instant.ofEpochSecond(now).atZone(zone).toLocalDate();
        List<SleepModel.Block> blocks = new ArrayList<>(bins.size());
        for (Bin b : bins) blocks.add(b.block());
        List<SleepModel.Sleep> sleeps = SleepModel.sleeps(blocks, now, marks);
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
            sleep(day, new SleepModel.Day(sleeps, midnight, tomorrow,
                    day.date.atTime(6, 0).atZone(zone).toEpochSecond()), bins, now, respiratory);
            recover(day);
            days.add(day);
        }
        priorDays.addAll(days.subList(0, days.size() - 7));
        days.subList(0, days.size() - 7).clear();
        stress(bins, now, today.atStartOfDay(zone).toEpochSecond());
    }

    private static final int WAKE_BINS = 90 * 60 / BIN;

    private static void sleep(Day day, SleepModel.Day found, List<Bin> bins, long now,
                              Respiratory respiratory) {
        for (SleepModel.Sleep s : found.naps) day.episodes.add(new Episode(s));
        for (SleepModel.Sleep s : found.unsure) day.unsure.add(new Episode(s));
        int extra = 0;
        for (Episode e : day.episodes) extra += e.restMin;
        if (extra > 0) day.totalMin = extra;
        SleepModel.Sleep main = found.main;
        if (main == null) return;
        day.provisional = !main.ended;
        day.wakeWindowClosed = now >= main.end + WAKE_BINS * BIN;
        day.periods = 1;
        day.start = main.start;
        day.end = main.end;
        day.marked = main.marked;
        day.wakes.addAll(main.wakes);
        for (long[] w : main.wakes) day.awakeMin += (int)((w[1] - w[0]) / 60);
        day.confidence = !day.provisional && 2 * main.measured >= main.seconds ? "moderate" : "limited";
        int motion = 0, historyMotion = 0, macMotion = 0;
        List<Double> pulse = new ArrayList<>(), hrv = new ArrayList<>(), resp = new ArrayList<>();
        int at = 0;
        for (int i = lowerBound(bins, main.start); i < bins.size() && at < main.blocks.size(); i++) {
            Bin b = bins.get(i);
            while (at < main.blocks.size() && main.blocks.get(at) < b.t) at++;
            if (at == main.blocks.size() || main.blocks.get(at) != b.t) continue;
            motion += b.motion;
            if (b.historyMotion) historyMotion += b.motion;
            if (b.macMotion) macMotion += b.motion;
            if (!b.usable() || !b.still()) continue;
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
        day.totalMin = day.restMin + extra;
        // Includes the unrecorded part of a block, so that sleep and the rest
        // of the interval always match the shown span.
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
        for (Day prior : days.subList(Math.max(0, days.size() - BASELINE_DAYS), days.size())) {
            if (!prior.eligible()) continue;
            rhr.add(prior.rhr); hrv.add(prior.hrv); resp.add(prior.resp);
            duration.add((double)prior.totalMin);
        }
        day.baselineNights = duration.size();
        // Progress for tomorrow includes this night, but today's estimate
        // must never compare a night with itself. Drop the expiring day.
        day.nextBaselineNights = day.baselineNights + (day.eligible() ? 1 : 0);
        if (days.size() >= BASELINE_DAYS && days.get(days.size() - BASELINE_DAYS).eligible()) {
            day.nextBaselineNights--;
        }
        if (!day.eligible() || duration.size() < 3) return;
        // Use the very same inputs for the phone score and its paired audit.
        // Entries are normalized changes followed by native-unit deltas.
        double[] x = day.recoveryInputs = new double[]{
                z(day.hrv,hrv,8), z(day.rhr,rhr,4), z(day.resp,resp,1.5), z(day.totalMin,duration,60),
                day.hrv-median(hrv), day.rhr-median(rhr), day.resp-median(resp), day.totalMin-median(duration)};
        double change = (x[0] - x[1] - x[2]) / 3;
        // Sleep over the whole day, so a nap raises it. Missing recording time
        // is never treated as an exact number of hours slept.
        day.recovery = score(change, x[3]);
        // The same score after the night and after each later nap.
        int total = day.restMin;
        for (Episode e : day.episodes) if (e.end <= day.end) total += e.restMin;
        day.recoverySteps.add(new long[]{day.end, total, score(change, z(total, duration, 60))});
        for (Episode e : day.episodes) {
            if (e.end <= day.end) continue;
            total += e.restMin;
            day.recoverySteps.add(new long[]{e.end, total, score(change, z(total, duration, 60))});
        }
    }

    private static int score(double change, double sleep) {
        return (int)Math.round(clamp(50 + 14 * change + 5 * sleep, 100));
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
