package local.straplab.phone;

import java.util.ArrayList;
import org.json.JSONArray;
import org.json.JSONObject;

/** Synthetic phone samples, no Bluetooth, Mac or Android service required. */
public final class PhoneDrainTest {
    private static final long HOUR = 3_600_000L;
    private static final long CLOCK = 1_800_000_000_000L;

    private static void check(boolean ok) {
        if (!ok) throw new AssertionError();
    }

    private static JSONArray rows(PhoneDrain meter) throws Exception {
        return meter.snapshot().getJSONArray("rows");
    }

    private static void paired() throws Exception {
        JSONObject s = new JSONObject().put("schema",3).put("RUN_MS",HOUR).put("durationMs",HOUR)
                .put("MATCHED",3558).put("SYNC_RECENT_MS",10000);
        JSONObject row = new JSONObject().put("complete",true).put("recorder",s)
                .put("from",84).put("to",82).put("mahPerHour",42.5).put("durationMs",HOUR)
                .put("end",CLOCK/1000).put("private","excluded");
        check(PhoneDrain.comparisonGroup(row)==2);
        s.put("SYNC",1);
        check(PhoneDrain.comparisonGroup(row)==3);
        s.put("SYNC",720).put("SYNC_RECENT_MS",3240000);
        check(PhoneDrain.comparisonGroup(row)==1);
        s.put("MATCHED",3557);
        check(PhoneDrain.comparisonGroup(row)==0);
        s.put("MATCHED",3558).put("RUN_ENDS",1);
        check(PhoneDrain.comparisonGroup(row)==0);
        s.remove("RUN_ENDS");
        RecorderStats stats = new RecorderStats(0);
        PhoneDrain meter = new PhoneDrain(new JSONArray().put(row).toString(), v->{}, stats);
        JSONArray out = meter.pairedReport(28,HOUR,false);
        check(!out.toString().contains("excluded") && out.length()==4);
        check(out.getJSONArray(2).length()==6 && out.getJSONArray(3).length()==1);
        check(out.getJSONArray(3).getJSONArray(0).toString().equals("[1800000000,3600000,2,42500,1]"));
        // A saved lock from an earlier build retains both readings across restart.
        s.put("BREAK_MOTION",1);
        meter = new PhoneDrain(new JSONArray().put(row).toString(), v->{}, stats);
        check(meter.pairedReport(31,HOUR,true).getJSONArray(3).getJSONArray(0)
                .toString().equals("[1800000000,3600000,2,42500,0,2,4,1]"));
        check(meter.pairedReport(31,HOUR,false).getJSONArray(3).getJSONArray(0).length()==5);
        s.put("SYNC",0).put("SYNC_RECENT_MS",0);
        check(PhoneDrain.syncGroup(row)==2 && PhoneDrain.comparisonGroup(row)==0);
        row.put("complete",false);
        check(PhoneDrain.comparisonReason(row)==8);
        row.put("complete",true).put("durationMs",HOUR/2);
        s.put("durationMs",HOUR/2);
        check(PhoneDrain.comparisonReason(row)==1);
    }

    public static void main(String[] args) throws Exception {
        paired();
        PhoneDrain profiled = new PhoneDrain("[]", v -> {}, new RecorderStats(0), 32);
        profiled.sample(0,CLOCK,90,4_000_000,10_000);
        profiled.sample(HOUR,CLOCK+HOUR,87,3_900_000,32_000);
        profiled.pause("ready");
        JSONObject lock = rows(profiled).getJSONObject(0);
        check(lock.getLong("cpuMs")==22_000 && lock.getInt("build")==32);
        check(profiled.pairedReport(32,HOUR,true).getJSONArray(3).getJSONArray(0).length()==8);
        profiled.sample(HOUR,CLOCK+HOUR,87,3_900_000,33_000);
        profiled.sample(2*HOUR,CLOCK+2*HOUR,84,3_800_000,500);
        profiled.pause("ready");
        lock = rows(profiled).getJSONObject(0);
        check(!lock.has("cpuMs") && lock.getDouble("mahPerHour")==100);
        for (int i = 0; i < 16; i++) {
            String state = PhoneDrain.condition((i & 1) != 0, (i & 2) != 0,
                    (i & 4) != 0, (i & 8) != 0);
            check(state.equals("measuring") == (i == 9));
        }
        ArrayList<String> saved = new ArrayList<>();
        PhoneDrain meter = new PhoneDrain("[]", saved::add);
        for (String end : new String[]{"ready", "bluetooth", "plugged", "off", "unavailable"}) {
            meter.sample(0, CLOCK, 80, 4_000_000);
            meter.sample(PhoneDrain.MINIMUM - 1, CLOCK + HOUR, 79, 3_950_000);
            meter.pause(end);
            check(meter.snapshot().getString("state").equals(end));
            check(rows(meter).length() == 0 && saved.isEmpty());
        }
        // Wall clock reversal cannot shorten or inflate a real two-hour measurement.
        meter.sample(0, CLOCK, 80, 4_000_000);
        meter.sample(PhoneDrain.MINIMUM, CLOCK + HOUR, 79, 3_975_000);
        check(rows(meter).getJSONObject(0).getDouble("perHour") == 4.0);
        check(rows(meter).getJSONObject(0).getDouble("mahPerHour") == 100.0);
        meter.sample(PhoneDrain.MINIMUM + 60_000, CLOCK + HOUR, 79, 3_970_000);
        check(saved.size() == 1);
        meter.sample(2 * HOUR, CLOCK - HOUR, 77, 3_850_000);
        meter.pause("ready");
        check(rows(meter).length() == 1 && saved.size() == 2);
        JSONObject last = rows(meter).getJSONObject(0);
        check(last.getDouble("perHour") == 1.5 && last.getDouble("mahPerHour") == 75.0);
        check(last.getLong("durationMs") == 2 * HOUR);
        // A restart reads the previous checkpoint and cannot bridge a power-off gap.
        meter = new PhoneDrain(saved.get(1), saved::add);
        check(rows(meter).length() == 1);
        meter.sample(0, CLOCK, 65, 3_250_000);
        meter.sample(HOUR, CLOCK + HOUR, 65, 3_236_000);
        meter.pause("ready");
        last = rows(meter).getJSONObject(0);
        check(!last.has("perHour") && last.getDouble("mahPerHour") == 14.0);
        check(rows(meter).length() == 2);
        // Invalid, unsupported, stuck and rising counters leave percentage intact.
        for (int counter : new int[]{Integer.MIN_VALUE, -1, 0, 3_000_000, 3_100_000}) {
            meter.sample(0, CLOCK, 60, 3_000_000);
            meter.sample(HOUR, CLOCK + HOUR, 58, counter);
            meter.pause("plugged");
            last = rows(meter).getJSONObject(0);
            check(last.getDouble("perHour") == 2.0 && !last.has("mahPerHour"));
            check(last.optBoolean("chargeFlat") == (counter == 3_000_000));
        }
        meter.sample(0, CLOCK, 50, 0);
        meter.sample(HOUR / 6, CLOCK + HOUR / 6, 51, 0);
        meter.sample(HOUR / 3, CLOCK + HOUR / 3, 50, 0);
        meter.pause("bluetooth");
        check(rows(meter).getJSONObject(0).getInt("from") == 60);
        meter.sample(0, CLOCK, 50, 0);
        meter.sample(HOUR, CLOCK + HOUR, 48, 0);
        meter.sample(HOUR + 120_000, CLOCK + HOUR + 120_000, 47, 0);
        meter.pause("off");
        check(rows(meter).length() == 7 && rows(meter).getJSONObject(0).getInt("to") == 47);
        check(new JSONArray(saved.get(saved.size()-1)).length() == 7);
        meter = new PhoneDrain("broken cache", s -> { throw new IllegalStateException(); });
        meter.sample(0, CLOCK, 80, 0);
        meter.sample(HOUR, CLOCK + HOUR, 80, 0);
        meter.pause("off");
        check(rows(meter).length() == 1 && !rows(meter).getJSONObject(0).has("perHour"));
        System.out.println("Pixel locked drain conditions, actual elapsed rates, charging, counter " +
                "fallback, clock changes, restart and bounded summaries passed");
    }
}
