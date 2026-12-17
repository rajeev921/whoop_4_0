package local.straplab.phone;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/** Java-only fixtures generated with protocol.py over synthetic inputs. */
public final class RecorderTest {
    private static void check(boolean ok) {
        if (!ok) throw new AssertionError();
    }

    private static byte[] hex(String s) {
        byte[] raw = new byte[s.length() / 2];
        for (int i = 0; i < raw.length; i++) raw[i] = (byte)Integer.parseInt(s.substring(2*i,2*i+2),16);
        return raw;
    }

    private static void commands() {
        check(Arrays.equals(PulseDecoder.command(7,2,false),hex("aa0800a823020700659d06df")));
        check(Arrays.equals(PulseDecoder.command(26,3,false),hex("aa0800a823031a004e9ba821")));
        check(Arrays.equals(PulseDecoder.command(63,4,true),hex("aa0800a823043f01ba6d13bb")));
        check(Arrays.equals(PulseDecoder.command(63,5,false),hex("aa0800a823053f001b37d6cd")));
        int allowed = 0;
        for (int op = 0; op < 256; op++) {
            for (boolean enable : new boolean[]{true,false}) {
                try {
                    PulseDecoder.command(op,0,enable);
                    allowed++;
                } catch (IllegalArgumentException denied) {
                    check(op != 3 && op != 63 && (enable || (op != 7 && op != 26)));
                }
            }
        }
        check(allowed == 6);
        byte[] charge = new PulseDecoder().frames(hex("aa0b009724001a0301fb01eb80f61f")).get(0);
        check(PulseDecoder.charge(charge,3) == 50.7);
        check(PulseDecoder.charge(charge,4) == null);
        charge[8] = 0;
        check(PulseDecoder.charge(charge,3) == null);
        charge[8] = 1;
        charge[10] = 4;
        check(PulseDecoder.charge(charge,3) == null);

        byte[] version = new PulseDecoder().frames(hex("aa50000c24000702010129000000110000000400000000000000"
                + "00".repeat(54) + "efb42e55")).get(0);
        check(PulseDecoder.supportedFirmware(version,2));
        check(!PulseDecoder.supportedFirmware(version,3));
        version[22]++;
        check(!PulseDecoder.supportedFirmware(version,2));
    }

    private static void consent() {
        check(RecordingMode.fromAction(null) == null);
        check(RecordingMode.fromAction("") == null);
        check(RecordingMode.fromAction("local.straplab.phone.STOP") == null);
        check(RecordingMode.fromAction("local.straplab.phone.CONTROLS ") == null);
        RecordingMode passive = RecordingMode.fromAction(RecordingMode.STANDARD.action);
        RecordingMode explicit = RecordingMode.fromAction(RecordingMode.CONTROLS.action);
        check(passive == RecordingMode.STANDARD && explicit == RecordingMode.CONTROLS);
        // Automatic retries keep the selected mode. A saved pin, a previous
        // session or pending stop cannot authorize a vendor command in Standard.
        for (int op = -255; op <= 255; ++op) {
            check(!passive.allowsCommand(op));
            check(explicit.allowsCommand(op) == (op == 3 || op == -3 || op == 63
                    || op == -63 || op == 7 || op == 26));
        }
        check(RecordingMode.fromAction(explicit.action).allowsCommand(-63));
        check(!RecordingMode.fromAction(passive.action).allowsCommand(-63));
    }

    private static void frames() {
        long clock = 1700000000000L;
        byte[] compact = new PulseDecoder().frames(hex("aa1800ff280100f1536500000000000000000000000000004ad4a696")).get(0);
        check(PulseDecoder.recent(compact,clock,clock));
        check(PulseDecoder.compact(compact) == null); // Zero pulse never reaches the UI.
        check(!PulseDecoder.recent(compact,clock,clock+1));
        check(!PulseDecoder.recent(compact,clock-300001,clock-400000));
        byte[] motion = hex("aa8407f72b0a012a00000000f15365d204" + "00".repeat(1907) + "520fd795");
        byte[] optical = hex("aa88070b2b0b012a00000000f15365d204" + "00".repeat(1911) + "cc89b039");
        PulseDecoder connection = new PulseDecoder();
        for (byte[] raw : new byte[][]{motion,optical}) {
            check(PulseDecoder.burst(raw));
            check(PulseDecoder.recent(raw,clock,clock));
            check(!PulseDecoder.recent(raw,clock+300001,clock));
            check(!PulseDecoder.recent(raw,clock,clock+1));
            for (int step : new int[]{1,17,20,244,514,1936}) {
                long before = connection.faults();
                byte[] transport = Arrays.copyOf(raw,1936);
                List<byte[]> got = new ArrayList<>();
                for (int i = 0; i < transport.length; i += step) {
                    got.addAll(connection.frames(Arrays.copyOfRange(transport,i,Math.min(i+step,transport.length))));
                }
                check(got.size() == 1 && Arrays.equals(got.get(0),raw));
                if (step == 244 || step == 514 || step == 1936) check(connection.faults() == before);
            }
            for (int byteIndex : new int[]{1,3,7,1282,raw.length-1}) {
                byte[] damaged = raw.clone();
                damaged[byteIndex] ^= 1;
                check(connection.frames(damaged).isEmpty());
                check(Arrays.equals(connection.frames(raw).get(0),raw));
            }
            byte[] wrong = raw.clone();
            wrong[5] = 12;
            check(!PulseDecoder.burst(wrong) && !PulseDecoder.recent(wrong,clock,clock));
        }
        String mJson = PulseDecoder.burstJson(motion, clock);
        check(mJson != null && mJson.contains("\"kind\":\"motion\"") && mJson.contains("\"ax\":[") && mJson.contains("\"wz\":["));
        byte[] optActive = optical.clone();
        optActive[18] = 50; optActive[19] = 4; optActive[1293] = 50; optActive[1294] = 2; optActive[1295] = (byte)200;
        String oJson = PulseDecoder.burstJson(optActive, clock);
        check(oJson != null && oJson.contains("\"kind\":\"optical\"") && oJson.contains("\"A\":[") && oJson.contains("\"D\":["));
        check(PulseDecoder.activeBurstRevision(motion) == 10);
        check(PulseDecoder.activeBurstRevision(optActive) == 11);
        for (int field : new int[]{19,1294,1295}) {
            byte[] wrongLayout = optActive.clone();
            wrongLayout[field]++;
            check(PulseDecoder.burst(wrongLayout) && PulseDecoder.activeBurstRevision(wrongLayout) == 0);
            check(PulseDecoder.burstJson(wrongLayout,clock) == null);
        }
        for (int inactive : new int[]{18,1293}) {
            byte[] partial = optActive.clone();
            partial[inactive] = 0;
            check(PulseDecoder.activeBurstRevision(partial) == 11);
            check(PulseDecoder.burstJson(partial,clock).contains(inactive == 18 ? "\"A\":[]" : "\"C\":[]"));
        }
        byte[] empty = optActive.clone();
        empty[18] = empty[1293] = 0;
        check(PulseDecoder.burst(empty) && PulseDecoder.recent(empty,clock,clock));
        check(PulseDecoder.activeBurstRevision(empty) == 0 && PulseDecoder.burstJson(empty,clock) == null);
        LiveGuard guard = new LiveGuard(0,0);
        guard.supported = true;
        guard.charge(0,80,true);
        guard.startBursts(2_000);
        for (int t = 3_000; t <= 28_000; t += 1_000) {
            check(!guard.burst(t,PulseDecoder.activeBurstRevision(motion)));
            check(!guard.burst(t,PulseDecoder.activeBurstRevision(empty)));
        }
        check(!guard.allow(28_000,true,true)); // empty optical frames cannot renew the lane
    }

    private static void compactWatchdog() {
        LiveGuard guard = new LiveGuard(0,0);
        LiveGuard.CompactRecovery retry = new LiveGuard.CompactRecovery();
        retry.fallback(0,true);
        guard.charge(LiveGuard.RETRY,80,true);
        check(retry.takeRetry(LiveGuard.RETRY,RecordingMode.CONTROLS,guard,true,false));
        retry.fallback(LiveGuard.RETRY,true);
        guard.charge(2*LiveGuard.RETRY,80,true);
        check(!retry.takeRetry(2*LiveGuard.RETRY,RecordingMode.CONTROLS,guard,true,false));
        guard.supported = true;
        guard.charge(0,80,true);
        guard.expectCompact(0);
        guard.startBursts(2_000);
        guard.expectCompact(4_000); // last compact packet
        for (int time = 5_000; time <= 19_000; time += 1_000) {
            guard.burst(time,10);
            check(guard.burst(time,11));
            check(guard.allow(time,true,true));
            check(guard.compactWait(time) == 19_000 - time);
        }
        check(guard.compactWait(19_001) == 0);
        guard.expectCompact(20_000);
        check(guard.compactWait(20_000) == 15_000);
    }

    private static void highRate() {
        LiveGuard guard = new LiveGuard(0,0);
        check(!guard.allow(3000,false,true));
        guard.supported = true;
        check(!guard.allow(3000,false,true));
        guard.charge(0,100,false);
        check(!guard.allow(34999,false,true));
        check(guard.allow(35000,false,true));
        check(!guard.allow(35000,false,false));
        guard.charge(35100,25,true);
        check(!guard.allow(35200,false,true));
        guard.charge(35300,25.1,true);
        check(guard.allow(35400,false,true));
        guard.startBursts(35500);
        guard.charge(35600,20.1,true);
        check(guard.allow(60500,true,true));
        check(!guard.allow(60501,true,true));
        guard.burst(60600,10);
        guard.burst(60600,11);
        guard.charge(60700,20,true);
        check(!guard.allow(60800,true,true));
        check(!guard.charge(61000,100,false));
        check(!guard.allow(62000,false,true));
        guard.charge(63000,100,true);
        check(guard.allow(243000,false,true));
        check(!guard.allow(243001,false,true));
        check(!guard.charge(244000,100,false));
        guard.pause(245000);
        guard.charge(1144000,90,true);
        check(!guard.allow(1144999,false,true));
        check(guard.allow(1145000,false,true));
        LiveGuard resumed = new LiveGuard(1000,LiveGuard.RETRY);
        resumed.supported = true;
        resumed.charge(900000,80,true);
        check(!resumed.allow(900999,false,true) && resumed.allow(901000,false,true));
    }

    private static void missingChannel() {
        for (int surviving : new int[]{10,11}) {
            LiveGuard guard = new LiveGuard(0,0);
            guard.supported = true;
            guard.charge(0,80,true);
            guard.startBursts(2_000);
            for (int i = 3; i <= 27; i++) {
                check(!guard.burst(i*1000,surviving));
                check(guard.allow(i*1000,true,true));
            }
            // A live R10 must not mask a stale R11 and vice versa.
            check(!guard.allow(27_001,true,true));
            guard.pause(27_001);
            guard.charge(927_001,80,true);
            check(guard.allow(927_001,false,true));
            guard.startBursts(927_001);
            check(!guard.burst(928_000,21-surviving));
            check(guard.burst(928_005,surviving));
            check(guard.allow(953_000,true,true));
            check(!guard.allow(953_001,true,true));
        }
    }

    private static void firmwareRetries() {
        LiveGuard guard = new LiveGuard(0,0);
        guard.charge(0,90,true);
        check(guard.takeFirmwareQuery(0));
        check(!guard.takeFirmwareQuery(14_999));
        check(guard.takeFirmwareQuery(15_000));
        check(!guard.takeFirmwareQuery(74_999));
        check(guard.takeFirmwareQuery(75_000));
        check(!guard.takeFirmwareQuery(180_000));
        check(!guard.allow(80_000,false,true));
        guard.supported = true;
        check(guard.allow(80_000,false,true));
        LiveGuard supported = new LiveGuard(0,0);
        check(supported.takeFirmwareQuery(0));
        supported.supported = true;
        check(!supported.takeFirmwareQuery(15_000));
    }

    private static void compactFallback() {
        LiveGuard idle = new LiveGuard(0, 0);
        for (int i=0; i<=60; i++) {
            idle.expectCompact(i * 1000L);
            idle.charge(i * 1000L, 80, true);
            check(idle.measurementStalled(i * 1000L) == (i == 60));
        }
        idle.pulse(60_000);
        check(!idle.measurementStalled(119_999));
        idle.burst(120_000, 11);
        check(!idle.measurementStalled(179_999));
        idle.burst(180_000, 0);
        check(idle.measurementStalled(180_000));
        RecordingMode controls = RecordingMode.CONTROLS;
        LiveGuard.CompactRecovery retry = new LiveGuard.CompactRecovery();
        for (int i=0; i<=60; i++) retry.compact(i*1000L);
        retry.fallback(75_000);
        LiveGuard guard = new LiveGuard(76_000,0);
        guard.charge(965_000,80,false);
        check(!retry.takeRetry(974_999,controls,guard,true,false));
        check(!retry.takeRetry(975_000,RecordingMode.STANDARD,guard,true,false));
        check(!retry.takeRetry(975_000,controls,guard,false,false));
        check(!retry.takeRetry(975_000,controls,guard,true,true));
        check(!retry.takeRetry(1_146_000,controls,guard,true,false)); // stale battery
        guard.charge(1_147_000,25,false);
        check(!retry.takeRetry(1_147_000,controls,guard,true,false));
        guard.charge(1_148_000,80,false);
        check(retry.takeRetry(1_148_000,controls,guard,true,false));
        check(!retry.takeRetry(1_148_001,controls,guard,true,false));
        check(!guard.allow(1_148_001,false,true)); // still requires verified firmware
        // A single packet on the trial link or scattered short bursts cannot
        // trigger another interruption to a working standard stream.
        retry.compact(1_150_000);
        retry.fallback(1_165_000);
        guard.charge(2_070_000,80,false);
        check(!retry.takeRetry(2_070_000,controls,guard,true,false));
        for (int i=0; i<10; i++) {
            for (int j=0; j<10; j++) retry.compact(2_070_000 + i*20_000 + j*1_000);
        }
        retry.fallback(2_280_000);
        guard.charge(3_180_000,80,false);
        check(!retry.takeRetry(3_180_000,controls,guard,true,false));
        for (int i=0; i<=60; i++) retry.compact(3_181_000 + i*1_000);
        retry.fallback(3_256_000);
        guard.charge(4_156_000,80,false);
        check(retry.takeRetry(4_156_000,controls,guard,true,false));
    }

    private static void handoffDuringFallback() {
        RecorderRole role = new RecorderRole();
        check(!role.claim() && !role.canConnect());
        role.update("offline");
        check(role.claim() && role.canConnect());
        // A stale Wi-Fi lease is rediscovered with an existing live session.
        // No reconnect across a wait, even if a fallback timer just fired.
        role.update("wait");
        check(role.keepLive(true) && role.held() && !role.canConnect());
        role.update("pixel");
        check(role.canConnect() && !role.claim());
        role.update("mac");
        check(!role.canConnect() && role.drain() && role.draining());
        // A second response can arrive after stop() and before the BLE
        // looper has even begun its close. No new start until released().
        role.update("mac");
        check(!role.drain() && role.draining() && !role.held());
        role.update("offline");
        check(!role.claim() && !role.canConnect() && role.draining());
        check(role.released() && !role.released());
        check(!role.canConnect() && role.claim() && role.canConnect());
        // Stopping while a reconnect is scheduled also fences out new GATT.
        check(role.drain() && !role.canConnect() && !role.claim());
        check(role.released() && !role.draining());
        role.update("mac");
        check(!role.claim() && !role.canConnect());
    }

    private static void handoff() {
        RecorderRole role = new RecorderRole();
        check(!role.canAcquire() && !role.standby());
        role.update("untrusted");
        check(!role.canAcquire());
        role.update("offline");
        check(role.canAcquire());
        role.update("wait");
        check(role.keepLive(true) && !role.canAcquire());
        role.update("mac");
        check(!role.keepLive(true) && !role.canAcquire() && role.standby());
        role.update("wait");
        check(!role.canAcquire() && !role.standby());
        role.update("pixel");
        check(role.canAcquire());
        role.update("mac");
        role.update("offline");
        check(role.canAcquire() && !role.standby());
    }

    public static void main(String[] args) {
        consent();
        commands();
        frames();
        compactWatchdog();
        highRate();
        missingChannel();
        firmwareRetries();
        compactFallback();
        handoff();
        handoffDuringFallback();
        System.out.println("Recorder consent, command whitelist, firmware retries, charge, R10/R11 liveness, cutoff, CRC, cooldown, compact fallback and handoff passed");
    }
}
