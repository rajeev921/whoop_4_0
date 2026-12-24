package local.straplab.phone;

import org.json.JSONArray;
import org.json.JSONObject;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.List;

/** Reproduces the Mac's results for the shared made-up recordings. */
public final class SleepModelTest {
    private static JSONArray starts(List<SleepModel.Sleep> sleeps) {
        JSONArray result = new JSONArray();
        for (SleepModel.Sleep s : sleeps) result.put(s.start);
        return result;
    }

    public static void main(String[] args) throws Exception {
        String path = System.getProperty("sleep.vectors", "tests/sleep_vectors.json");
        JSONObject data = new JSONObject(new String(Files.readAllBytes(Paths.get(path)), StandardCharsets.UTF_8));
        long noon = data.getLong("noon");
        JSONArray cases = data.getJSONArray("cases");
        int sleeps = 0;
        for (int i = 0; i < cases.length(); i++) {
            JSONObject c = cases.getJSONObject(i);
            List<SleepModel.Block> blocks = new ArrayList<>();
            JSONArray rows = c.getJSONArray("blocks");
            for (int j = 0; j < rows.length(); j++) {
                JSONArray b = rows.getJSONArray(j);
                blocks.add(new SleepModel.Block(noon + b.getLong(0) * 300, b.getInt(1), b.getInt(2), b.getInt(3)));
            }
            List<SleepModel.Mark> marks = new ArrayList<>();
            JSONArray spans = c.getJSONArray("marks");
            for (int j = 0; j < spans.length(); j++) {
                JSONArray m = spans.getJSONArray(j);
                marks.add(new SleepModel.Mark(m.getLong(0), m.getLong(1), m.getInt(2) == 1));
            }
            List<SleepModel.Sleep> found = SleepModel.sleeps(blocks, c.getLong("now"), marks);
            JSONArray actual = new JSONArray(), days = new JSONArray();
            for (SleepModel.Sleep s : found) {
                JSONArray wakes = new JSONArray();
                for (long[] w : s.wakes) wakes.put(new JSONArray().put(w[0]).put(w[1]));
                actual.put(new JSONArray().put(s.start).put(s.end).put(s.seconds).put(s.measured)
                        .put(s.level == null ? JSONObject.NULL : (Object)s.level).put(s.ended ? 1 : 0)
                        .put(s.marked ? 1 : 0).put(wakes));
                sleeps++;
            }
            for (int offset = -1; offset <= 1; offset++) {
                long midnight = noon + 43200 + offset * 86400L;
                SleepModel.Day day = new SleepModel.Day(found, midnight, midnight + 86400, midnight + 6 * 3600);
                days.put(new JSONArray().put(day.main == null ? JSONObject.NULL : (Object)day.main.start)
                        .put(starts(day.naps)).put(starts(day.unsure)));
            }
            if (!actual.toString().equals(c.getJSONArray("sleeps").toString())
                    || !days.toString().equals(c.getJSONArray("days").toString())) {
                throw new AssertionError("Recording " + i + " differs from the Mac\n" + actual + "\n"
                        + c.getJSONArray("sleeps") + "\n" + days + "\n" + c.getJSONArray("days"));
            }
        }
        long now = noon + 86400;
        List<SleepModel.Mark> one = new ArrayList<>();
        one.add(new SleepModel.Mark(noon, noon + 1800, true));
        if (!SleepModel.valid(one, noon, now) || SleepModel.valid(one, noon + 300, now)
                || SleepModel.valid(one, noon, noon + 1500) || SleepModel.valid(new ArrayList<>(), noon, now)
                || SleepModel.valid(null, noon, now)) throw new AssertionError("Correction limits");
        for (long[] bad : new long[][]{{1, 300}, {0, 301}, {300, 300}, {600, 300}, {0, 15 * 3600}}) {
            one.set(0, new SleepModel.Mark(noon + bad[0], noon + bad[1], true));
            if (SleepModel.valid(one, noon, now)) throw new AssertionError("Correction limits");
        }
        if (sleeps < 60) throw new AssertionError("Too few sleeps");
        System.out.println("SleepModel OK, " + cases.length() + " recordings, " + sleeps + " sleeps");
    }
}
