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

    // Saved history alone must keep a link with zero BPM and no bursts alive,
    // wherever in the long wait the pulse disappears. Watchdog every 2 s,
    // first batch verified 6 s after a start, 15 s of silence at the end.
    private static void calmHistory() {
        for (int lost = 200_000; lost < 520_000; lost += 1_000) for (int watched = 0; watched < 2; watched++) {
            LiveGuard guard = new LiveGuard(0,0);
            long ended = 0, delay = 10_000, started = -1, first = -1, stop = 0;
            int calm = 0;
            for (long t = 0; t <= lost + 900_000; t += 1_000) {
                if (t < lost) guard.pulse(t);
                if (started >= 0 && t == started + 6_000) guard.historyVerified(t,++stop,false);
                if (started >= 0 && t == started + 22_000) {
                    started = -1;
                    ended = t;
                    delay = HistoryReader.CAUGHT_UP;
                }
                if (t % 2_000 != 0 || started >= 0) continue;
                check(!guard.needsPulseFallback(t));
                if (guard.historyDue(t,ended,delay,watched == 1)) {
                    started = t;
                    if (t < lost) calm++;
                    else if (first < 0) first = t;
                }
            }
            check(first >= 0 && first - lost <= 54_000);
            check(watched == 1 ? calm >= 3 : calm <= 2);
        }
        LiveGuard guard = new LiveGuard(0,0);
        guard.pulse(400_000);
        check(!guard.historyDue(400_000,100_001,300_000,false) && guard.historyDue(400_000,100_000,300_000,false));
        check(guard.historyDue(400_000,340_000,300_000,true) && !guard.historyDue(400_000,340_001,300_000,true));
        // Waits after a fault are never shortened.
        check(!guard.historyDue(420_000,370_000,60_000,true));
    }

    private static byte[] packet(int type, int revision) {
        byte[] raw = new byte[28];
        raw[4] = (byte)type;
        raw[5] = (byte)revision;
        return raw;
    }

    private static void trio() {
        byte[] pulse = packet(40,0), motion = packet(43,10), optical = packet(43,11), battery = packet(36,26);
        LiveGuard.Trio group = new LiveGuard.Trio();
        // Pulse only, or motion only: nobody may wait for a packet that never comes.
        for (long t = 0; t < 10_000; t += 1_000) check(!group.more(pulse,t) && !group.more(motion,t + 10));
        check(!group.more(optical,10_020));
        for (long t = 11_000; t < 60_000; t += 1_000) {
            check(group.more(pulse,t) && group.more(motion,t + 10));
            check(!group.more(battery,t + 12) && !group.more(optical,t + 20));
        }
        // Optics stopped: the wait ends after three seconds.
        check(group.more(pulse,62_020) && !group.more(pulse,62_021) && !group.more(motion,63_000));
        check(!group.more(new byte[]{0,75},59_030)); // standard pulse
    }

    private static void powerPolicy() {
        LiveGuard guard = new LiveGuard(0, 0);
        check(guard.starting(9_999) && !guard.starting(10_000));
        check(guard.needStandardCharge());
        guard.charge(0, 60, false);
        check(guard.needStandardCharge());
        guard.charge(0, 50, true);
        check(!guard.needStandardCharge() && guard.takeChargeQuery(60_000));
        int[] requests = new int[2];
        java.util.function.BooleanSupplier high = () -> ++requests[0] > 0;
        java.util.function.BooleanSupplier normal = () -> ++requests[1] > 0;
        guard.startBursts(0);
        for (long t = 0; t <= 60_000; t += 1_000) {
            guard.expectCompact(t);
            guard.burst(t, 10);
            guard.burst(t, 11);
            guard.radio(t, 0, t >= 25_000 && t <= 30_000, high, normal);
            check(requests[0] == (t < 25_000 ? 0 : 1));
            check(requests[1] == (t < 20_000 ? 0 : t < 50_000 ? 1 : 2));
        }
        // Even a recovered optical gap between watchdog polls latches high.
        for (long t = 61_000; t <= 90_000; t += 1_000) {
            guard.expectCompact(t);
            guard.burst(t, 10);
            if (t != 61_000) guard.burst(t, 11);
            if (t % 2_000 == 0) guard.radio(t, 0, false, high, normal);
        }
        check(requests[0] == 2 && requests[1] == 2);
        guard.startBursts(91_000);
        for (long t = 91_000; t <= 115_000; t += 1_000) {
            guard.expectCompact(t);
            guard.burst(t, 10);
            guard.burst(t, 11);
            guard.radio(t, t >= 113_000 ? 1 : 0, false, high, normal);
        }
        check(requests[0] == 3 && requests[1] == 3);
        guard.startBursts(116_000);
        for (long t = 116_000; t <= 150_000; t += 1_000) {
            guard.expectCompact(t);
            guard.burst(t, 10);
            guard.burst(t, 11);
            guard.radio(t, 1, false, high, () -> { requests[1]++; return false; });
        }
        check(requests[0] == 3 && requests[1] == 4);
    }

    private static void disconnects() {
        // Prior healthy run, then a link gap like the observed ~23 s gap.
        // Each case changes just one precondition. The normal deadline stays.
        for (int fault=0; fault<=16; fault++) {
            LiveGuard.DisconnectRetry trial = new LiveGuard.DisconnectRetry();
            LiveGuard old = new LiveGuard(0,0);
            old.supported = true;
            old.charge(0,70,true);
            old.startBursts(0);
            for (int t=0; t<=40_000; t+=1_000) {
                if (fault != 1 || t < 35_000) old.burst(t,10);
                if (fault != 2 || t != 25_000 && (t < 26_000 || t > 30_000)) old.burst(t,11);
                if (fault != 3 || t < 35_000) old.pulse(t);
            }
            if (fault == 4) old.charge(40_000,25,true);
            old.pause(40_000);
            trial.disconnected(40_000,"selected",500,old,false);
            trial.connecting(fault == 5 ? "other" : "selected",fault == 6 ? 501 : 500);
            if (fault == 7) trial.connecting("selected",500);
            if (fault != 8) trial.stopped(-63,fault != 9);
            trial.stopped(-3,fault != 10);
            long at = fault == 11 ? 140_000 : 63_000;
            RecorderStats stats = new RecorderStats(at);
            LiveGuard next = new LiveGuard(at,940_000-at,stats);
            next.supported = fault != 12;
            next.charge(at,fault == 13 ? 25 : 70,fault != 14);
            for (long t=at; t<=at+6_000; t+=1000) {
                if (fault != 15) next.pulse(t);
                if (t < at+5_000) check(!trial.tryResume(t,next,fault != 16));
            }
            check(trial.tryResume(at+6_000,next,true) == (fault == 0));
            check(next.allow(at+6_000,false,true) == (fault == 0));
            if (fault != 0) check(next.retrySeconds(at+6_000) == (934_000-at)/1000);
            check(!trial.tryResume(at+6_000,next,true));
            check(stats.sample(at+6_000).get(RecorderStats.Count.EARLY_TRIALS) == (fault == 0 ? 1 : 0));
            if (fault == 0) {
                // A second disconnect within the hard cooldown gets no exception.
                next.pause(at+6_000);
                trial.disconnected(40_001,"selected",501,old,false);
                trial.connecting("selected",501);
                trial.stopped(-63,true);
                trial.stopped(-3,true);
                check(!trial.tryResume(at+6_000,next,true));
            }
        }
    }

    private static void historyRace() {
        // A new link starts 5 s after a clean drop. History is due after
        // another 10 s but only 3 s of fresh pulse has arrived. A full
        // transfer would occupy the remaining 75 s of the one-shot window.
        for (int scenario=0; scenario<4; scenario++) {
            LiveGuard old = new LiveGuard(0,0);
            old.supported = true;
            old.charge(0,70,true);
            old.startBursts(0);
            for (int i=0; i<=40000; i+=1000) {
                old.pulse(i);
                old.burst(i,10);
                old.burst(i,11);
            }
            LiveGuard.DisconnectRetry trial = new LiveGuard.DisconnectRetry();
            trial.disconnected(40000,"selected",500,old,true);
            trial.connecting("selected",500);
            trial.stopped(-63,true);
            trial.stopped(-3,scenario!=1);
            LiveGuard fresh = new LiveGuard(45000,895000);
            fresh.supported = true;
            fresh.charge(51000,70,true);
            for (int i=52000; i<=55000; i+=1000) fresh.pulse(i);
            check(fresh.allowHistory(55000,true));
            check(!trial.tryResume(55000,fresh,scenario!=2));
            check(trial.settling(55000,fresh)==(scenario==0 || scenario==3));
            check(fresh.retrySeconds(55000)==885);
            if (scenario!=3) {
                fresh.pulse(57000);
                check(trial.tryResume(57000,fresh,true)==(scenario==0));
                check(!trial.settling(57000,fresh));
            } else {
                check(!trial.settling(65000,fresh));
                check(!trial.tryResume(65000,fresh,true));
                check(fresh.allowHistory(65000,true));
                check(!trial.tryResume(131000,fresh,true));
                check(fresh.retrySeconds(131000)==809);
            }
        }
    }

    private static void supervisionTimeouts() {
        for (int delay : new int[]{4000,4001,6000,8000,8001}) {
            for (int scenario=0; scenario<5; scenario++) {
                boolean timeout = scenario != 0;
                LiveGuard old = new LiveGuard(0,0);
                old.supported = true;
                old.charge(0,70,true);
                old.startBursts(0);
                for (int t=0; t<=40_000; t+=1_000) {
                    old.pulse(t);
                    old.burst(t,10);
                    if (scenario != 2 || t<=37_000) old.burst(t,11);
                }
                LiveGuard.DisconnectRetry trial = new LiveGuard.DisconnectRetry();
                trial.disconnected(40_000+delay,"selected",501,old,timeout);
                trial.connecting("selected",501);
                trial.stopped(-63,true);
                trial.stopped(-3,true);
                RecorderStats stats = new RecorderStats(70_000);
                LiveGuard fresh = new LiveGuard(70_000,870_000,stats);
                fresh.supported = true;
                fresh.charge(70_000,70,true);
                for (int t=70_000; t<=76_000; t+=1000) fresh.pulse(t);
                boolean ok = scenario != 2 && delay <= (timeout ? 8000 : 4000);
                check(trial.tryResume(76_000,fresh,true)==ok);
                if (!ok) {
                    check(fresh.retrySeconds(76_000)==864);
                    continue;
                }
                fresh.startBursts(76_000);
                if (scenario!=3) fresh.enableConfirmed();
                fresh.burst(76_100,10);
                if (scenario!=4) fresh.burst(76_200,11);
                fresh.burst(76_300,10);
                fresh.pause(76_400);
                fresh.endTrial();
                RecorderStats.Sample sample=stats.sample(76_500);
                check(sample.get(RecorderStats.Count.EARLY_RECOVERED)==(scenario<3?1:0));
                check(sample.get(RecorderStats.Count.EARLY_FAILED)==(scenario<3?0:1));
            }
        }
    }

    private static byte[] compact(long ticks) {
        byte[] raw = new byte[28];
        raw[4] = 40;
        long seconds = ticks/32768;
        for (int i=0; i<4; i++) raw[6+i] = (byte)(seconds >> (8*i));
        raw[10] = (byte)ticks;
        raw[11] = (byte)((ticks%32768)>>8);
        return raw; // Zero BPM is still a valid transport packet.
    }

    private static void startup() {
        long t = 1_798_000_000L*32768;
        LiveGuard guard = new LiveGuard(0,0);
        guard.supported = true;
        guard.charge(0,70,true);
        guard.expectCompact(1000);
        guard.compactFrame(2000,compact(t));
        check(guard.allow(2000,false,true) && !guard.compactReady(2000));
        guard.compactFrame(3000,compact(t));
        check(!guard.compactReady(3000) && !guard.compactReady(8000));
        // The next link starts over. The first valid packet cannot borrow
        // the prior link's clock or count the subscription as a packet.
        LiveGuard fresh = new LiveGuard(14000,0);
        fresh.supported = true;
        fresh.charge(14000,70,true);
        fresh.compactFrame(14500,compact(t+12*31504));
        check(!fresh.compactReady(14500));
        fresh.compactFrame(15461,compact(t+13*31504));
        check(fresh.compactReady(15461) && !fresh.allow(15461,false,true));
        check(fresh.compactReady(16000) && fresh.allow(16000,false,true));
        check(!fresh.compactReady(19462));
        fresh.compactFrame(20500,compact(t+18*31504));
        check(!fresh.compactReady(20500));
        fresh.compactFrame(20500,compact(t+19*31504));
        check(fresh.compactReady(20500)); // two packets delivered together
        fresh.compactFrame(21500,compact(t+18*31504));
        check(!fresh.compactReady(21500));
        fresh.compactFrame(22500,compact(0));
        check(!fresh.compactReady(22500));
        fresh.compactFrame(23500,compact(t+20*31504));
        check(!fresh.compactReady(23500));
        fresh.compactFrame(24500,compact(t+21*31504));
        fresh.pause(24500);
        check(fresh.compactReady(24500) && !fresh.allow(24500,false,true));
        check(fresh.retrySeconds(24500)==900);
    }

    private static void startupEvidence() {
        long clock = 1_798_000_000L*32768;
        LiveGuard link = new LiveGuard(0,0);
        link.compactFrame(1000,compact(clock+31504));
        link.compactFrame(2000,compact(clock));
        link.compactFrame(3000,compact(clock+31504));
        check(!link.compactReady(3000));
        link.compactFrame(4000,compact(clock+63008));
        check(!link.compactReady(4000));
        link.compactFrame(5000,compact(clock+94512));
        check(link.compactReady(5000));
        int remaining = link.compactWait(5000);
        for (byte[] bad : new byte[][]{null,new byte[0],new byte[11],new byte[28]}) {
            link.compactFrame(5100,bad);
            check(!link.compactReady(5100) && link.compactWait(5100)==remaining-100);
        }
        for (int late : new int[]{10,11}) {
            for (int elapsed : new int[]{30_000,33_000,34_000}) {
                LiveGuard prior = new LiveGuard(0,0);
                prior.supported = true;
                prior.charge(0,70,true);
                prior.startBursts(0);
                for (int i=0; i<=elapsed; i+=1000) {
                    prior.pulse(i);
                    if (late!=10 || i>=4000) prior.burst(i,10);
                    if (late!=11 || i>=4000) prior.burst(i,11);
                }
                LiveGuard.DisconnectRetry trial = new LiveGuard.DisconnectRetry();
                trial.disconnected(elapsed+6000,"selected",500,prior,true);
                trial.connecting("selected",500);
                trial.stopped(-63,true);
                trial.stopped(-3,true);
                LiveGuard next = new LiveGuard(60000,870000);
                next.supported = true;
                next.charge(60000,70,true);
                for (int i=60000; i<=66000; i+=1000) next.pulse(i);
                check(trial.tryResume(66000,next,true)==(elapsed==34_000));
            }
        }
    }

    public static void main(String[] args) {
        startupEvidence();
        startup();
        disconnects();
        historyRace();
        supervisionTimeouts();
        powerPolicy();
        enableFailure();
        LiveGuard sensor = new LiveGuard(1000,0);
        check(sensor.sensorState(1000,false,true,false,false)==2);
        sensor.supported = true;
        check(sensor.sensorState(3000,false,true,true,false)==5);
        sensor.charge(3000,70,true);
        check(sensor.allow(3000,false,true));
        sensor.startBursts(3000);
        sensor.burst(3100,10);
        check(sensor.sensorState(3100,true,true,true,false)==7);
        sensor.burst(3200,11);
        check(sensor.sensorState(3200,true,true,true,false)==1);
        check(sensor.sensorState(9000,true,true,true,false)==7);
        sensor.pause(9500);
        check(sensor.sensorState(9600,false,true,true,false)==8 && sensor.retrySeconds(9600)==900);
        check(!sensor.allow(9600,false,true));
        reservedCharge();
        missingPulse();
        calmHistory();
        trio();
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
