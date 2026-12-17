package local.straplab.phone;

/** Radio-free pulse watchdog regression checks. */
public final class RecorderRecoveryTest {
    private static void check(boolean value) {
        if (!value) throw new AssertionError();
    }

    private static void enableFailure() {
        boolean[] intent = new boolean[1];
        Runnable cancel = () -> intent[0] = false;
        // A failed preference commit can still leave an in-memory marker.
        check(!LiveGuard.enable(() -> { intent[0] = true; return false; },
                () -> { throw new AssertionError(); }, cancel));
        check(!intent[0]);
        check(!LiveGuard.enable(() -> intent[0] = true, () -> false, cancel));
        check(!intent[0]);
        check(LiveGuard.enable(() -> intent[0] = true, () -> true, cancel));
        check(intent[0]); // queued, including failed or absent callbacks
        intent[0] = false;
        try {
            LiveGuard.enable(() -> intent[0] = true, () -> { throw new IllegalStateException(); }, cancel);
            throw new AssertionError();
        } catch (IllegalStateException ambiguous) {
            check(intent[0]);
        }
    }

    private static void reservedCharge() {
        LiveGuard guard = new LiveGuard(0,0);
        guard.supported = true;
        check(!guard.allowHistory(0,true) && guard.takeChargeQuery(0));
        guard.charge(0,100,false);
        check(!guard.allowHistory(0,true));
        guard.charge(0,25,true);
        check(!guard.allowHistory(0,true) && !guard.allowHistory(0,false));
        guard.charge(1_000,80,true);
        check(guard.allowHistory(61_000,true));
        check(!guard.allowHistory(61_001,true));
        long end = 61_000 + LiveGuard.HISTORY_SESSION;
        check(guard.allowHistory(end,false));
        check(guard.takeChargeQuery(end));
        check(!guard.takeChargeQuery(end + 14_999));
        check(guard.takeChargeQuery(end + 15_000)); // first reply lost
        check(!guard.allowHistory(end + 15_000,true));
        check(!guard.allowHistory(end + 30_000,false)); // no extension without a reading
        guard.charge(end + 30_001,80,true);
        check(guard.allowHistory(end + 30_001,true));
        check(!guard.takeChargeQuery(end + 90_000));
        check(guard.takeChargeQuery(end + 90_001));
    }

    private static void missingPulse() {
        LiveGuard guard = new LiveGuard(0,0);
        for (long t = 0; t <= 900_000; t += 1_000) {
            guard.expectCompact(t);
            guard.burst(t,10);
            guard.burst(t,11);
            check(!guard.needsPulseFallback(t));
        }
        // Backlog progress defers a fallback, never invents a pulse.
        guard.historyVerified(905_000,100,false);
        guard.historyVerified(926_000,100,true); // replay cannot fake progress
        check(guard.pulseStalled(964_999) && !guard.needsPulseFallback(964_999));
        guard.expectCompact(965_000);
        check(guard.needsPulseFallback(965_000));
        guard.burst(965_001,10);
        guard.historyVerified(965_002,101,true);
        check(guard.needsPulseFallback(965_002)); // recent beats contradict zeros
        guard.pulse(965_003);
        guard.burst(1_025_003,10);
        check(guard.pulseStalled(1_025_003) && !guard.needsPulseFallback(1_025_003));
        LiveGuard idle = new LiveGuard(100,0);
        idle.expectCompact(60_100);
        check(!idle.needsPulseFallback(60_099) && idle.needsPulseFallback(60_100));
    }

    public static void main(String[] args) {
        enableFailure();
        reservedCharge();
        missingPulse();
        // Fresh compact envelopes and both waveforms, but no usable BPM.
        LiveGuard guard = new LiveGuard(73_000, 0);
        guard.startBursts(73_000);
        for (long t = 73_000; t <= 134_000; t += 1_000) {
            guard.expectCompact(t);
            guard.burst(t, 10);
            guard.burst(t, 11);
            check(guard.compactWait(t) == 15_000);
            check(!guard.measurementStalled(t));
            check(guard.pulseStalled(t) == (t >= 133_000));
        }

        // A genuine pulse renews the heart-rate deadline, independently of
        // whether either raw channel, charge or transport reports continue.
        guard.pulse(134_001);
        check(!guard.pulseStalled(194_000));
        guard.charge(194_000, 80, true);
        guard.burst(194_001, 10);
        guard.expectCompact(194_001);
        check(guard.pulseStalled(194_001));
        check(!guard.measurementStalled(194_001));
        guard.pulse(194_002);
        check(!guard.pulseStalled(194_002));
        System.out.println("Pulse, raw and transport liveness, history charge reserve, rejected vs uncertain writes and recovery passed");
    }
}
