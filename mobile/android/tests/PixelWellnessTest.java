package local.straplab.phone;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.time.LocalDate;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.List;

/** Synthetic fixtures only. Does not read the app journal or need an Android SDK. */
public final class PixelWellnessTest {
    private static final ZoneId BERLIN = ZoneId.of("Europe/Berlin");
    private static final LocalDate DATE = LocalDate.of(2026, 12, 13);

    private static void check(boolean ok, String label) {
        if (!ok) throw new AssertionError(label);
    }

    private static byte[] frame(int sec, int tick, boolean motion, int x) {
        ByteBuffer b = ByteBuffer.allocate(motion ? 1928 : 1932).order(ByteOrder.LITTLE_ENDIAN);
        b.put(4, (byte)43).put(5, (byte)(motion ? 10 : 11)).putInt(11, sec).putShort(15, (short)tick);
        if (motion) {
            for (int i = 0; i < 100; ++i) b.putShort(89 + i*2, (short)x);
        } else {
            b.put(18, (byte)50).put(19, (byte)4).put(1293, (byte)50)
                    .put(1294, (byte)2).put(1295, (byte)200);
        }
        return b.array();
    }

    private static void coverage() {
        PixelWellness.Waves w = new PixelWellness.Waves();
        w.accept(100, new byte[4]);
        w.accept(100, frame(100, 1, true, 4096));
        w.accept(100, frame(100, 2, false, 0));  // same second, different sub-tick
        w.accept(101, frame(101, 2, false, 0));  // reversed order
        w.accept(101, frame(101, 2, true, 4096));
        w.accept(101, frame(101, 2, true, 4096)); // duplicate
        w.accept(102, frame(102, 3, true, 4200));
        w.accept(102, frame(102, 3, false, 0));
        w.accept(104, frame(104, 7, true, -4096)); // gap
        byte[] optical = frame(104, 7, false, 0);
        optical[1293] = 0;
        w.accept(104, optical);
        PixelWellness.Bin b = w.accept(300, frame(300, 9, true, 4096));
        check(b.t == 0 && b.paired == 2 && b.moving == 1 && b.motion == 2, "matched clocks");
        check(w.take().motion == 0, "time gap breaks movement");
        w.accept(300, frame(300, 9, false, 0));
        check(w.take().paired == 1, "cache flush between matching frames");
    }

    private static void checkpoints() {
        PixelWellness.Waves w = new PixelWellness.Waves();
        int motion = 0, paired = 0;
        for (int i = 0; i < 300; i++) {
            w.accept(i, frame(1000+i, 1, true, 4096));
            w.accept(i, frame(1000+i, 1, false, 0));
            check(w.armCheckpoint() == (i % 60 == 0), "continuous samples cannot postpone timer");
            if (i % 60 == 59) {
                PixelWellness.Bin b = w.checkpoint();
                check(b.t == 0 && b.paired == 60, "partial checkpoint");
                paired += b.paired;
                motion += b.motion;
            }
        }
        check(paired == 300 && motion == 299, "preserve motion continuity across checkpoints");
        check(!w.armCheckpoint(), "idle after checkpoint");
        w.accept(599, frame(1600, 1, true, 4096));
        w.accept(599, frame(1600, 1, false, 0));
        check(w.armCheckpoint(), "late timer");
        check(w.accept(600, frame(1601, 1, true, 4096)).paired == 1, "rollover saves prior block");
        check(!w.armCheckpoint() && w.checkpoint().motion == 1, "reuse outstanding checkpoint");
    }

    private static void rotation() {
        PixelWellness.Waves waves = new PixelWellness.Waves();
        for (int i = 0; i <= 120; i++) {
            byte[] raw = frame(1000+i, 0, true, 4096);
            ByteBuffer data = ByteBuffer.wrap(raw).order(ByteOrder.LITTLE_ENDIAN);
            // Same mean acceleration and gyro on every frame. Opposite
            // signed turns must survive cancellation on each gyro axis.
            int amount = i <= 90 ? 100 : 80;
            for (int j = 0; j < 100; j++) {
                data.putShort(692 + (i % 3)*200 + 2*j, (short)(j % 2 == 0 ? amount : -amount));
            }
            waves.accept(i, raw);
        }
        PixelWellness.Bin b = waves.take();
        check(b.motion == 120 && b.moving == 90 && !b.still(), "gyro RMS cutoff and axes");
        b.preferHistoryMotion(300, 0);
        check(b.historyMotion && !b.still(), "quiet history must not erase known rotation");
    }

    private static byte[] gravity(int kind, double x, boolean contact) {
        ByteBuffer data = ByteBuffer.allocate(kind == 24 ? 104 : 84).order(ByteOrder.LITTLE_ENDIAN);
        data.put(4, (byte)47).put(5, (byte)kind);
        if (kind == 24) data.putFloat(40, (float)x).put(55, (byte)(contact ? 1 : 0));
        else data.putShort(73, (short)(x * 16384));
        return data.array();
    }

    private static void historyMotion() {
        PixelWellness.HistoryMotion history = new PixelWellness.HistoryMotion();
        for (int i = 0; i < 61; ++i) history.accept(300 + i, gravity(24, 1, true));
        history.accept(361, gravity(24, .8, true));
        history.accept(362, gravity(24, 1, false));
        history.accept(363, gravity(24, 1, true));
        history.accept(365, gravity(24, 1, true));
        history.accept(366, gravity(24, Double.NaN, true));
        history.accept(367, gravity(24, 0, true));
        history.accept(368, gravity(24, 0, true));
        history.accept(367, gravity(25, 1, true));
        history.accept(368, gravity(25, .6, true));
        history.accept(369, gravity(25, .7, true));
        byte[] marks = history.blocks().get(300L);
        PixelWellness.Bin b = PixelWellness.HistoryMotion.combine(300, marks, null);
        check(b.motion == 62 && b.moving == 2 && b.quiet(), "history contact, consecutive vectors only");
        b = PixelWellness.HistoryMotion.combine(300, history.blocks().get(300L), marks);
        check(b.motion == 62 && b.moving == 2, "repeat batch has no additional weight");
        PixelWellness.Bin live = bin(300, 70);
        live.preferHistoryMotion(b.motion, b.moving);
        check(live.motion == 270 && !live.historyMotion, "stronger live coverage wins");
        live.motion = 10;
        live.preferHistoryMotion(b.motion, b.moving);
        check(live.motion == 62 && live.historyMotion && live.paired == 240,
                "prefer history without claiming extra live seconds");
    }

    private static void freshness() {
        PixelWellness.Summary<String> summary = new PixelWellness.Summary<>();
        int[] limits = {90, 110, 130, 150, 170};
        long start = 600, epoch = summary.generation(), pulse = summary.pulseGeneration();
        summary.publish(epoch, start, BERLIN, limits, 1, "original");
        check("original".equals(summary.current(start+59, BERLIN, limits, 1)), "recent report");
        check(summary.current(start+60, BERLIN, limits, 1) == null, "must recompute, no restamping");
        check(summary.current(start-1, BERLIN, limits, 1) == null, "clock moved back");
        check(summary.current(start, BERLIN, limits, 2) == null, "new cutoff");
        check(summary.current(start, ZoneId.of("Asia/Kolkata"), limits, 1) == null, "zone changed");
        check(summary.current(start, BERLIN, limits.clone(), 1) == null, "new thresholds");
        summary.publish(epoch, 899, BERLIN, limits, 1, "prior");
        check(summary.current(900, BERLIN, limits, 1) == null, "window rollover");
        summary.publish(epoch, 900, BERLIN, limits, 1, "before motion flush");
        summary.coverageChanged();
        check(summary.pulseGeneration() == pulse, "motion checkpoint preserves pulse cache");
        check(summary.current(901, BERLIN, limits, 1) == null, "late coverage invalidates report");
        summary.publish(epoch, 901, BERLIN, limits, 1, "stale");
        check(summary.current(902, BERLIN, limits, 1) == null, "reject concurrent old analysis");
        summary.publish(summary.generation(), 902, BERLIN, limits, 1, "updated");
        check("updated".equals(summary.current(903, BERLIN, limits, 1)), "recomputed report");
        summary.pulseChanged();
        check(summary.pulseGeneration() != pulse && summary.current(903, BERLIN, limits, 1) == null,
                "backfill invalidates both caches");
    }

    private static void personalized() {
        int[] limits = {90, 110, 130, 150, 170};
        PixelWellness.Derived cache = new PixelWellness.Derived();
        List<PixelWellness.Bin> bins = new ArrayList<>();
        for (int i = 0; i < 2016; i++) bins.add(bin(i * 300L, 120));
        int[] calls = {0};
        PixelWellness.Derived.WeightReader read = (dirty, zones) -> {
            check(dirty.size() <= 128 && !dirty.isEmpty(), "bounded SQL batch");
            calls[0]++;
            for (PixelWellness.Bin b : dirty) b.weight = 300;
        };
        cache.weights(bins, limits, read);
        check(calls[0] == 16, "batch cold week");
        bins.get(42).weight = 0;
        cache.weights(bins, limits, read);
        check(calls[0] == 16 && bins.get(42).weight == 300, "warm week needs no queries");
        long changed = bins.get(42).t;
        cache.invalidate(changed);
        cache.weights(bins, limits, (dirty, zones) -> {
            check(dirty.size() == 1 && dirty.get(0).t == changed, "one dirty block");
            dirty.get(0).weight = 600;
            cache.invalidate(changed);  // Mac merge committed while SQL read was in flight
        });
        cache.weights(bins, limits, (dirty, zones) -> {
            check(dirty.size() == 1 && dirty.get(0).t == changed, "reread after concurrent merge");
            dirty.get(0).weight = 900;
        });
        bins.get(42).weight = 0;
        cache.weights(bins, limits, read);
        check(calls[0] == 16 && bins.get(42).weight == 900, "never resurrect old weight");
        cache.weights(bins, limits.clone(), read);
        check(calls[0] == 32, "new thresholds invalidate all cached weights");
    }

    private static Double breathing(int mode) {
        PixelWellness.Breath b = new PixelWellness.Breath();
        double t = 0;
        for (int i = 0; i < 260; ++i) {
            int freq = mode == 1 && i >= 130 ? 18 : 12;
            double rr = 1000 + (mode == 3 ? 0 : 35 * Math.sin(2*Math.PI*freq*t/60));
            t += rr / 1000;
            long time = i + (mode == 2 ? (i/60)*5 : 0);
            b.add(time, PixelMetrics.encode(new double[]{rr}), mode == 4 ? i / 60 : 1);
        }
        return b.estimate();
    }

    private static PixelWellness.Bin bin(long start, int bpm) {
        PixelWellness.Bin b = new PixelWellness.Bin(start);
        b.seconds = 300; b.sum = bpm * b.seconds; b.motion = 270; b.hrv = 35.;
        b.paired = 240;
        return b;
    }

    private static List<PixelWellness.Bin> nights(LocalDate date, int count) {
        List<PixelWellness.Bin> bins = new ArrayList<>();
        for (int i = count - 1; i >= 0; --i) {
            LocalDate d = date.minusDays(i);
            long start = d.minusDays(1).atTime(22, 0).atZone(BERLIN).toEpochSecond();
            long end = d.atTime(6, 0).atZone(BERLIN).toEpochSecond();
            for (long t = start; t < end; t += 300) bins.add(bin(t, 60));
            for (long t = end; t < end + 1800; t += 300) bins.add(bin(t, 96));
        }
        return bins;
    }

    private static long now(LocalDate date) {
        return date.atTime(6, 30).atZone(BERLIN).toEpochSecond();
    }

    private static PixelWellness.Day today(List<PixelWellness.Bin> bins, LocalDate date) {
        return new PixelWellness(bins, BERLIN, now(date), b -> 12.).days.get(6);
    }

    private static void nights() {
        PixelWellness.Day d = today(new ArrayList<>(), DATE);
        check(d.restMin == null && d.rawMin == null && d.cardio == null && d.recovery == null, "empty");
        List<PixelWellness.Bin> bins = nights(DATE, 4);
        PixelWellness w = new PixelWellness(bins, BERLIN, now(DATE), b -> 12.);
        d = w.days.get(6);
        check(w.days.size() == 7 && d.date.equals(DATE) && w.days.get(0).date.equals(DATE.minusDays(6)),
                "local calendar");
        check(w.priorDays.size() == 7 && w.priorDays.get(0).date.equals(DATE.minusDays(13)) &&
                w.priorDays.get(6).date.equals(DATE.minusDays(7)), "comparison week precedes visible week");
        List<PixelWellness.Bin> missingWeight = nights(DATE, 4);
        missingWeight.get(missingWeight.size()-1).weight = -1;
        PixelWellness.Day usable = today(missingWeight, DATE);
        check(usable.cardio == null && usable.eligible() && usable.recovery != null,
                "missing personalized zones should suppress only that day's cardio");
        check(d.restMin == 480 && d.rhr == 60 && d.hrv == 35 && d.resp == 12, "overnight");
        check(d.observedMin == 390 && d.motionMin == 432 && d.rawMin == 312, "day and rest separate");
        check(d.recovery == 50 && d.baselineNights == 3 && w.days.get(5).recovery == null, "baseline gate");
        PixelWellness.Day third = w.days.get(5);
        check(third.eligible() && third.baselineNights == 2
                && third.recoveryReason().contains("3 of 3 nights collected")
                && third.recoveryReason().contains("next qualifying night")
                && d.recoveryReason().isEmpty(), "score needs three earlier nights, excluding today");
        check(third.nextBaselineNights == 3 && third.recovery == null &&
                d.nextBaselineNights == 4, "baseline is ready one night before the first score");
        List<PixelWellness.Bin> sparse = nights(DATE.minusDays(7), 1);
        sparse.addAll(nights(DATE, 2));
        PixelWellness.Day aging = today(sparse, DATE);
        check(aging.baselineNights == 2 && aging.nextBaselineNights == 2 &&
                aging.recoveryReason().contains("2 of 3 nights collected") &&
                aging.recovery == null, "an expiring reference cannot count for tomorrow");
        List<PixelWellness.Bin> incomplete = nights(DATE, 4);
        incomplete.subList(96, 102).clear();
        PixelWellness.Day afterGap = today(incomplete, DATE);
        check(afterGap.eligible() && afterGap.baselineNights == 2 && afterGap.recovery == null,
                "unconfirmed prior rest excluded even after later nights arrive");
        check(w.stress != null && w.stressAt == now(DATE), "quiet stress");
        check(new PixelWellness(bins, BERLIN, now(DATE)+601, b -> null).stress == null, "stale stress");
        check(new PixelWellness(bins, BERLIN, now(DATE), b -> null).days.get(6).recovery == null,
                "no respiration, no score");
        for (PixelWellness.Bin b : bins) b.motion = 0;
        w = new PixelWellness(bins, BERLIN, now(DATE), b -> 12.);
        check(w.stress == null && w.days.get(6).motionMin == 0, "pulse-only candidate, no quiet stress");
        bins.subList(bins.size()-6, bins.size()).clear();
        d = today(bins, DATE);
        check(d.provisional && d.recovery == null, "lost signal is not a wake transition");
        check(!d.eligible() && d.recoveryReason().contains("unconfirmed"), "no incomplete night in baseline");
        bins = nights(DATE, 1);
        bins.remove(48);
        d = today(bins, DATE);
        check(d.restMin == 240 && d.end-d.start == 14400, "no inferred rest across missing block");
        bins = nights(DATE, 1);
        bins.get(48).moving = 180;
        check(today(bins, DATE).restMin == 240, "motion splits rest");
        bins.get(48).moving = 0;
        bins.get(48).seconds = 239;
        check(today(bins, DATE).restMin == 240, "sparse bin splits rest");
        LocalDate spring = LocalDate.of(2026, 3, 29), fall = LocalDate.of(2026, 10, 25);
        check(today(nights(spring, 1), spring).restMin == 420, "DST short night");
        check(today(nights(fall, 1), fall).restMin == 540, "DST long night");
    }

    private static void sparseNights() {
        List<PixelWellness.Bin> bins = nights(DATE, 4);
        int offset = bins.size() - 102;
        // Dense HRV can still have only three stable breathing windows. None
        // of these are in the old 24-point sample of 96 eligible blocks.
        int[] reads = {0};
        PixelWellness full = new PixelWellness(bins, BERLIN, now(DATE), b -> {
            reads[0]++;
            long i = (b.t - bins.get(0).t) / 300 % 288;
            return i == 1 || i == 2 || i == 3 ? 12. : null;
        });
        check(reads[0] == 96 * 4 && full.days.get(5).respWindows == 3 &&
                full.days.get(5).nextBaselineNights == 3 && full.days.get(5).recovery == null &&
                full.days.get(6).recovery == 50, "all HRV blocks checked, score only on fourth night");
        PixelWellness partial = new PixelWellness(bins, BERLIN, now(DATE), b -> {
            long i = (b.t - bins.get(0).t) / 300 % 288;
            return i == 1 || i == 2 ? 12. : null;
        });
        check(partial.days.get(6).respWindows == 2 && partial.days.get(6).nextBaselineNights == 0
                && partial.days.get(6).recovery == null, "two stable blocks still fail the quality gate");
        // Sparse usable HRV deliberately falls between the old fixed 24 sample points.
        for (int i = 0; i < 96; ++i) if (i != 1 && i != 2 && i != 3) bins.get(offset+i).hrv = null;
        PixelWellness.Day d = today(bins, DATE);
        check(d.hrvWindows == 3 && d.respWindows == 3 && d.recovery != null,
                "sample qualifying RR blocks, never fill gaps");
        d = new PixelWellness(bins, BERLIN, now(DATE), b -> null).days.get(6);
        check(d.respWindows == 0 && !d.eligible() && d.recoveryReason().contains("0/3 stable"),
                "no inferred breathing rate");
        bins.get(offset+1).hrv = bins.get(offset+2).hrv = null;
        d = today(bins, DATE);
        check(d.respWindows == 1 && !d.eligible() && d.recoveryReason().contains("1/3 overnight HRV"),
                "one isolated window cannot qualify");
    }

    private static void span(List<PixelWellness.Bin> bins, long start, int minutes, boolean awake) {
        for (long t = start; t < start + minutes*60L; t += 300) {
            PixelWellness.Bin b = bin(t, awake ? 90 : 60);
            if (awake) b.moving = b.motion;
            bins.add(b);
        }
    }

    private static void daytime() {
        long midnight = DATE.atStartOfDay(BERLIN).toEpochSecond();
        List<PixelWellness.Bin> bins = new ArrayList<>();
        span(bins, midnight - 4*3600, 60, true);
        span(bins, midnight - 3*3600, 480, false);
        span(bins, midnight + 5*3600, 180, true);
        span(bins, midnight + 8*3600, 90, false);
        span(bins, midnight + 9*3600 + 1800, 270, true);
        span(bins, midnight + 14*3600, 60, false);
        span(bins, midnight + 15*3600, 90, true);
        PixelWellness w = new PixelWellness(bins, BERLIN, midnight + 17*3600, b -> 12.);
        PixelWellness.Day d = w.days.get(6);
        check(d.start == midnight - 3*3600 && d.end == midnight + 5*3600 && d.restMin == 480
                && d.eligible() && d.confidence.equals("moderate"), "early rest without a clock plan");
        check(w.days.get(5).restMin == null && d.episodes.size() == 2 &&
                d.episodes.get(0).kind.equals("nap") && d.episodes.get(0).restMin == 90 &&
                d.episodes.get(1).restMin == 60 && d.hrvWindows == 96,
                "two naps separate from recovery, no midnight duplicate");
        bins.clear();
        span(bins, midnight + 7*3600, 60, true);
        span(bins, midnight + 8*3600, 480, false);
        span(bins, midnight + 16*3600, 60, true);
        d = new PixelWellness(bins, BERLIN, midnight + 17*3600, b -> 12.).days.get(6);
        check(d.eligible() && d.restMin == 480 && d.end == midnight + 16*3600,
                "daytime rest crosses noon");
        bins.clear();
        span(bins, midnight + 7*3600, 60, true);
        span(bins, midnight + 8*3600, 90, false);
        span(bins, midnight + 9*3600 + 1800, 60, true);
        d = new PixelWellness(bins, BERLIN, midnight + 11*3600, b -> 12.).days.get(6);
        check(d.restMin == null && !d.eligible() && d.episodes.size() == 1,
                "a nap alone does not count towards recovery");
    }

    private static void fragmentedNights() {
        List<PixelWellness.Bin> bins = nights(DATE, 4);
        for (int n = 0; n < 4; n++) {
            int base = n * 102;
            for (int i = 9; i < 96; i += 10) {
                PixelWellness.Bin turn = bins.get(base+i);
                turn.moving = 48;
                turn.hrv = 200.;
            }
            for (int i : new int[]{64,65}) {
                PixelWellness.Bin thin = bins.get(base+i);
                thin.seconds = 205;
                thin.sum = 205*60;
                thin.hrv = 200.;
            }
        }
        PixelWellness.Day d = new PixelWellness(bins, BERLIN, now(DATE), b -> {
            check(b.hrv == 35., "turns and sparse blocks must not feed vitals");
            return 12.;
        }).days.get(6);
        check(d.restMin == 425 && d.breakMin == 55 && d.hrvWindows == 85 &&
                d.respWindows == 85 && d.baselineNights == 3 && d.recovery != null,
                "repeated wrist turns do not discard four observed nights");
        bins = nights(DATE, 1);
        for (int i = 97; i < 102; i++) {
            PixelWellness.Bin b = bins.get(i);
            b.seconds = 210;
            b.sum = 96*210;
        }
        check(!today(bins, DATE).eligible(), "only one full wake block is insufficient");
        bins.get(99).seconds = 300;
        bins.get(99).sum = 96*300;
        check(today(bins, DATE).eligible(), "sustained pulse rise corroborates wake");
        bins = nights(DATE, 1);
        for (int i = 0; i < 96; i += 3) bins.get(i).moving = 60;
        check(!today(bins, DATE).eligible(), "recurrent movement cannot chain indefinitely");
    }

    private static void breaksAndDropouts() {
        for (int minutes : new int[]{10, 15, 20}) {
            for (int offset = 0; offset < 5; offset++) {
                List<PixelWellness.Bin> bins = nights(DATE, 1);
                int begin = 240 + offset;
                int excluded = 0;
                for (int k = 0; k < 96; k++) {
                    int active = Math.min(begin + minutes, k*5+5) - Math.max(begin, k*5);
                    if (active <= 0) continue;
                    PixelWellness.Bin b = bins.get(k);
                    b.moving = b.motion * active / 5;
                    b.sum = (60 + (k == 49 ? 12 : 6)*active) * b.seconds;
                    b.hrv = 200.;
                    excluded++;
                }
                PixelWellness.Day d = new PixelWellness(bins, BERLIN, now(DATE), b -> {
                    check(b.hrv == 35., "wake windows cannot feed overnight breathing");
                    return 12.;
                }).days.get(6);
                if (minutes > 15) {
                    check(d.restMin == 240 && d.end == bins.get(48).t,
                            "sustained wake splits the night");
                } else {
                    check(d.eligible() && d.restMin == 480 - excluded*5
                            && d.breakMin == excluded*5 && d.respWindows == 96 - excluded
                            && d.hrvWindows == d.respWindows && d.hrv == 35. && d.rhr == 60.,
                            "exclude every interruption block, offset " + offset + ", min " + minutes);
                }
            }
        }
        List<PixelWellness.Bin> bins = nights(DATE, 1);
        for (int i = 48; i < 96; i++) bins.get(i).motion = 0;
        PixelWellness.Day d = today(bins, DATE);
        check(d.eligible() && d.restMin == 480 && d.respWindows == 48 &&
                d.hrvWindows == 48, "four hour pulse-only tail excluded from vitals");
        bins.get(48).sum = 66 * 300;
        d = today(bins, DATE);
        check(d.eligible() && d.restMin == 480 && d.respWindows == 48,
                "isolated first pulse rise on loss of motion is not waking");
        bins.get(47).motion = 0;
        d = today(bins, DATE);
        check(d.provisional && !d.eligible(), "a four-hour extension cap cannot signal waking");
        for (int i = 0; i < 48; i++) bins.get(i).motion = 0;
        d = today(bins, DATE);
        check(d.restMin == 480 && !d.eligible() && d.rhr == null && d.hrv == null &&
                d.resp == null && d.confidence.equals("limited"), "pulse alone cannot earn recovery");
        bins = nights(DATE, 1);
        for (int i = 96; i < bins.size(); i++) {
            bins.get(i).motion = 0;
            bins.get(i).sum = 64 * 300;
        }
        d = today(bins, DATE);
        check(d.provisional && !d.eligible(), "motion ending is not a wake transition");
    }

    private static void stressWindows() {
        long now = now(DATE);
        List<PixelWellness.Bin> bins = new ArrayList<>();
        for (int i = 5; i > 0; --i) bins.add(bin(now - i*300, 65));
        PixelWellness w = new PixelWellness(bins, BERLIN, now, b -> null);
        check(w.stressAt == now && w.stress == 1.0 && w.stressWindows == 4 && w.stressReason.isEmpty(),
                "four earlier quiet windows");
        PixelWellness.Bin latest = bin(now, 90);
        latest.motion = 0;
        bins.add(latest);
        w = new PixelWellness(bins, BERLIN, now + 300, b -> null);
        check(w.stress == null && w.lastStressAt == now && w.lastStress == 1.0
                && w.stressReason.contains("0/60"), "saved estimate distinct from current motion");
        latest.motion = 200;
        latest.moving = 101;
        w = new PixelWellness(bins, BERLIN, now + 300, b -> null);
        check(w.stress == null && w.stressReason.contains("Too much"), "movement blocks quiet score");
        latest.moving = 0;
        latest.hrv = null;
        latest.pairs = 31;
        w = new PixelWellness(bins, BERLIN, now + 300, b -> null);
        check(w.stress == null && w.stressReason.contains("31/60"), "RR reason");
        w = new PixelWellness(bins, BERLIN, now + 86401, b -> null);
        check(w.stress == null && w.lastStress == null, "saved stress expires");
        bins.remove(5);
        bins.remove(0);
        w = new PixelWellness(bins, BERLIN, now, b -> null);
        check(w.stress == null && w.lastStress == null && w.stressReason.contains("3/4"),
                "baseline excludes current block");
    }

    public static void main(String[] args) {
        int[] hist = new int[256];
        check(PixelWellness.pulseMedian(hist, 0) == null, "empty chart");
        hist[60] = hist[101] = 1;
        check(PixelWellness.pulseMedian(hist, 2) == 80.5, "even chart median");
        hist[101]++;
        check(PixelWellness.pulseMedian(hist, 3) == 101., "odd chart median");
        coverage();
        rotation();
        checkpoints();
        historyMotion();
        freshness();
        personalized();
        check(breathing(0) == 12., "stable 12/min");
        for (int mode = 1; mode <= 4; ++mode) check(breathing(mode) == null, "quality gate " + mode);
        nights();
        daytime();
        fragmentedNights();
        breaksAndDropouts();
        sparseNights();
        stressWindows();
        System.out.println("Pixel coverage checkpoints, freshness, incremental zones, backfill race, " +
                "sparse night windows, historical motion, RR quality, recovery, saved stress, DST, " +
                "daytime rest, naps, interruptions, dropouts and gyro RMS passed");
    }
}
