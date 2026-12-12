package local.straplab.phone;

import java.util.Arrays;
import java.util.Random;

/** Pure Java. No Android device, private files or Bluetooth required. */
public final class PixelMetricsTest {
    private static void check(boolean pass) {
        if (!pass) throw new AssertionError();
    }

    public static void main(String[] args) {
        PixelMetrics metrics = new PixelMetrics();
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
        System.out.println("Pixel HRV gaps, default zones, cardio and 140 frame round trips passed");
    }
}
