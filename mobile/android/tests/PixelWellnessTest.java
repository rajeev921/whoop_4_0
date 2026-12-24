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
        check("before motion flush".equals(summary.saved(902, BERLIN, limits, 1)),
                "last successful display survives concurrent analysis");
        check(summary.saved(899, BERLIN, limits, 1)==null &&
                summary.saved(902, BERLIN, limits, 2)==null &&
                summary.saved(902, BERLIN, limits.clone(), 1)==null &&
                summary.saved(902, ZoneId.of("UTC"), limits, 1)==null &&
                summary.saved(23*3600, BERLIN, limits, 1)==null, "scope and date of saved display");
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
            for (PixelWellness.Bin b : dirty) { b.weight = 300; b.active = 120; }
        };
        cache.weights(bins, limits, read);
        check(calls[0] == 16, "batch cold week");
        bins.get(42).weight = 0;
        bins.get(42).active = 0;
        cache.weights(bins, limits, read);
        check(calls[0] == 16 && bins.get(42).weight == 300 && bins.get(42).active == 120,
                "warm week needs no queries");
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
        int earlier = PixelWellness.LOOKBACK_DAYS - 7;
        check(w.priorDays.size() == earlier && w.priorDays.get(0).date.equals(DATE.minusDays(earlier + 6)) &&
                w.priorDays.get(earlier-1).date.equals(DATE.minusDays(7)), "reference precedes visible week");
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
        List<PixelWellness.Bin> sparse = nights(DATE.minusDays(PixelWellness.BASELINE_DAYS), 1);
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
        check(!d.eligible() && d.recoveryReason().contains("Still asleep"), "no incomplete night in baseline");
        bins = nights(DATE, 1);
        bins.remove(48);
        d = today(bins, DATE);
        check(d.restMin == 475 && d.breakMin == 5 && d.end-d.start == 28800, "a missing block earns no sleep");
        bins = nights(DATE, 1);
        bins.get(48).moving = 180;
        d = today(bins, DATE);
        check(d.restMin == 475 && d.awakeMin == 5 && d.wakes.size() == 1 && d.hrvWindows == 95,
                "sustained movement is a wake-up inside the night");
        bins.get(48).moving = 0;
        bins.get(48).seconds = 180;
        bins.get(48).sum = 180 * 60;
        d = today(bins, DATE);
        check(d.restMin == 478 && d.hrvWindows == 95, "a sparse block earns its own seconds and no vitals");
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
                d.episodes.get(1).restMin == 60 && d.hrvWindows == 96 && d.totalMin == 630,
                "two naps join the total, not the overnight vitals");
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
        check(d.restMin == null && d.totalMin == 90 && !d.eligible() && d.episodes.size() == 1,
                "a nap alone earns sleep, but no recovery");
    }

    private static PixelWellness.Day last(List<PixelWellness.Bin> bins, long now, SleepModel.Mark... marks) {
        return new PixelWellness(bins, BERLIN, now, java.util.Arrays.asList(marks), b -> {
            check(b.hrv != 200., "turns, wake-ups and sparse blocks never feed breathing");
            return 12.;
        }).days.get(6);
    }

    // A nap raises today's score as soon as it has ended, and only its own day's.
    private static void napsAndRecovery() {
        List<PixelWellness.Bin> bins = nights(DATE, 5);
        long midnight = DATE.atStartOfDay(BERLIN).toEpochSecond();
        // A short last night.
        int first = bins.size() - 102;
        for (int i = 0; i < 36; i++) {
            PixelWellness.Bin b = bins.get(first + i);
            b.sum = 95 * 300;
            b.moving = 200;
        }
        for (int i = 96; i < 102; i++) bins.get(first + i).moving = 200;
        span(bins, midnight + 6*3600 + 1800, 90, true);
        PixelWellness.Day before = last(bins, midnight + 8*3600);
        check(before.restMin == 300 && before.totalMin == 300 && before.eligible() && before.recovery < 50,
                "short night");
        span(bins, midnight + 8*3600, 90, false);
        check(last(bins, midnight + 9*3600 + 1800).totalMin == 300, "a nap counts after it ends");
        span(bins, midnight + 9*3600 + 1800, 30, true);
        PixelWellness.Day after = last(bins, midnight + 10*3600);
        check(after.restMin == 300 && after.totalMin == 390 && after.recovery > before.recovery
                && after.recoveryInputs[7] == before.recoveryInputs[7] + 90, "a nap updates recovery");
        long[] night = after.recoverySteps.get(0), last = after.recoverySteps.get(after.recoverySteps.size() - 1);
        check(before.recoverySteps.size() == 1 && after.recoverySteps.size() > 1 && night[1] == after.restMin
                && night[2] == before.recovery && last[1] == after.totalMin && last[2] == after.recovery,
                "the score after the night and after each nap");
        check(after.hrvWindows == before.hrvWindows && after.baselineNights == 4, "vitals stay overnight");

        // Fifteen still minutes are a question. The owner's answer decides.
        span(bins, midnight + 10*3600, 120, true);
        span(bins, midnight + 12*3600, 15, false);
        span(bins, midnight + 12*3600 + 900, 45, true);
        long now = midnight + 13*3600, nap = midnight + 12*3600;
        PixelWellness.Day asked = last(bins, now);
        check(asked.unsure.size() == 1 && asked.unsure.get(0).start == nap && asked.totalMin == 390, "ask first");
        PixelWellness.Day yes = last(bins, now, new SleepModel.Mark(nap, nap + 900, true));
        check(yes.unsure.isEmpty() && yes.totalMin == 405 && yes.episodes.get(1).marked, "owner says yes");
        PixelWellness.Day no = last(bins, now, new SleepModel.Mark(nap, nap + 900, false));
        check(no.unsure.isEmpty() && no.totalMin == 390, "owner says no");
        PixelWellness.Day longer = last(bins, now, new SleepModel.Mark(midnight + 1800, midnight + 3600, true));
        check(longer.start == midnight + 1800 && longer.restMin == 330 && longer.marked
                && longer.recovery > yes.recovery - 100, "owner's bedtime");
        PixelWellness.Day none = last(bins, now, new SleepModel.Mark(midnight, midnight + 6*3600, false));
        check(none.restMin == null && none.totalMin == 90 && none.recovery == null, "owner removes the night");
    }

    private static void turnsStayInside() {
        // Turns, thin blocks and short pulse rises used to break nights apart.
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
            for (int i : new int[]{24,25}) bins.get(base+i).sum = 69*300;
        }
        PixelWellness.Day d = last(bins, now(DATE));
        check(d.restMin == 476 && d.breakMin == 4 && d.hrvWindows == 85 && d.respWindows == 85
                && d.hrv == 35. && d.baselineNights == 3 && d.recovery != null, "turns do not discard a night");
        check(d.restMin + d.breakMin == (d.end-d.start)/60, "the parts always match the shown span");
    }

    private static void wakeUps() {
        for (int minutes : new int[]{15, 20, 40}) {
            List<PixelWellness.Bin> bins = nights(DATE, 1);
            for (int k = 48; k < 48 + minutes/5; k++) {
                PixelWellness.Bin b = bins.get(k);
                b.moving = b.motion;
                b.sum = 90 * 300;
                b.hrv = 200.;
            }
            PixelWellness.Day d = last(bins, now(DATE));
            check(d.eligible() && d.restMin == 480 - minutes && d.awakeMin == minutes && d.wakes.size() == 1
                    && d.hrvWindows == 96 - minutes/5 && d.rhr == 60. && d.episodes.isEmpty(),
                    minutes + " minutes awake inside the night");
        }
        List<PixelWellness.Bin> bins = nights(DATE, 1);
        for (int k = 48; k < 57; k++) {
            bins.get(k).moving = bins.get(k).motion;
            bins.get(k).sum = 90 * 300;
        }
        PixelWellness.Day d = last(bins, now(DATE));
        check(d.restMin == 240 && d.totalMin == 435 && d.episodes.size() == 1
                && d.episodes.get(0).kind.equals("rest"), "45 minutes awake makes two sleeps, both counted");
    }

    private static void dropouts() {
        List<PixelWellness.Bin> bins = nights(DATE, 1);
        for (int i = 48; i < 96; i++) bins.get(i).motion = 0;
        PixelWellness.Day d = last(bins, now(DATE));
        check(d.eligible() && d.restMin == 480 && d.respWindows == 48 && d.hrvWindows == 48,
                "pulse-only hours count as sleep, never as vitals");
        for (int i = 0; i < 48; i++) bins.get(i).motion = 0;
        d = last(bins, now(DATE));
        check(!d.eligible() && d.rhr == null && d.hrv == null && d.resp == null
                && d.confidence.equals("limited"), "pulse alone cannot earn recovery");
        bins = nights(DATE, 1);
        for (int i = 96; i < bins.size(); i++) {
            bins.get(i).motion = 0;
            bins.get(i).sum = 61 * 300;
        }
        d = last(bins, now(DATE));
        check(d.provisional && !d.eligible(), "motion ending is not waking");
        bins = nights(DATE, 1);
        bins.subList(60, 72).clear();
        d = last(bins, now(DATE));
        check(d.eligible() && d.restMin == 420 && d.breakMin == 60 && d.awakeMin == 0, "an hour without signal is neither sleep nor waking");
        bins = nights(DATE, 1);
        bins.subList(40, 70).clear();
        d = last(bins, now(DATE));
        check(d.restMin == 200 && d.episodes.isEmpty() || d.totalMin == 330, "a long gap is never bridged");
        PixelWellness w = new PixelWellness(nights(DATE, 29), BERLIN, now(DATE), row -> 12.);
        check(w.priorDays.get(w.priorDays.size()-1).baselineNights == PixelWellness.BASELINE_DAYS
                && w.days.get(6).baselineNights == PixelWellness.BASELINE_DAYS, "every compared night gets the full reference");
    }

    private static void gradualWake() {
        List<PixelWellness.Bin> bins = nights(DATE, 4);
        int edge = bins.size()-6;
        long end = bins.get(edge).t;
        bins.subList(edge,bins.size()).clear();
        int[] moving = {48,78,109,66,79,48,70,113,80,54,143,156,135,125};
        for (int i=0; i<moving.length; i++) {
            PixelWellness.Bin b = bin(end+i*300, 63);
            b.moving = moving[i];
            bins.add(b);
        }
        PixelWellness.Day d = new PixelWellness(bins,BERLIN,end+7200,b->12.).days.get(6);
        check(Math.abs(d.end-end)<=600 && Math.abs(d.restMin-480)<=10 && d.baselineNights==3 && d.recovery!=null
                && Math.abs(d.hrvWindows-96)<=2, "a slow morning without a pulse jump still ends the night");
    }

    private static void supplements() {
        PixelWellness.Bin b = bin(0, 60);
        b.supplement(275, 97);
        check(!b.macMotion && b.still(), "local evidence wins");
        b.motion = 15; b.moving = 8;
        b.supplement(99, 0);
        check(!b.macMotion, "insufficient supplement");
        b.supplement(275, 2);
        check(b.macMotion && !b.still(), "partial movement cannot be erased");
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
        check(w.stressToday.isEmpty(), "no score without a baseline");
        bins.clear();
        for (int i = 10; i > 0; --i) bins.add(bin(now - i*300, 65));
        bins.add(latest);
        latest.hrv = 35.;
        latest.motion = 0;
        w = new PixelWellness(bins, BERLIN, now + 300, b -> null);
        check(w.stressToday.size() == 6 && w.stressToday.get(0)[0] == now - 1500
                && w.stressToday.get(5)[0] == now && w.stressToday.get(5)[1] == w.lastStress
                && w.lastStressAt == now, "every scored window today, in order, beside the saved estimate");
        long midnight = DATE.atStartOfDay(BERLIN).toEpochSecond();
        bins.clear();
        for (long t = midnight - 3000; t < midnight + 600; t += 300) bins.add(bin(t, 65));
        w = new PixelWellness(bins, BERLIN, midnight + 600, b -> null);
        check(w.stressToday.size() == 2 && w.stressToday.get(0)[0] == midnight + 300,
                "yesterday's windows are baseline only");
        PixelWellness.Day night = today(nights(DATE, 1), DATE);
        check(night.vitals.size() == night.hrvWindows && night.respWindows == night.hrvWindows
                && night.vitals.get(0)[0] == night.start && night.vitals.get(0)[1] == 35
                && night.vitals.get(0)[2] == 12, "night vitals are the summary's own windows");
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
        napsAndRecovery();
        turnsStayInside();
        wakeUps();
        dropouts();
        gradualWake();
        supplements();
        sparseNights();
        stressWindows();
        System.out.println("Pixel coverage checkpoints, freshness, incremental zones, backfill race, " +
                "sparse night windows, historical motion, RR quality, recovery, saved stress, DST, " +
                "naps, corrections, wake-ups, dropouts and gyro RMS passed");
    }
}
