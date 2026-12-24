package local.straplab.phone;

import java.util.function.BooleanSupplier;
import local.straplab.phone.RecorderStats.Count;

/** Monotonic time in ms. A high-rate interruption must not interrupt pulse. */
final class LiveGuard {
    static final long RETRY = 900_000;
    static final long HISTORY_SESSION = 90_000;
    private static final long CHARGE_FRESH = 180_000;
    private static final long CHARGE_POLL = 60_000;
    private final long started;
    private long updated, lastMotion, lastOptical, next, nextFirmware, nextCharge, compactDeadline;
    private long lastMeasurement, lastPulse, pulseEvidence;
    private long healthySince, pulseSince = -1;
    private long compactTick, compactAt;
    private boolean compactAdvancing;
    private int firmwareAttempts;
    private long verifiedThrough;
    private double level;
    private boolean vendor, motionSeen, opticalSeen;
    private long stableSince, radioFaults;
    private boolean balanced, keepHigh;
    private final RecorderStats stats;
    private static final long GAP_MS = 1_800;
    boolean supported;

    LiveGuard(long now, long cooldown) {
        this(now, cooldown, new RecorderStats(now));
    }

    LiveGuard(long now, long cooldown, RecorderStats stats) {
        this.stats = stats;
        started = now;
        lastMeasurement = lastPulse = now;
        next = now + Math.max(2_000, cooldown);
        level = -1;
    }

    // A definite rejection cannot have started this stream. On an exception
    // or an accepted write with a late/failed callback, retain stop intent.
    static boolean enable(BooleanSupplier persist, BooleanSupplier submit, Runnable undo) {
        if (persist.getAsBoolean() && submit.getAsBoolean()) return true;
        undo.run();
        return false;
    }

    boolean charge(long now, double percent, boolean fromVendor) {
        if (percent < 0 || percent > 100 || !Double.isFinite(percent)) return false;
        // Once the strap reports precise charge, a cached standard reading
        // (often 100%) must never extend its lifetime.
        if (vendor && !fromVendor) return false;
        if (fromVendor) {
            vendor = true;
            nextCharge = now + CHARGE_POLL;
        }
        level = percent;
        updated = now;
        return true;
    }

    // Do not interleave charge writes with a history transfer or receipt.
    // Reserve its entire 90 s budget plus 30 s for a dropped query and retry.
    boolean allowHistory(long now, boolean starting) {
        return level > 25 && (vendor || level != 100) && now - updated < CHARGE_FRESH
                && (!starting || now - updated <= CHARGE_FRESH - HISTORY_SESSION - 30_000);
    }

    boolean takeChargeQuery(long now) {
        if (now < nextCharge) return false;
        // A successful response restores the normal cadence. After a lost
        // precise reply, retry past its 10 s reply deadline, before expiry.
        nextCharge = now + (vendor && now - updated < CHARGE_FRESH ? 15_000 : CHARGE_POLL);
        return true;
    }

    boolean needStandardCharge() { return !vendor; }
    boolean starting(long now) { return now - started < 10_000; }

    // A missed reply must not silently disable waveforms for the entire link.
    // Leave room for the previous 10 s reply window. Never infer support.
    boolean takeFirmwareQuery(long now) {
        if (supported || firmwareAttempts >= 3 || now < nextFirmware) return false;
        nextFirmware = now + (firmwareAttempts++ == 0 ? 15_000 : 60_000);
        return true;
    }

    // R10/R11 can continue arriving after the separate compact stream stalls.
    // Only the compact subscription and its own packets may renew this timer.
    void expectCompact(long now) {
        checkGap(now, compactDeadline - 15_000, Count.LATCH_COMPACT);
        compactDeadline = now + 15_000;
    }

    int compactWait(long now) { return (int)Math.max(0,compactDeadline - now); }

    // Subscription time is not a measurement. Requiring two distinct
    // compact packets avoids arming the pending high-rate write on a link
    // that delivers one packet and then times out during startup.
    void compactFrame(long now, byte[] raw) {
        if (raw == null || (raw.length != 28 && raw.length != 32) || raw[4] != 40) {
            compactAt = -1;
            compactAdvancing = false;
            return;
        }
        expectCompact(now);
        int sub = (raw[10] & 255) | ((raw[11] & 255) << 8);
        long seconds = PulseDecoder.u32(raw, 6);
        if (seconds == 0 || sub >= 32768) {
            compactAt = -1;
            compactAdvancing = false;
            return;
        }
        long tick = seconds * 32768 + sub;
        // An older packet cannot lower the watermark. After a clock reversal
        // require two fresh ticks beyond the previous high before starting.
        if (tick < compactTick) {
            compactAt = -1;
            compactAdvancing = false;
            return;
        }
        if (tick == compactTick) return;
        compactAdvancing = compactTick > 0 && compactAt >= 0 && now >= compactAt
                && tick - compactTick <= 4L*32768 && now - compactAt <= 4_000;
        compactTick = tick;
        compactAt = now;
    }

    boolean compactReady(long now) {
        return compactAdvancing && now >= compactAt && now - compactAt <= 4_000;
    }

    // A compact frame reporting zero BPM says nothing about contact. Keep
    // the separate pulse deadline, even when other measurements are useful.
    void pulse(long now) {
        if (pulseSince < 0 || now - lastPulse > 4_000) pulseSince = now;
        lastMeasurement = lastPulse = now;
    }
    boolean measurementStalled(long now) { return now - lastMeasurement >= 60_000; }
    boolean pulseStalled(long now) { return now - lastPulse >= 60_000; }

    /** Whether the next read of saved strap history is due. After everything was
     * read, live pulse makes a long wait safe. Without it, saved readings are
     * what keeps the 60 s deadline above from ending a working connection. */
    boolean historyDue(long now, long ended, long delay, boolean watched) {
        if (delay == HistoryReader.CAUGHT_UP) {
            if (now - lastPulse >= 15_000) delay = 30_000;
            else if (watched) delay = 60_000;
        }
        return now - ended >= delay;
    }

    void historyVerified(long now, long stop, boolean recentPulse) {
        if (stop <= verifiedThrough) return; // lost receipt or replay
        verifiedThrough = stop;
        lastMeasurement = now;
        if (recentPulse && pulseStalled(now)) pulseEvidence = now;
    }

    // Keep an advancing sensor/history stream when compact is reporting
    // zeros. Fall back on a full measurement stall, or if recent verified
    // sensor seconds contradict the missing live pulse. Silence on the
    // compact transport still has its own independent 15 s deadline.
    boolean needsPulseFallback(long now) {
        return pulseStalled(now) && (measurementStalled(now)
                || (pulseEvidence > lastPulse && now - pulseEvidence < HISTORY_SESSION));
    }

    void startBursts(long now) {
        lastMotion = lastOptical = now;
        healthySince = now;
        motionSeen = opticalSeen = false;
        stableSince = now;
        balanced = keepHigh = false;
        stats.start(now);
    }

    // Detect a late packet even if it arrives between two watchdog checks.
    private void latch(Count reason) {
        if (!keepHigh) stats.count(reason);
        keepHigh = true;
    }

    private void checkGap(long now, long previous, Count reason) {
        if (now - previous <= GAP_MS) return;
        stableSince = now;
        if (balanced) latch(reason);
    }

    // A request is a hint to Android. Never change sampling or subscriptions.
    // Request high priority during transfers. A gap or parse fault while
    // balanced pins the rest of this high-rate run to high priority.
    void radio(long now, long faults, boolean transfer, BooleanSupplier high, BooleanSupplier normal) {
        checkGap(now, Math.min(compactDeadline - 15_000, Math.min(lastMotion, lastOptical)), Count.LATCH_POLL);
        if (faults != radioFaults) {
            radioFaults = faults;
            stableSince = now;
            if (balanced) latch(Count.LATCH_FAULT);
        }
        if (transfer) stableSince = now;
        if (balanced && (transfer || keepHigh)) {
            if (high.getAsBoolean()) balanced = false;
        } else if (!balanced && !transfer && !keepHigh && motionSeen && opticalSeen
                && now - stableSince >= 20_000) {
            balanced = normal.getAsBoolean();
            if (!balanced) latch(Count.LATCH_DENIED);
        }
        stats.poll(now, transfer);
    }

    boolean burst(long now, int revision) {
        if (revision == 10 || revision == 11) lastMeasurement = now;
        if (revision == 10) {
            if (!motionSeen || now - lastMotion > 4_000) healthySince = now;
            checkGap(now, lastMotion, Count.LATCH_MOTION);
            lastMotion = now;
            motionSeen = true;
        } else if (revision == 11) {
            if (!opticalSeen || now - lastOptical > 4_000) healthySince = now;
            checkGap(now, lastOptical, Count.LATCH_OPTICAL);
            lastOptical = now;
            opticalSeen = true;
        }
        if (earlyPending && earlyEnabled && motionSeen && opticalSeen
                && now - Math.min(lastPulse,Math.min(lastMotion,lastOptical)) <= 4_000) {
            stats.count(Count.EARLY_RECOVERED);
            earlyPending = earlyEnabled = false;
        }
        return motionSeen && opticalSeen;
    }

    private boolean earlyPending, earlyEnabled;

    void enableConfirmed() { if (earlyPending) earlyEnabled = true; }

    void endTrial() {
        if (earlyPending) stats.count(Count.EARLY_FAILED);
        earlyPending = earlyEnabled = false;
    }

    void pause(long now) {
        endTrial();
        next = now + RETRY;
    }

    /** While all three streams run, the strap sends pulse, motion and optics
     * together each second, about 20 ms apart. One write can save all three. */
    static final class Trio {
        static final long WAIT = 150;
        private boolean seen;
        private long optical;

        /** True if the rest of the group is on its way. Everything else, and
         * every packet without a recent optical one, is saved at once. */
        boolean more(byte[] raw, long now) {
            if (raw.length > 5 && raw[4] == 43 && raw[5] == 11) {
                seen = true;
                optical = now;
                return false;
            }
            return raw.length > 5 && (raw[4] == 40 || raw[4] == 43 && raw[5] == 10)
                    && seen && now >= optical && now - optical <= 3_000;
        }
    }

    // A disconnected link can leave the ordinary stop intents set even
    // after a long, healthy run. Nothing here survives process death or
    // changes the persisted fault deadline. Only the very next link can try.
    static final class DisconnectRetry {
        private String device;
        private long dropped, deadline, blockedUntil;
        private int stage;

        void clear() { device = null; stage = 0; }

        void disconnected(long now, String pin, long persisted, LiveGuard prior, boolean timeout) {
            clear();
            long oldest = Math.min(prior.lastPulse,Math.min(prior.lastMotion,prior.lastOptical));
            long latest = Math.max(prior.lastPulse,Math.max(prior.lastMotion,prior.lastOptical));
            // A supervision timeout can be delivered seconds after the last
            // intact set. Extend only for a common silence across all lanes.
            long allowance = timeout && latest-oldest <= GAP_MS ? 8_000 : 4_000;
            if (pin == null || now < blockedUntil || !prior.supported || !prior.vendor
                    || !prior.allowHistory(now,false) || !prior.motionSeen || !prior.opticalSeen
                    || oldest - prior.healthySince < 30_000 || prior.pulseSince < 0
                    || oldest - prior.pulseSince < 30_000 || now < latest || now-oldest > allowance)
                return;
            prior.stats.count(Count.EARLY_ARMED);
            device = pin;
            dropped = now;
            deadline = persisted;
            blockedUntil = now + RETRY;
            stage = 1;
        }

        void connecting(String pin, long persisted) {
            if (stage == 1 && device.equals(pin) && persisted == deadline) stage = 2;
            else clear();
        }

        void stopped(int operation, boolean ok) {
            if (ok && ((stage == 2 && operation == -63) || (stage == 3 && operation == -3))) stage++;
            else clear();
        }

        // A new history transfer can occupy the link for 90 s, outlasting
        // the entire trial. Only reserve the initial settling time after
        // BOTH confirmed stops. Never interrupt a transfer or grant a retry.
        boolean settling(long now, LiveGuard fresh) {
            return stage == 4 && fresh.started >= dropped && now >= fresh.started
                    && now - fresh.started < 20_000 && now - dropped <= 90_000
                    && now < fresh.next;
        }

        boolean tryResume(long now, LiveGuard fresh, boolean clean) {
            if (stage != 4) return false;
            if (!clean || now - dropped > 90_000 || fresh.started < dropped || now >= fresh.next) {
                clear();
                return false;
            }
            if (now - dropped < 15_000 || !fresh.supported || !fresh.vendor
                    || !fresh.allowHistory(now,false) || fresh.pulseSince < 0
                    || now - fresh.pulseSince < 5_000 || now - fresh.lastPulse > 4_000) return false;
            clear();
            fresh.next = now;
            fresh.earlyPending = true;
            fresh.stats.count(Count.EARLY_TRIALS);
            return true;
        }
    }

    private boolean ready(long now, boolean enoughSpace) {
        return enoughSpace && now >= next && now - updated <= CHARGE_FRESH && level > 25
                && (vendor || level != 100 || now - started >= 35_000);
    }

    // Numeric codes only, so no BLE identifiers or arbitrary text leave the phone.
    int sensorState(long now, boolean rawOn, boolean enoughSpace, boolean vendorLink,
                    boolean transferring) {
        if (!vendorLink) return 2;
        if (!enoughSpace) return 3;
        if (!supported) return 4;
        if (level < 0 || now-updated > CHARGE_FRESH) return 5;
        if (level <= (rawOn ? 20 : 25)) return 6;
        if (rawOn) return motionSeen && opticalSeen && now-Math.min(lastMotion,lastOptical) < 5000 ? 1 : 7;
        if (now < next) return 8;
        return transferring ? 9 : 10;
    }

    int retrySeconds(long now) {
        return (int)Math.max(0, (next-now+999)/1000);
    }

    boolean allow(long now, boolean rawOn, boolean enoughSpace) {
        if (!supported) return false;
        if (!rawOn) return ready(now,enoughSpace);
        return enoughSpace && now - updated <= CHARGE_FRESH && level > 20
                && now - Math.min(lastMotion,lastOptical) <= 25_000;
    }

    /** One fallback retry per sustained compact run, scoped to a recording lease.
     * A retry reconnects for compact pulse only. The new link must independently
     * verify firmware, charge, storage and cooldown before it can enable R10/R11. */
    static final class CompactRecovery {
        private long first, last, retryAt = Long.MAX_VALUE;
        private int samples;
        private boolean stable;
        private boolean triedEarly;

        void compact(long now) {
            if (stable) return;
            if (samples == 0 || now - last > 5_000) {
                first = now;
                samples = 0;
            }
            last = now;
            stable = ++samples >= 45 && now - first >= 60_000;
        }

        void fallback(long now) {
            fallback(now,false);
        }

        void fallback(long now, boolean enrolled) {
            // A single early interruption must not strand an enrolled phone
            // on passive pulse for the rest of the session. Bound this trial
            // independently of the retry after sustained compact operation.
            boolean early = !stable && enrolled && !triedEarly;
            if (early) triedEarly = true;
            retryAt = stable || early ? now + RETRY : Long.MAX_VALUE;
            stable = false;
            samples = 0;
        }

        boolean takeRetry(long now, RecordingMode mode, LiveGuard guard,
                          boolean enoughSpace, boolean pendingStops) {
            if (mode != RecordingMode.CONTROLS || now < retryAt || pendingStops
                    || !guard.ready(now,enoughSpace)) return false;
            retryAt = Long.MAX_VALUE;
            return true;
        }
    }
}
