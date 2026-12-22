package local.straplab.phone;

import java.util.Arrays;
import java.util.HashSet;

/** Process counters only. No link, callbacks, raw frames, database or scheduler.
 * The hypothetical priority is never an input to LiveGuard. All times are elapsed ms. */
final class RecorderStats {
    enum Count {
        COMPACT, MOTION, OPTICAL, MATCHED,
        LATE_COMPACT, LATE_MOTION, LATE_OPTICAL,
        BREAK_COMPACT, BREAK_MOTION, BREAK_OPTICAL, INVALID_CLOCK, FAULTS,
        LATCH_COMPACT, LATCH_MOTION, LATCH_OPTICAL, LATCH_POLL, LATCH_FAULT, LATCH_DENIED,
        REQUEST_HIGH, REQUEST_BALANCED, DENIED, RUNS, RUN_ENDS, SYNC_RECENT_MS, EARLY_TRIALS,
        DISCONNECTS, TIMEOUT_DROPS, EARLY_ARMED, EARLY_RECOVERED, EARLY_FAILED,
        RUN_MS, HIGH_MS, BALANCED_MS, SHADOW_HIGH_MS, WOULD_LOWER_MS, WOULD_RAISE_MS,
        PROVISIONAL, RESOLVED, STALLS, TRANSFER_MS,
        HISTORY, CAUGHT_UP, END_TRANSFER, HEAD_EXCEEDED, REPLAY, PHASE_TIMEOUT,
        SESSION_TIMEOUT, RANGE_CHANGED, UNVERIFIED, OTHER_INVALID, INTERRUPTED,
        COMMITS, FRAMES, WRITE_ERRORS, STORAGE_CHECKS, REFRESHES, CHECKPOINTS,
        HISTORY_DATA, HISTORY_CURSOR, HISTORY_MOTION, SYNC_WRITES, ROLLUPS,
        REPAIRS, MAC_MOTION, COVERAGE_WRITES, DRIVE_GRANTS, DRIVE_SPENDS, DRIVE_RECEIPTS,
        ACCEPT_TIMEOUT, WIFI_RETRIES, SYNC, UP_BYTES, DOWN_BYTES, SYNC_ERRORS
    }

    static final class Sample {
        final long[] counts;
        final long elapsed;
        final int tx, rx, lastTx, lastRx;
        final long phyReports;
        Sample(long[] counts, long elapsed, int tx, int rx, int lastTx, int lastRx, long phyReports) {
            this.counts = counts;
            this.elapsed = elapsed;
            this.tx = tx;
            this.rx = rx;
            this.lastTx = lastTx;
            this.lastRx = lastRx;
            this.phyReports = phyReports;
        }
        long get(Count key) { return counts[key.ordinal()]; }
    }

    private final long[] totals = new long[Count.values().length];
    // The preview decoder sleeps outside Sensor. Retain clock metadata only,
    // independently of that decoder and the three-way power comparison.
    // 120 s at the observed 1.04 packets/s fits with delivery jitter to spare.
    private static final int CAPACITY = 160;
    private final long[][] ticks = new long[2][CAPACITY], seenAt = new long[2][CAPACITY];
    private final int[] writeAt = new int[2];

    static final class SensorWindow {
        int motion, optical, pairs;
        long motionAge = -1, opticalAge = -1;
    }

    synchronized SensorWindow sensorWindow(long now) {
        SensorWindow out = new SensorWindow();
        HashSet<Long> motion = new HashSet<>(), optical = new HashSet<>();
        for (int i = 0; i < CAPACITY; i++) {
            long m = now - seenAt[0][i], o = now - seenAt[1][i];
            if (ticks[0][i] > 0 && m >= 0) {
                if (m < 120_000) motion.add(ticks[0][i]);
                if (out.motionAge < 0 || m < out.motionAge) out.motionAge = m;
            }
            if (ticks[1][i] > 0 && o >= 0) {
                if (o < 120_000) optical.add(ticks[1][i]);
                if (out.opticalAge < 0 || o < out.opticalAge) out.opticalAge = o;
            }
        }
        out.motion = motion.size();
        out.optical = optical.size();
        motion.retainAll(optical);
        out.pairs = motion.size();
        return out;
    }
    private final long origin;
    private long lastSync = -1;
    private long lockBase = -1;
    private static final long RECENT_MS = 15_000;
    private int tx, rx, lastTx, lastRx;
    private long phyReports;

    RecorderStats(long origin) { this.origin = origin; }

    synchronized void count(Count key) { totals[key.ordinal()]++; }

    synchronized void committed(int size) {
        count(Count.COMMITS);
        totals[Count.FRAMES.ordinal()] += size;
    }

    // Measure the union of the 15 s windows following successful exchanges.
    // No poll or wakeup. Samples at both lock boundaries clip partial windows.
    private long recent(long now) {
        return lastSync < 0 ? 0 : Math.min(RECENT_MS, Math.max(0, now - lastSync));
    }

    synchronized void synced(long now, int up, int down) {
        totals[Count.SYNC_RECENT_MS.ordinal()] += recent(now);
        if (lockBase < 0) lockBase = totals[Count.SYNC_RECENT_MS.ordinal()];
        lastSync = Math.max(lastSync, now);
        count(Count.SYNC);
        totals[Count.UP_BYTES.ordinal()] += up;
        totals[Count.DOWN_BYTES.ordinal()] += down;
    }

    synchronized void phy(int transmit, int receive) {
        tx = transmit;
        rx = receive;
        if (tx > 0 && rx > 0) {
            lastTx = tx;
            lastRx = rx;
            phyReports++;
        }
    }

    // Collect only a copy under the counter lock. Never format JSON on the BLE looper.
    synchronized Sample sample(long now) {
        long[] copy = totals.clone();
        copy[Count.SYNC_RECENT_MS.ordinal()] += recent(now);
        account(copy, now);
        return new Sample(copy, Math.max(0, now - origin), tx, rx, lastTx, lastRx, phyReports);
    }

    // Coverage begins at the first successful exchange *inside* this lock.
    // Discard the tail from before lock, even if another reply overlaps it.
    synchronized Sample lockSample(long now, boolean begin) {
        if (begin) lockBase = -1;
        Sample value = sample(now);
        int i = Count.SYNC_RECENT_MS.ordinal();
        value.counts[i] = lockBase < 0 ? 0 : Math.max(0, value.counts[i] - lockBase);
        return value;
    }

    private static final Count[] FRAMES = {Count.COMPACT, Count.MOTION, Count.OPTICAL};
    private static final Count[] LATE = {Count.LATE_COMPACT, Count.LATE_MOTION, Count.LATE_OPTICAL};
    private static final Count[] BREAKS = {Count.BREAK_COMPACT, Count.BREAK_MOTION, Count.BREAK_OPTICAL};
    private static final int UNKNOWN = 0, HIGH = 1, BALANCED = 2;
    private static final long LATE_MS = 1_800, STALL_MS = 4_000;
    private boolean running, shadowHigh, holdHigh, provisional, stalled, transferring;
    private int requested, recoveries;
    private long accounted, stableSince, lastMatch;
    private final long[] arrival = new long[3], clock = new long[3], index = new long[3];
    // Small ring per stream allows the callbacks for adjacent ticks to interleave.
    private final long[][] recent = new long[3][8];
    private final int[] next = new int[3];

    synchronized void start(long now) {
        stop(now);
        count(Count.RUNS);
        running = shadowHigh = true;
        holdHigh = false;
        provisional = stalled = transferring = false;
        requested = UNKNOWN;
        recoveries = 0;
        accounted = stableSince = now;
        lastMatch = -1;
        Arrays.fill(arrival, now);
        Arrays.fill(clock, 0);
        for (long[] stream : recent) Arrays.fill(stream, 0);
    }

    synchronized void stop(long now) {
        if (running) count(Count.RUN_ENDS);
        accrue(now);
        running = false;
    }

    private void account(long[] output, long now) {
        if (!running || now <= accounted) return;
        long ms = now - accounted;
        output[Count.RUN_MS.ordinal()] += ms;
        if (transferring) output[Count.TRANSFER_MS.ordinal()] += ms;
        if (shadowHigh) output[Count.SHADOW_HIGH_MS.ordinal()] += ms;
        if (requested == HIGH) {
            output[Count.HIGH_MS.ordinal()] += ms;
            if (!shadowHigh) output[Count.WOULD_LOWER_MS.ordinal()] += ms;
        } else if (requested == BALANCED) {
            output[Count.BALANCED_MS.ordinal()] += ms;
            if (shadowHigh) output[Count.WOULD_RAISE_MS.ordinal()] += ms;
        }
    }

    private void accrue(long now) {
        account(totals, now);
        accounted = Math.max(accounted, now);
    }

    synchronized void priority(long now, boolean high, boolean accepted) {
        if (!running) return;
        accrue(now);
        count(high ? Count.REQUEST_HIGH : Count.REQUEST_BALANCED);
        if (accepted) requested = high ? HIGH : BALANCED;
        else {
            count(Count.DENIED);
            provisional = false;
            holdHigh = shadowHigh = true;
        }
    }

    private void protect(long now, boolean damaged) {
        accrue(now);
        if (damaged && !shadowHigh && ++recoveries >= 3) holdHigh = true;
        provisional = false;
        shadowHigh = true;
        stableSince = now;
    }

    private void stall(long now) {
        if (!stalled) count(Count.STALLS);
        stalled = true;
        protect(now, false);
    }

    synchronized void transferEnded(long now) {
        if (!running || !transferring) return;
        accrue(now);
        transferring = false;
    }

    // A watch tick can arrive between delayed callbacks. Defer a downshift
    // until a full match. Only a confirmed stall restarts the stability timer.
    synchronized void poll(long now, boolean transfer) {
        if (!running) return;
        if (!transfer) transferEnded(now);
        if (transfer || holdHigh || lastMatch < 0) {
            protect(now, false);
            transferring = transfer;
            return;
        }
        long oldest = lastMatch;
        for (int i = 0; i < 3; i++) {
            oldest = Math.min(oldest, arrival[i]);
        }
        if (now - oldest > STALL_MS) {
            stall(now);
            return;
        }
        if (now - oldest > LATE_MS) {
            if (!provisional) count(Count.PROVISIONAL);
            provisional = true;
            return;
        }
        if (now - stableSince >= 20_000) {
            accrue(now);
            shadowHigh = false;
        }
    }

    synchronized void fault(long now, long delta) {
        if (!running || delta <= 0) return;
        totals[Count.FAULTS.ordinal()] += delta;
        protect(now, true);
    }

    private boolean seen(int lane, long tick) {
        for (long prior : recent[lane]) if (prior == tick) return true;
        return false;
    }

    // Only the confirmed compact and active R10/R11 layouts enter this path.
    synchronized void frame(long now, int revision, byte[] raw) {
        if (!running) return;
        int lane = revision == 0 ? 0 : revision == 10 ? 1 : 2;
        int offset = lane == 0 ? 6 : 11;
        if (raw == null || raw.length < offset + 6) { invalid(now); return; }
        int sub = (raw[offset+4] & 255) | ((raw[offset+5] & 255) << 8);
        long sec = PulseDecoder.u32(raw, offset);
        if (sec == 0 || sub >= 32768) { invalid(now); return; }
        long tick = sec * 32768 + sub;
        long idx = lane == 0 ? 0 : PulseDecoder.u32(raw, 7);
        count(FRAMES[lane]);
        if (clock[lane] != 0) {
            long delta = tick - clock[lane];
            // Same 0.85–1.10 s interval as evidence.paired, including u32 wrap.
            if (delta < 27853 || delta > 36044 ||
                    (lane != 0 && ((idx - index[lane]) & 0xffffffffL) != 1)) {
                count(BREAKS[lane]);
                protect(now, true);
            } else if (now - arrival[lane] > LATE_MS) {
                count(LATE[lane]);
                if (now - arrival[lane] > STALL_MS) stall(now);
            }
        }
        clock[lane] = tick;
        index[lane] = idx;
        arrival[lane] = now;
        if (!seen(lane, tick)) {
            if (lane > 0) {
                int k = lane - 1, i = writeAt[k];
                ticks[k][i] = tick;
                seenAt[k][i] = now;
                writeAt[k] = (i + 1) % CAPACITY;
            }
            if (seen((lane+1)%3, tick) && seen((lane+2)%3, tick)) {
                count(Count.MATCHED);
                if (lastMatch >= 0 && now - lastMatch > STALL_MS) stall(now);
                if (provisional) count(Count.RESOLVED);
                provisional = stalled = false;
                lastMatch = now;
            }
            recent[lane][next[lane]++ & 7] = tick;
        }
    }

    synchronized void invalid(long now) {
        if (!running) return;
        count(Count.INVALID_CLOCK);
        protect(now, true);
    }
}
