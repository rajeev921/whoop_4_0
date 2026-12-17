package local.straplab.phone;

import java.util.Arrays;
import java.util.List;

/** Synthetic fixtures from the Mac protocol.py, independent from phone code. */
public class PulseDecoderTest {
    static byte[] hex(String s) {
        byte[] bytes = new byte[s.length() / 2];
        for (int i = 0; i < bytes.length; i++) {
            bytes[i] = (byte)Integer.parseInt(s.substring(i * 2, i * 2 + 2), 16);
        }
        return bytes;
    }

    static void check(boolean ok) {
        if (!ok) throw new AssertionError();
    }

    static void checkSample(PulseDecoder.Sample s) {
        check(s.bpm == 75 && Arrays.equals(s.rrMillis, new double[]{778, 812}));
    }

    public static void main(String[] args) {
        PulseDecoder.Sample simple = PulseDecoder.standard(hex("004b"));
        check(simple.bpm == 75 && simple.rrMillis.length == 0);
        PulseDecoder.Sample full = PulseDecoder.standard(hex("1f4800123400040003"));
        check(full.bpm == 72 && Arrays.equals(full.rrMillis, new double[]{1000, 750}));
        for (String invalid : new String[]{"", "01", "0400", "044b", "084b01", "014b", "104b",
                "104b03", "014b01", "204e", "005504"}) {
            check(PulseDecoder.standard(hex(invalid)) == null);
        }
        for (String waiting : new String[]{"0000", "010000", "0400", "044b", "054b00", "144b0004"}) {
            check(PulseDecoder.standardWaiting(hex(waiting)));
            check(PulseDecoder.standard(hex(waiting)) == null);
        }
        for (String other : new String[]{"", "04", "0500", "040001", "0c0001", "1400", "144b00",
                "2000", "0001", "00ff", "010001", "064b", "004b"}) {
            check(!PulseDecoder.standardWaiting(hex(other)));
        }
        check(Arrays.equals(PulseDecoder.realtime(true), hex("aa0800a82300030199bce9cf")));
        check(Arrays.equals(PulseDecoder.realtime(false), hex("aa0800a82301030038e62cb9")));
        String a = "aa1800ff28000000000000004b020a032c030000000000008376f120";
        String b = "aa1c00ab28000000000000004b020a032c03000000000000000000001f221db8";
        for (String s : new String[]{a, b}) {
            byte[] data = hex(s);
            for (int split = 0; split < data.length; split++) {
                PulseDecoder decoder = new PulseDecoder();
                check(decoder.feed(Arrays.copyOfRange(data, 0, split)).isEmpty());
                List<PulseDecoder.Sample> samples = decoder.feed(Arrays.copyOfRange(data, split, data.length));
                check(samples.size() == 1);
                checkSample(samples.get(0));
            }
            for (int damaged = 0; damaged < data.length; damaged++) {
                PulseDecoder decoder = new PulseDecoder();
                byte[] bad = data.clone();
                bad[damaged] ^= 1;
                check(decoder.feed(bad).isEmpty());
                checkSample(decoder.feed(data).get(0));
            }
        }
        List<PulseDecoder.Sample> both = new PulseDecoder().feed(hex("ff00aa" + a + b));
        check(both.size() == 2);
        checkSample(both.get(0));
        checkSample(both.get(1));
        System.out.println("Standard HR, contact and RR, both live firmware frames, every split, CRC, resync and toggle checks passed");
    }
}
