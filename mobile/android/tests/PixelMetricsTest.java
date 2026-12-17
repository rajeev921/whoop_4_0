package local.straplab.phone;

import java.util.Arrays;
import java.util.Random;

/** Pure Java. No Android device, private files or Bluetooth required. */
public final class PixelMetricsTest {
    private static void check(boolean pass) {
        if (!pass) throw new AssertionError();
    }

    private static void overlap() {
        PixelMetrics.SourceWindow run = new PixelMetrics.SourceWindow();
        for (int i = 0; i < 300; i++) {
            byte[] history = PixelMetrics.encode(new double[]{800 + (i % 2) * 20});
            byte[] compact = PixelMetrics.encode(new double[]{765});
            if (i % 2 == 0) {
                run.add(i, 75, compact, PixelMetrics.COMPACT, true);
                run.add(i, 0, history, PixelMetrics.HISTORY, false);
            } else run.add(i, 75, history, PixelMetrics.HISTORY, true);
        }
        check(run.winner() == PixelMetrics.HISTORY);
        PixelMetrics best = run.result();
        check(best.pairs == 299 && best.hrv() == 20.0 && best.seconds == 300 && best.sum == 22500);

        run = new PixelMetrics.SourceWindow();
        for (int i = 0; i < 300; i++) {
            byte[] rr = PixelMetrics.encode(new double[]{800 + (i % 2) * 20});
            run.add(i, 75, rr, PixelMetrics.STANDARD, true);
            run.add(i, 0, rr, 7, false);
            run.add(i, 0, rr, 4, false);
        }
        check(run.winner() == 0); // keep preferred source on an exact tie
        best = run.result();
        check(best.pairs == 299 && best.hrv() == 20.0 && best.seconds == 300);
        run = new PixelMetrics.SourceWindow();
        for (int i = 0; i < 100; i++) {
            run.add(i, 75, PixelMetrics.encode(new double[]{800}), i % 2 == 0 ? 6 : 7, true);
        }
        check(run.result().pairs == 0 && run.result().hrv() == null);
    }

    public static void main(String[] args) {
        overlap();
        int[] limits = {35, 91, 125, 219, 241};
        check(PixelMetrics.validZones(limits));
        check(!PixelMetrics.validZones(new int[]{89, 80, 120, 150, 170}));
        check(PixelMetrics.zone(90, limits) == 1 && PixelMetrics.zone(91, limits) == 2);
        check(PixelMetrics.day(120, 60, 60, limits[0]).contains("≥35 bpm"));
        PixelMetrics.PulseRange range = new PixelMetrics.PulseRange();
        range.start(10, 70);
        range.add(11, 170);
        range.add(12, 65);
        check(range.highTime == 11 && range.high == 170 && range.lowTime == 12 && range.low == 65);
        range.start(20, 55);
        range.add(22, 55);
        check(range.lowTime == 20 && range.highTime == 22 && range.high == 55);
        PixelMetrics metrics = new PixelMetrics();
        check(PixelMetrics.lastRR(null) == null && PixelMetrics.lastRR(new byte[7]) == null);
        check(PixelMetrics.lastRR(PixelMetrics.encode(new double[]{Double.NaN, 0, 2500})) == null);
        check(PixelMetrics.lastRR(PixelMetrics.encode(new double[]{720, 812.5, 0})) == 812.5);
        for (int i = 0; i < 61; ++i) {
            check(metrics.hrv() == null);
            metrics.add(100 + i, 100, PixelMetrics.encode(new double[]{800 + (i % 2) * 20}), 1);
        }
        check(metrics.hrv() == 20.0 && metrics.pairs == 60);
        metrics.add(164, 120, PixelMetrics.encode(new double[]{800}), 1); // gap
        metrics.add(165, 140, PixelMetrics.encode(new double[]{810}), 2); // source switch
        metrics.add(166, 160, PixelMetrics.encode(new double[]{250, 1300, 800}), 2);
        metrics.add(167, 180, null, 2);
        metrics.add(168, 99, null, 2);
        check(metrics.pairs == 60 && metrics.active == 65 && metrics.seconds == 66);
        metrics.add(169, 0, PixelMetrics.encode(new double[]{800}), 1);
        metrics.add(170, 0, new byte[7], 1);
        metrics.add(171, 0, PixelMetrics.encode(new double[]{802}), 1);
        metrics.add(172, 0, new byte[0], 1); // rejected entire packet
        metrics.add(173, 0, PixelMetrics.encode(new double[]{804}), 1);
        check(metrics.pairs == PixelMetrics.MIN_PAIRS);
        check(metrics.weight == 61 + 2 + 3 + 5 + 8);
        check(PixelMetrics.day(60, 60, 60).contains("0.8/100"));
        check(!PixelMetrics.day(59, 59, 59).contains("0.8/100"));

        Random data = new Random(11);
        for (int length : new int[]{1, 28, 32, 512, 1928, 1932, 8196}) {
            for (int j = 0; j < 20; ++j) {
                byte[] original = new byte[length];
                data.nextBytes(original);
                if (j % 2 == 0) {
                    for (int i = 0; i < length; ++i) if (i % 4 != 0) original[i] = 0;
                }
                byte[] packed = PixelMetrics.pack(original);
                check(Arrays.equals(original, PixelMetrics.unpack(packed, original.length)));
                if (length >= 512 && j % 2 == 0) {
                    check(packed.length < original.length);
                    packed[packed.length - 1] ^= 1;
                    try {
                        PixelMetrics.unpack(packed, length);
                        throw new AssertionError("Corruption accepted");
                    } catch (IllegalStateException expected) { }
                }
            }
        }
        System.out.println("Pixel last intervals, HRV gaps, source switches, default zones, cardio and 140 frame round trips passed");
    }
}
