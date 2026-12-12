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
    private static final int[] WEIGHTS = {0, 1, 2, 3, 5, 8};
    int seconds, active, weight, sum, pairs;
    private double squared, previous;
    private long last;
    private int source;

    void add(long second, int pulse, byte[] rr, int rank) {
        if (pulse >= 30 && pulse <= 240) {
            seconds++;
            sum += pulse;
            int zone = Math.max(0, Math.min(5, (pulse - 80) / 20));
            if (zone > 0) active++;
            weight += WEIGHTS[zone];
        }
        if (rr == null || rr.length == 0) return;
        if (second - last > 3 || second < last || rank != source) previous = 0;
        source = rank;
        last = second;
        ByteBuffer beats = ByteBuffer.wrap(rr);
        while (beats.hasRemaining()) {
            double value = beats.getDouble();
            if (!(value >= 300 && value <= 2000)) {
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

    Double hrv() { return pairs < 60 ? null : Math.sqrt(squared / pairs); }

    String window(PixelMetrics previousWindow) {
        String mean = seconds == 0 ? "—" : Math.round((double)sum / seconds) + " bpm";
        String delta = seconds < 60 || previousWindow.seconds < 60 ? "" :
                String.format(Locale.ROOT, " (%+.0f)", (double)sum / seconds
                        - (double)previousWindow.sum / previousWindow.seconds);
        return "5 min · " + mean + delta + " · HRV "
                + (hrv() == null ? "—" : Math.round(hrv()) + " ms");
    }

    static String day(int observed, int elevated, int weighted) {
        String load = observed < 60 ? "—" : String.format(Locale.ROOT, "%.1f",
                100 * (1 - Math.exp(-weighted / 7200.0)));
        return "Today · " + elevated / 60 + " min ≥100 bpm · Cardio " + load + "/100";
    }

    static byte[] encode(double[] rr) {
        if (rr == null || rr.length == 0) return null;
        ByteBuffer result = ByteBuffer.allocate(rr.length * 8);
        for (double value : rr) result.putDouble(value);
        return result.array();
    }

    // Long waveform frames contain runs of little-endian 32-bit samples.
    // Group bytes by position before deflate. Smaller frames remain literal.
    static byte[] pack(byte[] raw) {
        if (raw.length < 512 || raw.length % 4 != 0) return raw;
        byte[] grouped = new byte[raw.length];
        for (int i = 0; i < raw.length; ++i) {
            grouped[(i % 4) * (raw.length / 4) + i / 4] = raw[i];
        }
        Deflater zip = new Deflater(3);
        try {
            zip.setInput(grouped);
            zip.finish();
            byte[] result = new byte[raw.length];
            int count = zip.deflate(result);
            return zip.finished() && count < raw.length ? Arrays.copyOf(result, count) : raw;
        } finally { zip.end(); }
    }

    static byte[] unpack(byte[] saved, int size) {
        if (size <= 0 || size > 8196) throw new IllegalStateException("Frame size");
        if (saved.length == size) return saved;
        if (size % 4 != 0 || saved.length > size) throw new IllegalStateException("Frame size");
        Inflater zip = new Inflater();
        try {
            zip.setInput(saved);
            byte[] grouped = new byte[size];
            if (zip.inflate(grouped) != size || !zip.finished() || zip.getRemaining() != 0) {
                throw new IllegalStateException("Incomplete frame");
            }
            byte[] raw = new byte[size];
            for (int i = 0; i < size; i++) raw[i] = grouped[(i % 4) * (size / 4) + i / 4];
            return raw;
        } catch (DataFormatException bad) {
            throw new IllegalStateException("Damaged frame", bad);
        } finally { zip.end(); }
    }
}
