package local.straplab.phone;

import org.json.JSONArray;
import org.json.JSONObject;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.Base64;
import java.util.zip.Inflater;

/** Reproduces the reference results for the shared made-up movements. */
public final class ExerciseModelTest {
    private static final int FRAME = 600;
    private static final long TICK = 31457; // 0.96 s

    private static void check(boolean ok) { if (!ok) throw new AssertionError(); }

    private static byte[] inflate(String text) throws Exception {
        Inflater in = new Inflater();
        in.setInput(Base64.getDecoder().decode(text));
        byte[] out = new byte[30 * FRAME];
        int n = 0;
        while (n < out.length) n += in.inflate(out, n, out.length - n);
        return out;
    }

    private static byte[] frame(byte[] all, int i) {
        byte[] raw = new byte[1928];
        raw[4] = 43;
        raw[5] = 10;
        System.arraycopy(all, i % 30 * FRAME, raw, 89, FRAME);
        return raw;
    }

    private static double[] features(byte[] all) {
        ExerciseModel.Stream s = new ExerciseModel.Stream();
        for (int i = 0; i < 5; i++) s.accept(600, 1000 + i * TICK, frame(all, i));
        return s.latest;
    }

    public static void main(String[] args) throws Exception {
        String path = System.getProperty("exercise.vectors", "tests/exercise_vectors.json");
        JSONArray cases = new JSONObject(new String(Files.readAllBytes(Paths.get(path)),
                StandardCharsets.UTF_8)).getJSONArray("cases");
        for (int c = 0; c < cases.length(); c++) {
            JSONObject o = cases.getJSONObject(c);
            byte[] all = inflate(o.getString("frames"));
            JSONArray first = o.getJSONArray("first"), score = o.getJSONArray("score"), minute = o.getJSONArray("minute");
            double[] z = new double[8];
            for (int i = 0; i < 8; i++) z[i] = first.getDouble(i);
            double[] p = ExerciseModel.score(z);
            for (int k = 0; k < 7; k++) check(Math.abs(p[k] - score.getDouble(k)) < 1e-6);

            // The features themselves, from the first five frames.
            double[] seen = features(all);
            for (int i = 0; i < 9; i++) check(Math.abs(seen[i] - first.getDouble(i)) < 1e-7);

            ExerciseModel.Stream s = new ExerciseModel.Stream();
            long clock = 1000;
            for (int i = 0; i < 30; i++) check(s.accept(600 + i, clock += TICK, frame(all, i)) == null);
            // A repeated frame changes nothing. The next minute's first full window ends this one.
            check(s.accept(630, clock, frame(all, 3)) == null);
            ExerciseModel.Minute m = null;
            for (int i = 0; i < 5; i++) {
                check(m == null);
                m = s.accept(660 + i, clock += TICK, frame(all, i));
            }
            check(m.t == 600 && m.windows == 6 && m.known());
            check(m.kind == minute.getInt(0) && m.steps == minute.getInt(1) && m.gym == minute.getInt(2));
            check(m.is(m.kind) && !m.is((m.kind + 1) % 7));
        }

        // A window never spans a gap, a backward clock or a new minute's start.
        byte[] all = inflate(cases.getJSONObject(1).getString("frames"));
        ExerciseModel.Stream s = new ExerciseModel.Stream();
        long clock = 0;
        for (int i = 0; i < 30; i++) {
            clock += i % 4 == 0 ? 3 * 32768 : TICK; // at most four in a row
            check(s.accept(i, clock, frame(all, i)) == null);
        }
        clock -= 32768 * 1000;
        for (int i = 0; i < 5; i++) check(s.accept(60 + i, clock += TICK, frame(all, i)) == null);
        ExerciseModel.Minute m = null;
        for (int i = 0; i < 5; i++) m = s.accept(120 + i, clock += TICK, frame(all, i));
        check(m.t == 60 && m.windows == 1 && !m.known() && !m.is(m.kind)); // no window before it
        // A flat signal has no rhythm and no steps.
        double[] flat = ExerciseModel.features(new double[125], new double[60], 0);
        for (double v : flat) check(!Double.isNaN(v) && !Double.isInfinite(v));
        check(flat[1] == 0 && flat[8] == 0);
        System.out.println("Exercise model OK, " + cases.length() + " movements");
    }
}
