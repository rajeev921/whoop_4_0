package local.straplab.phone;

import java.util.function.BooleanSupplier;

/** Monotonic time in ms. A high-rate interruption must not interrupt pulse. */
final class LiveGuard {
    static final long RETRY = 900_000;
    static final long HISTORY_SESSION = 90_000;
    private static final long CHARGE_FRESH = 180_000;
    private static final long CHARGE_POLL = 60_000;
    private final long started;
    private long updated, lastMotion, lastOptical, next, nextFirmware, nextCharge, compactDeadline;
    private long lastMeasurement, lastPulse, pulseEvidence;
    private int firmwareAttempts, verifiedThrough;
    private double level;
    private boolean vendor, motionSeen, opticalSeen;
    boolean supported;

    LiveGuard(long now, long cooldown) {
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

    // A missed reply must not silently disable waveforms for the entire link.
    // Leave room for the previous 10 s reply window. Never infer support.
    boolean takeFirmwareQuery(long now) {
        if (supported || firmwareAttempts >= 3 || now < nextFirmware) return false;
        nextFirmware = now + (firmwareAttempts++ == 0 ? 15_000 : 60_000);
        return true;
    }

    // R10/R11 can continue arriving after the separate compact stream stalls.
    // Only the compact subscription and its own packets may renew this timer.
    void expectCompact(long now) { compactDeadline = now + 15_000; }

    int compactWait(long now) { return (int)Math.max(0,compactDeadline - now); }

    // A compact frame reporting zero BPM says nothing about contact. Keep
    // the separate pulse deadline, even when other measurements are useful.
    void pulse(long now) { lastMeasurement = lastPulse = now; }
    boolean measurementStalled(long now) { return now - lastMeasurement >= 60_000; }
    boolean pulseStalled(long now) { return now - lastPulse >= 60_000; }

    void historyVerified(long now, int stop, boolean recentPulse) {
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
        motionSeen = opticalSeen = false;
    }

    boolean burst(long now, int revision) {
        if (revision == 10 || revision == 11) lastMeasurement = now;
        if (revision == 10) {
            lastMotion = now;
            motionSeen = true;
        } else if (revision == 11) {
            lastOptical = now;
            opticalSeen = true;
        }
        return motionSeen && opticalSeen;
    }

    void pause(long now) { next = now + RETRY; }

    private boolean ready(long now, boolean enoughSpace) {
        return enoughSpace && now >= next && now - updated <= CHARGE_FRESH && level > 25
                && (vendor || level != 100 || now - started >= 35_000);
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
