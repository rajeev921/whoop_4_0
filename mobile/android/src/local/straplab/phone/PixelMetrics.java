package local.straplab.phone;

import java.nio.ByteBuffer;
import java.util.Arrays;
import java.util.Locale;
import java.util.zip.DataFormatException;
import java.util.zip.Deflater;
import java.util.zip.Inflater;

/** The same default HR thresholds, load and RR acceptance rules as coach.py.
 * Inputs have already been reduced to one preferred pulse per epoch second. */
final class PixelMetrics {
    static final int MIN_PAIRS = 60;
    static final int HISTORY = 1, MAC = 2, COMPACT = 8, STANDARD = 9;
    static final int SOURCES = STANDARD + 1;
    static final int[] DEFAULT_ZONES = {100, 120, 140, 160, 180};
    private static final int[] WEIGHTS = {0, 1, 2, 3, 5, 8};
    int seconds, active, weight, sum, pairs;
    private double squared, previous;
    private long last;
    private int source;

    static boolean validZones(int[] values) {
        if (values == null || values.length != 5) return false;
        // The Mac accepts fractional cutoffs. Two can round up to the same
        // integer BPM, in which case that zone contains no integer readings.
        for (int i = 0; i < values.length; i++) {
            if (values[i] < 30 + i || values[i] > 245 + i
                    || (i > 0 && values[i] < values[i - 1])) return false;
        }
        return true;
    }

    /** Retain the timed extrema of one chart interval, including short peaks. */
    static final class PulseRange {
        long lowTime, highTime;
        int low, high;

        void start(long second, int pulse) {
            lowTime = highTime = second;
            low = high = pulse;
        }

        void add(long second, int pulse) {
            if (pulse < low) { low = pulse; lowTime = second; }
            if (pulse >= high) { high = pulse; highTime = second; }
        }
    }

    static int zone(int pulse, int[] thresholds) {
        int[] th = (thresholds != null && thresholds.length == 5) ? thresholds : DEFAULT_ZONES;
        int z = 0;
        for (int limit : th) {
            if (pulse >= limit) z++;
        }
        return z;
    }

    void add(long second, int pulse, byte[] rr, int rank) {
        add(second, pulse, rr, rank, DEFAULT_ZONES);
    }

    static boolean plausible(double ms) { return ms >= 300 && ms <= 2000; }

    // The sensor can report multiple intervals per packet. Do not infer the
    // final interval from heart rate or substitute the reception time for it.
    static Double lastRR(byte[] rr) {
        if (rr == null || rr.length % 8 != 0) return null;
        ByteBuffer beats = ByteBuffer.wrap(rr);
        for (int i = rr.length - 8; i >= 0; i -= 8) {
            double ms = beats.getDouble(i);
            if (plausible(ms)) return ms;
        }
        return null;
    }

    void add(long second, int pulse, byte[] rr, int rank, int[] thresholds) {
        if (pulse >= 30 && pulse <= 240) {
            seconds++;
            sum += pulse;
            int zone = zone(pulse, thresholds);
            if (zone > 0) active++;
            weight += WEIGHTS[zone];
        }
        if (rr == null) return;
        // A zero-length blob marks a rejected packet. A plain pulse has a
        // SQL NULL instead and is allowed to fall between adjacent beats.
        if (rr.length == 0 || rr.length % 8 != 0) { previous = 0; return; }
        if (second - last > 3 || second < last || rank != source) previous = 0;
        source = rank;
        last = second;
        ByteBuffer beats = ByteBuffer.wrap(rr);
        while (beats.hasRemaining()) {
            double value = beats.getDouble();
            if (!plausible(value)) {
                previous = 0;
                continue;
            }
            double delta = value - previous;
            if (previous != 0 && Math.abs(delta) <= .25 * previous) {
                squared += delta * delta;
                pairs++;
            }
            previous = value;
        }
    }

    Double hrv() { return pairs < MIN_PAIRS ? null : Math.sqrt(squared / pairs); }

    /** A higher-priority source may only send RR on alternate seconds.
     * Compare complete per-source runs against the original nonoverlapping
     * series. A winner replaces the interval statistics, never the pulse
     * counts. Never add duplicate observations or pair different clocks. */
    static final class SourceWindow {
        private final PixelMetrics preferred = new PixelMetrics();
        private final PixelMetrics[] streams = new PixelMetrics[SOURCES];
        private int alternatives;

        void add(long second, int pulse, byte[] rr, int source, boolean primary) {
            if (primary) preferred.add(second, pulse, rr, source);
            if (rr == null) return;
            if (source <= 0 || source >= SOURCES || rr.length == 0) {
                for (PixelMetrics stream : streams) if (stream != null) stream.previous = 0;
                return;
            }
            if (!primary) alternatives |= 1 << source;
            if (streams[source] == null) streams[source] = new PixelMetrics();
            streams[source].add(second, 0, rr, source);
        }

        int winner() {
            int choice = 0, best = preferred.pairs;
            for (int i = streams.length - 1; i > 0; --i) {
                if ((alternatives & (1 << i)) != 0 && streams[i].pairs > best) {
                    choice = i;
                    best = streams[i].pairs;
                }
            }
            return choice;
        }

        PixelMetrics result() {
            int choice = winner();
            if (choice != 0) {
                preferred.pairs = streams[choice].pairs;
                preferred.squared = streams[choice].squared;
            }
            return preferred;
        }
    }

    String window(PixelMetrics previousWindow) {
        String mean = seconds == 0 ? "—" : Math.round((double)sum / seconds) + " bpm";
        String delta = seconds < 60 || previousWindow.seconds < 60 ? "" :
                String.format(Locale.ROOT, " (%+.0f)", (double)sum / seconds
                        - (double)previousWindow.sum / previousWindow.seconds);
        return "5 min · " + mean + delta + " · HRV "
                + (hrv() == null ? "—" : Math.round(hrv()) + " ms");
    }

    static String day(int observed, int elevated, int weighted) {
        return day(observed, elevated, weighted, DEFAULT_ZONES[0]);
    }

    static String day(int observed, int elevated, int weighted, int start) {
        String load = observed < 60 ? "—" : String.format(Locale.ROOT, "%.1f",
                100 * (1 - Math.exp(-weighted / 7200.0)));
        return "Today · " + elevated / 60 + " min ≥" + start + " bpm · Cardio " + load + "/100";
    }

    static byte[] encode(double[] rr) {
        if (rr == null || rr.length == 0) return null;
        ByteBuffer result = ByteBuffer.allocate(rr.length * 8);
        for (double value : rr) result.putDouble(value);
        return result.array();
    }

    private static final ThreadLocal<Deflater> DEFLATER = ThreadLocal.withInitial(() -> new Deflater(3));
    private static final ThreadLocal<Inflater> INFLATER = ThreadLocal.withInitial(Inflater::new);

    // Long waveform frames contain runs of little-endian 32-bit samples.
    // Group bytes by position before deflate. Smaller frames remain literal.
    static byte[] pack(byte[] raw) {
        if (raw.length < 512 || raw.length % 4 != 0) return raw;
        int stride = raw.length / 4;
        byte[] grouped = new byte[raw.length];
        for (int i = 0; i < stride; ++i) {
            int p = i << 2;
            grouped[i] = raw[p];
            grouped[stride + i] = raw[p + 1];
            grouped[(stride << 1) + i] = raw[p + 2];
            grouped[stride * 3 + i] = raw[p + 3];
        }
        Deflater zip = DEFLATER.get();
        zip.reset();
        zip.setInput(grouped);
        zip.finish();
        byte[] result = new byte[raw.length];
        int count = zip.deflate(result);
        return zip.finished() && count < raw.length ? Arrays.copyOf(result, count) : raw;
    }

    static byte[] unpack(byte[] saved, int size) {
        if (size <= 0 || size > 8196) throw new IllegalStateException("Frame size");
        if (saved.length == size) return saved;
        if (size % 4 != 0 || saved.length > size) throw new IllegalStateException("Frame size");
        Inflater zip = INFLATER.get();
        zip.reset();
        try {
            zip.setInput(saved);
            byte[] grouped = new byte[size];
            if (zip.inflate(grouped) != size || !zip.finished() || zip.getRemaining() != 0) {
                throw new IllegalStateException("Incomplete frame");
            }
            int stride = size / 4;
            byte[] raw = new byte[size];
            for (int i = 0; i < stride; i++) {
                int p = i << 2;
                raw[p] = grouped[i];
                raw[p + 1] = grouped[stride + i];
                raw[p + 2] = grouped[(stride << 1) + i];
                raw[p + 3] = grouped[stride * 3 + i];
            }
            return raw;
        } catch (DataFormatException bad) {
            throw new IllegalStateException("Damaged frame", bad);
        }
    }
}
