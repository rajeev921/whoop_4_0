package local.straplab.phone;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.zip.CRC32;

/** Live measurements, charge and firmware checks only. One instance per characteristic. */
final class PulseDecoder {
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

    // Bluetooth SIG 0x2a37. Standard RR ticks are 1/1024 s, vendor RR uses ms.
    static Sample standard(byte[] bytes) {
        if (bytes == null || bytes.length < 2) return null;
        int flags = bytes[0] & 255;
        if ((flags & 6) == 4 || (flags & 0xe0) != 0) return null;
        int pos = (flags & 1) == 0 ? 2 : 3;
        if (bytes.length < pos) return null;
        int bpm = pos == 2 ? bytes[1] & 255 : u16(bytes, 1);
        if (bpm < 30 || bpm > 240) return null;
        if ((flags & 8) != 0) pos += 2;
        int remaining = bytes.length - pos;
        if (remaining < 0 || remaining > 64 || remaining % 2 != 0
                || ((flags & 16) != 0) != (remaining > 0)) return null;
        return new Sample(bpm, intervals(bytes, pos, remaining / 2, 1000.0 / 1024));
    }

    private static double[] intervals(byte[] bytes, int pos, int count, double scale) {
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

    private static long u32(byte[] raw, int i) {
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

    private final byte[] frame = new byte[8196];
    private int used;

    private int crc8() {
        int value = 0;
        for (int i = 1; i <= 2; i++) {
            value ^= frame[i] & 255;
            for (int j = 0; j < 8; j++) {
                value = ((value << 1) ^ ((value & 128) != 0 ? 7 : 0)) & 255;
            }
        }
        return value;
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
        if (chunk == null) return frames;
        for (byte value : chunk) {
            if (used == 0 && value != (byte)0xaa) continue;
            frame[used++] = value;
            while (used >= 4) {
                int n = u16(frame, 1);
                if (frame[0] != (byte)0xaa || n < 7 || n > 8192 || crc8() != (frame[3] & 255)) {
                    drop(1);
                    continue;
                }
                if (used < n + 4) break;
                CRC32 checksum = new CRC32();
                checksum.update(frame, 4, n - 4);
                if (checksum.getValue() != u32(frame,n)) {
                    drop(1);
                    continue;
                }
                frames.add(Arrays.copyOf(frame,n+4));
                drop(n + 4);
            }
        }
        return frames;
    }

    private void drop(int n) {
        used -= n;
        if (used > 0) System.arraycopy(frame, n, frame, 0, used);
    }
}
