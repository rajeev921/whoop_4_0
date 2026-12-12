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
                byte[] transport = Arrays.copyOf(raw,1936);
                List<byte[]> got = new ArrayList<>();
                for (int i = 0; i < transport.length; i += step) {
                    got.addAll(connection.frames(Arrays.copyOfRange(transport,i,Math.min(i+step,transport.length))));
                }
                check(got.size() == 1 && Arrays.equals(got.get(0),raw));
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
        guard.burst(35500);
        guard.charge(35600,20.1,true);
        check(guard.allow(60500,true,true));
        check(!guard.allow(60501,true,true));
        guard.burst(60600);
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
        highRate();
        handoff();
        System.out.println("Recorder consent, command whitelist, firmware, charge, R10/R11, cutoff, CRC, cooldown and handoff passed");
    }
}
