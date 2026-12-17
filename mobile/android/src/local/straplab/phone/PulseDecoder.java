package local.straplab.phone;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.zip.CRC32;

/** Live measurements, charge, waveforms and firmware checks only. One instance per characteristic. */
final class PulseDecoder {
    private static final String[] MOTION_KEYS = {"ax", "ay", "az", "wx", "wy", "wz"};
    private static final int[] MOTION_OFFSETS = {89, 289, 489, 692, 892, 1092};
    private static final String[] OPTICAL_NAMES = {"A", "B", "C", "D"};
    private static final int[] OPTICAL_OFFSETS = {42, 242, 1317, 1517};
    private static final int[] CRC8_TABLE = new int[256];
    static {
        for (int i = 0; i < 256; i++) {
            int v = i;
            for (int j = 0; j < 8; j++) {
                v = ((v << 1) ^ ((v & 128) != 0 ? 7 : 0)) & 255;
            }
            CRC8_TABLE[i] = v;
        }
    }

    static final class Sample {
        final int bpm;
        final double[] rrMillis;

        Sample(int bpm, double[] rrMillis) {
            this.bpm = bpm;
            this.rrMillis = rrMillis;
        }
    }

    private static int u16(byte[] bytes, int pos) {
        return (bytes[pos] & 255) | ((bytes[pos + 1] & 255) << 8);
    }

    private static short s16(byte[] bytes, int pos) {
        return (short)((bytes[pos] & 255) | ((bytes[pos + 1] & 255) << 8));
    }

    private static int s32(byte[] bytes, int pos) {
        return (bytes[pos] & 255)
                | ((bytes[pos + 1] & 255) << 8)
                | ((bytes[pos + 2] & 255) << 16)
                | ((bytes[pos + 3] & 255) << 24);
    }

    // Bluetooth SIG 0x2a37. Standard RR ticks are 1/1024 s, vendor RR uses ms.
    // A validated no-contact or zero-BPM frame keeps the subscription
    // alive without supplying a sample. Malformed input never buys time.
    private static int standardBpm(byte[] bytes) {
        if (bytes == null || bytes.length < 2) return -1;
        int flags = bytes[0] & 255;
        if ((flags & 0xe0) != 0) return -1;
        int pos = (flags & 1) == 0 ? 2 : 3;
        if (bytes.length < pos) return -1;
        int bpm = pos == 2 ? bytes[1] & 255 : u16(bytes, 1);
        if (bpm != 0 && (bpm < 30 || bpm > 240)) return -1;
        if ((flags & 8) != 0) pos += 2;
        int remaining = bytes.length - pos;
        if (remaining < 0 || remaining > 64 || remaining % 2 != 0
                || ((flags & 16) != 0) != (remaining > 0)) return -1;
        return (flags & 6) == 4 ? 0 : bpm;
    }

    static boolean standardWaiting(byte[] bytes) {
        return standardBpm(bytes) == 0;
    }

    static Sample standard(byte[] bytes) {
        int bpm = standardBpm(bytes);
        if (bpm <= 0) return null;
        int pos = 2 + (bytes[0] & 1) + ((bytes[0] & 8) != 0 ? 2 : 0);
        return new Sample(bpm, intervals(bytes, pos, (bytes.length - pos) / 2, 1000.0 / 1024));
    }

    static double[] intervals(byte[] bytes, int pos, int count, double scale) {
        double[] rr = new double[count];
        int n = 0;
        for (int i = 0; i < count; i++) {
            int value = u16(bytes, pos + i * 2);
            if (value != 0) rr[n++] = value * scale;
        }
        return n == count ? rr : Arrays.copyOf(rr, n);
    }

    // Whitelist the two live toggles and the two read-only queries. Commands
    // controlling history, alarms, time or firmware updates cannot be encoded.
    static byte[] command(int code, int sequence, boolean enable) {
        if (code != 3 && code != 63 && !(!enable && (code == 7 || code == 26))) {
            throw new IllegalArgumentException("Invalid live command");
        }
        byte[] raw = {(byte)0xaa,8,0,(byte)0xa8,35,(byte)sequence,(byte)code,
                (byte)(enable ? 1 : 0),0,0,0,0};
        CRC32 crc = new CRC32();
        crc.update(raw,4,4);
        for (int i = 0; i < 4; i++) raw[8 + i] = (byte)(crc.getValue() >>> (8 * i));
        return raw;
    }

    static byte[] realtime(boolean enable) {
        return command(3,enable ? 0 : 1,enable);
    }

    static long u32(byte[] raw, int i) {
        return u16(raw,i) | ((long)u16(raw,i+2) << 16);
    }

    static boolean supportedFirmware(byte[] raw, int sequence) {
        return raw.length == 84 && raw[4] == 36 && raw[6] == 7 && (raw[7] & 255) == sequence
                && raw[8] == 1 && u32(raw,10) == 41 && u32(raw,14) == 17
                && u32(raw,18) == 4 && u32(raw,22) == 0;
    }

    static Double charge(byte[] raw, int sequence) {
        if (raw.length < 15 || raw.length > 20 || raw[4] != 36 || raw[6] != 26
                || (raw[7] & 255) != sequence || raw[8] != 1 || u16(raw,9) > 1000) return null;
        return u16(raw,9) / 10.0;
    }

    static boolean burst(byte[] raw) {
        return (raw.length == 1928 && raw[4] == 43 && raw[5] == 10)
                || (raw.length == 1932 && raw[4] == 43 && raw[5] == 11);
    }

    // Preserve all accepted envelopes in the archive. An R11 envelope
    // alone does not establish that either optical block contains samples.
    static int activeBurstRevision(byte[] raw) {
        if (raw == null || !burst(raw) || u16(raw,15) >= 32768) return 0;
        if (raw[5] == 10) return 10;
        return raw[19] == 4 && raw[1294] == 2 && (raw[1295] & 255) == 200
                && (raw[18] == 50 || raw[1293] == 50) ? 11 : 0;
    }

    static boolean recent(byte[] raw, long nowMillis, long sinceMillis) {
        int offset;
        if ((raw.length == 28 || raw.length == 32) && raw[4] == 40) offset = 6;
        else if (burst(raw)) offset = 11;
        else return false;
        long sensorMillis = u32(raw,offset) * 1000;
        return sensorMillis >= sinceMillis && Math.abs(sensorMillis - nowMillis) <= 300000;
    }

    static Sample compact(byte[] raw) {
        if ((raw.length != 28 && raw.length != 32) || raw[4] != 40) return null;
        int bpm = raw[12] & 255;
        int count = raw[13] & 255;
        if (bpm < 30 || bpm > 240 || count > 4) return null;
        return new Sample(bpm, intervals(raw, 14, count, 1.0));
    }

    private static void appendMillisSeconds(StringBuilder sb, long millis) {
        long sec = millis / 1000;
        long ms = millis % 1000;
        if (ms < 0) { sec--; ms += 1000; }
        sb.append(sec).append('.');
        if (ms < 100) sb.append('0');
        if (ms < 10) sb.append('0');
        sb.append(ms);
    }

    /** Decode R10 motion (104 Hz 6-axis) or R11 optical (52 Hz 4-lane) into compact live JSON. */
    static String burstJson(byte[] raw, long millis) {
        int revision = activeBurstRevision(raw);
        if (revision == 10) {
            StringBuilder sb = new StringBuilder(4600);
            sb.append("{\"kind\":\"motion\",\"t\":");
            appendMillisSeconds(sb, millis);
            sb.append(",\"wave\":{");
            for (int k = 0; k < 6; k++) {
                if (k > 0) sb.append(',');
                sb.append('"').append(MOTION_KEYS[k]).append("\":[");
                double scale = k < 3 ? (1.0 / 4096.0) : (2000.0 / 32768.0);
                int base = MOTION_OFFSETS[k];
                for (int i = 0; i < 100; i++) {
                    if (i > 0) sb.append(',');
                    double val = s16(raw, base + i * 2) * scale;
                    sb.append(Math.round(val * 10000.0) / 10000.0);
                }
                sb.append(']');
            }
            sb.append("}}");
            return sb.toString();
        }
        if (revision == 11) {
            boolean hasAB = (raw[18] & 255) == 50;
            boolean hasCD = (raw[1293] & 255) == 50;
            StringBuilder sb = new StringBuilder(2600);
            sb.append("{\"kind\":\"optical\",\"t\":");
            appendMillisSeconds(sb, millis);
            sb.append(",\"wave\":{");
            for (int k = 0; k < 4; k++) {
                if (k > 0) sb.append(',');
                sb.append('"').append(OPTICAL_NAMES[k]).append("\":[");
                if (k < 2 ? hasAB : hasCD) {
                    int base = OPTICAL_OFFSETS[k];
                    for (int i = 0; i < 50; i++) {
                        if (i > 0) sb.append(',');
                        sb.append(s32(raw, base + i * 4));
                    }
                }
                sb.append(']');
            }
            sb.append("}}");
            return sb.toString();
        }
        return null;
    }

    private final byte[] frame = new byte[8196];
    private final CRC32 crc32 = new CRC32();
    private int used;
    private long faults;

    long faults() { return faults; }
    boolean complete() { return used == 0; }

    static int headerCrc(int low, int high) {
        return CRC8_TABLE[CRC8_TABLE[low] ^ high];
    }

    private int crc8() {
        return headerCrc(frame[1] & 255,frame[2] & 255);
    }

    // Bluetooth notifications can split or concatenate records independently of MTU.
    List<Sample> feed(byte[] chunk) {
        List<Sample> samples = new ArrayList<>();
        for (byte[] raw : frames(chunk)) {
            Sample sample = compact(raw);
            if (sample != null) samples.add(sample);
        }
        return samples;
    }

    List<byte[]> frames(byte[] chunk) {
        List<byte[]> frames = new ArrayList<>();
        if (chunk == null || chunk.length == 0) return frames;
        int offset = 0;
        while (offset < chunk.length) {
            if (used == 0) {
                while (offset < chunk.length && chunk[offset] != (byte)0xaa) { offset++; faults++; }
                if (offset >= chunk.length) break;
            }
            int take = Math.min(chunk.length - offset, frame.length - used);
            System.arraycopy(chunk, offset, frame, used, take);
            used += take;
            offset += take;
            while (used >= 4) {
                if (frame[0] != (byte)0xaa) {
                    int next = 1;
                    while (next < used && frame[next] != (byte)0xaa) next++;
                    faults += next;
                    drop(next);
                    continue;
                }
                int n = u16(frame, 1);
                if (n < 7 || n > 8192 || crc8() != (frame[3] & 255)) {
                    faults++;
                    drop(1);
                    continue;
                }
                if (used < n + 4) break;
                crc32.reset();
                crc32.update(frame, 4, n - 4);
                if (crc32.getValue() != u32(frame, n)) {
                    faults++;
                    drop(1);
                    continue;
                }
                byte[] raw = Arrays.copyOf(frame,n + 4);
                frames.add(raw);
                // Firmware 41.17.4.0 pads 7x244 + 228-byte bursts. Only
                // discard the measured trailer after both checksums match.
                boolean padded = used == 1936 && burst(raw);
                if (padded && chunk.length == 228) {
                    if (frame[n+4] == (byte)0xaa && u16(frame,n+5) >= 7
                            && u16(frame,n+5) <= 8192
                            && headerCrc(frame[n+5] & 255,frame[n+6] & 255) == (frame[n+7] & 255)) {
                        padded = false;
                    }
                } else if (padded) {
                    // Negotiated MTU may differ on the Pixel. Only allow
                    // literal zero fill for an otherwise unknown trailer.
                    for (int i = n+4; i < used; i++) if (frame[i] != 0) padded = false;
                }
                drop(padded ? 1936 : n + 4);
            }
        }
        return frames;
    }

    private void drop(int n) {
        used -= n;
        if (used > 0) System.arraycopy(frame, n, frame, 0, used);
    }
}
