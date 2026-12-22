package local.straplab.phone;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.zip.CRC32;
import local.straplab.phone.RecorderStats.Count;

/** One authenticated, post-ownership history session. No commands are exposed
 * to the UI or the network. A write failure always starts a fresh range read. */
final class HistoryReader {
    private static final int CAPACITY = 131072;
    private static final long PHASE_TIMEOUT = 15_000;
    static final class Grant {
        final long since;
        final int limit, cursor, pending, wrap, previous, next;

        Grant(long since, int limit, int cursor, int pending, int wrap, int previous, int next) {
            if (since < 1577836800000L || limit <= 0 || cursor <= limit || cursor >= CAPACITY
                    || wrap < 0 || (pending != 0 && (pending <= cursor || pending >= CAPACITY
                    || pending - cursor > 14)) || ((previous != 0 || next != 0)
                    && (previous <= limit || next <= previous || next - previous > 14 || next >= CAPACITY))) {
                throw new IllegalArgumentException("Invalid history enrollment");
            }
            this.since = since;
            this.limit = limit;
            this.cursor = cursor;
            this.pending = pending;
            this.wrap = wrap;
            this.previous = previous;
            this.next = next;
        }

        boolean sameArchive(Grant other) {
            return other != null && since == other.since && limit == other.limit && wrap == other.wrap;
        }

        boolean accepts(int page) {
            return page > limit && page < CAPACITY && (page == cursor || page == pending
                    || page == previous || page == next);
        }
    }

    static final class Item {
        final String channel;
        final byte[] raw;
        final long ms, sensorMs;
        final Integer bpm;
        final double[] rr;

        Item(String channel, byte[] raw, long ms) {
            this.channel = channel;
            this.raw = raw.clone();
            this.ms = ms;
            sensorMs = "history".equals(channel) ? u32(raw,11) * 1000 : 0;
            if (sensorMs != 0 && raw[5] == 24 && raw[55] != 0
                    && (raw[21] & 255) >= 30 && (raw[21] & 255) <= 240) {
                bpm = raw[21] & 255;
                rr = PulseDecoder.intervals(raw,23,raw[22] & 255,1.0);
            } else {
                bpm = null;
                rr = null;
            }
        }
    }

    static final class Batch {
        final Grant grant;
        final int start, stop;
        final List<Item> items;

        Batch(Grant grant, int start, int stop, List<Item> records, byte[] end, long received) {
            this.grant = grant;
            this.start = start;
            this.stop = stop;
            List<Item> copy = new ArrayList<>(records);
            byte[] marker = ByteBuffer.allocate(40).order(ByteOrder.LITTLE_ENDIAN)
                    .putInt(start).putInt(records.size()).put(end).array();
            copy.add(new Item("history-end", marker, received));
            items = Collections.unmodifiableList(copy);
        }

        // Only recent contact-qualified sensor seconds can contradict a
        // long run of empty compact frames. An old backlog is never live.
        boolean hasRecentPulse(long wallMillis) {
            long last = 0;
            int seconds = 0;
            for (Item item : items) {
                if (item.bpm != null && item.sensorMs >= wallMillis - 30_000
                        && item.sensorMs <= wallMillis && item.sensorMs > last) {
                    last = item.sensorMs;
                    if (++seconds >= 3) return true;
                }
            }
            return false;
        }
    }

    private enum Phase { CLOCK, RANGE, REQUEST, REPLY, START, BODY, SAVE, RECEIPT, CONFIRM, PAUSED }
    private Phase phase = Phase.CLOCK;
    private final List<Item> items = new ArrayList<>();
    final Grant grant;
    private int expected, sequence, cursor, samples, events;
    private long checkedHead;
    private long deadline, ready;
    private byte[] replay;
    private int replayStart;
    private Batch pending;
    private boolean handedOff;
    private String message = "History · checking strap clock";
    private long retryDelay;
    private final RecorderStats stats;

    HistoryReader(Grant grant) {
        this(grant, new RecorderStats(0));
    }

    HistoryReader(Grant grant, RecorderStats stats) {
        this.grant = grant;
        this.stats = stats;
        stats.count(Count.HISTORY);
    }

    String status() { return message; }
    boolean paused() { return phase == Phase.PAUSED; }
    long retryDelay() { return retryDelay; }
    boolean waitingForSave() { return phase == Phase.SAVE; }

    private static long u32(byte[] b, int i) {
        return PulseDecoder.u32(b,i);
    }

    private void pause(Count reason, String why, long delay) {
        if (!paused()) stats.count(reason);
        phase = Phase.PAUSED;
        message = "History · " + why;
        retryDelay = delay;
        items.clear();
        pending = null;
        expected = 0;
        deadline = 0;
    }

    void failed() { failed(Count.INTERRUPTED); }
    void failed(Count reason) { pause(reason,"interrupted · checking again",30_000); }

    private void invalid() { invalid(Count.OTHER_INVALID); }
    private void invalid(Count reason) { pause(reason,"unverified batch · retained on strap",60_000); }

    void checkTimeout(long now) {
        if (deadline != 0 && now > deadline) failed(Count.PHASE_TIMEOUT);
    }

    // Give each bounded step its own budget. A slow transfer must not
    // consume SQLite's independent readback time. Individual records and
    // unrelated traffic never extend the current phase or overall session.
    private void enter(Phase next, long now) {
        phase = next;
        deadline = now + PHASE_TIMEOUT;
    }

    // Only the verified branch can produce a receipt, exactly once. No user-
    // supplied storage position can be used as its payload.
    byte[] poll(int seq, long now) {
        checkTimeout(now);
        if (now < ready) return null;
        int code;
        switch (phase) {
            case CLOCK: code = 11; break;
            case RANGE: code = 34; break;
            case REQUEST: code = 22; break;
            case RECEIPT: code = 23; break;
            default: return null;
        }
        byte[] raw = new byte[code == 23 ? 20 : 12];
        raw[0] = (byte)0xaa;
        raw[1] = (byte)(raw.length - 4);
        raw[3] = (byte)PulseDecoder.headerCrc(raw[1] & 255,0);
        raw[4] = 35;
        raw[5] = (byte)seq;
        raw[6] = (byte)code;
        if (code == 23) {
            raw[7] = 1;
            byte[] marker = pending.items.get(pending.items.size()-1).raw;
            System.arraycopy(marker,25,raw,8,8);
            enter(Phase.CONFIRM,now);
        } else {
            expected = code;
            sequence = seq;
            enter(Phase.REPLY,now);
        }
        CRC32 crc = new CRC32();
        crc.update(raw,4,raw.length-8);
        for (int i=0; i<4; i++) raw[raw.length-4+i] = (byte)(crc.getValue() >>> (8*i));
        ready = now + 180;
        return raw;
    }

    void response(byte[] b, long received, long now) {
        checkTimeout(now);
        if (paused() || b.length < 13 || b[4] != 36) return;
        int code = b[6] & 255;
        if (code == 23) {
            // This firmware always reports sequence zero for the receipt.
            if (phase != Phase.CONFIRM || b[7] != 0 || b[8] != 1) { invalid(); return; }
            cursor = pending.stop;
            pending = null;
            enter(Phase.START,now);
            return;
        }
        if (phase != Phase.REPLY || code != expected || (b[7] & 255) != sequence) return;
        expected = 0;
        if (code == 22 && (b[8] == 1 || b[8] == 2)) {
            enter(Phase.START,now);
            message = "History · retrieving saved readings";
        } else if (code == 11 && b[8] == 1 && b.length == 24
                && Math.abs(u32(b,9)*1000 - received) <= 5000) {
            enter(Phase.RANGE,now);
        } else if (code == 34 && b[8] == 1 && b.length == 80) {
            long head = u32(b,18);
            int position = (int)u32(b,22);
            if (u32(b,26) != grant.wrap || u32(b,30) != CAPACITY || head >= CAPACITY
                    || position > head || (cursor != 0 ? position != cursor : !grant.accepts(position))) {
                pause(Count.RANGE_CHANGED,"range changed · sync with Mac",30_000);
            } else if (position == head) {
                pause(Count.CAUGHT_UP,"caught up",300_000);
            } else {
                cursor = position;
                checkedHead = head;
                enter(Phase.REQUEST,now);
            }
        } else invalid();
    }

    // Caller passes only complete checksum-verified frames, in transport order.
    void data(byte[] raw, long received, long now) {
        checkTimeout(now);
        if (paused() || raw[4] == 40 || raw[4] == 43) return;
        int type = raw[4] & 255;
        if (phase == Phase.START && type == 49 && raw[6] == 3) {
            pause(Count.END_TRANSFER,"end of transfer · checking again later",300_000);
            return;
        }
        if (phase == Phase.START && type == 49 && raw[6] == 1 && raw.length == 48) {
            enter(Phase.BODY,now);
            items.clear();
            samples = events = 0;
            return;
        }
        if (phase != Phase.BODY) {
            if (type != 48 && type != 50) invalid();
            return;
        }
        if (type == 49 && raw[6] == 2 && raw.length == 32) {
            finish(raw,received,now);
            return;
        }
        if (type == 47 && ((raw[5] == 24 && raw.length == 104 && (raw[22] & 255) <= 4)
                || (raw[5] == 25 && raw.length == 84)) && ++samples <= 128) {
            for (Item item : items) if (Arrays.equals(item.raw,raw)) { invalid(); return; }
        } else if (((type == 48 && raw.length >= 16 && raw.length <= 1932)
                || (type == 50 && raw.length == 72)) && ++events <= 128) {
            // Historical events are archived verbatim, separate from Health.
        } else { invalid(); return; }
        long t = u32(raw,type == 47 ? 11 : 8) * 1000;
        if (t < grant.since || t > received + 5000) { invalid(); return; }
        items.add(new Item(type == 47 ? "history" : "history-event",raw,received));
    }

    private byte[] digest(byte[] end) {
        try {
            MessageDigest d = MessageDigest.getInstance("SHA-256");
            d.update(end,17,8);
            for (Item item : items) {
                byte[] b = item.raw;
                if (b[4] == 47) d.update(b);
                else {
                    // Event sequence and CRC change on independent retransmission.
                    d.update(b[4]);
                    d.update(b,6,b.length-10);
                }
            }
            return d.digest();
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    private void finish(byte[] end, long received, long now) {
        int stop = (int)u32(end,17);
        int pages = stop - cursor;
        if (items.isEmpty() || stop <= cursor || stop > checkedHead || stop >= CAPACITY || u32(end,21) != grant.wrap
                || pages > 14 || samples > pages * 10
                || (events == 0 && samples <= 50 && pages > 5)
                || (events > 0 && pages > items.size())) {
            invalid(!items.isEmpty() && stop > cursor && stop > checkedHead ?
                    Count.HEAD_EXCEEDED : Count.OTHER_INVALID);
            return;
        }
        long[] last = {-1,-1};
        for (Item item : items) {
            if (item.raw[4] != 47) continue;
            int k = item.raw[5] - 24;
            long idx = u32(item.raw,7);
            if (last[k] >= 0 && idx != last[k]+1) { invalid(); return; }
            last[k] = idx;
        }
        // A dropped whole frame also has no CRC error. In particular, a
        // short nine-record page needs a second independent read. A new
        // regular-looking count cannot bypass an outstanding replay.
        if (replay != null || samples > 50 || samples != pages * 10) {
            byte[] signature = digest(end);
            if (replayStart != cursor || !Arrays.equals(replay,signature)) {
                stats.count(Count.REPLAY);
                boolean first = replay == null;
                replay = signature;
                replayStart = cursor;
                items.clear();
                phase = Phase.CLOCK;
                deadline = 0;
                ready = now + (first ? 3000 : 30000);
                message = "History · rechecking unusual batch";
                return;
            }
        }
        replay = null;
        pending = new Batch(grant,cursor,stop,items,end,received);
        handedOff = false;
        enter(Phase.SAVE,now);
        message = "History · verifying local copy";
    }

    Batch takeBatch() {
        if (phase != Phase.SAVE || handedOff) return null;
        handedOff = true;
        return pending;
    }

    boolean verified(Batch saved, boolean ok, long now) {
        checkTimeout(now);
        if (phase != Phase.SAVE || pending != saved || !handedOff) return false;
        if (!ok) {
            pause(Count.UNVERIFIED,"phone copy unverified · retained on strap",60_000);
            return false;
        }
        enter(Phase.RECEIPT,now);
        message = "History · saved on Pixel";
        return true;
    }
}
