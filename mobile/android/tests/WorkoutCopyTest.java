package local.straplab.phone;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;

/** Synthetic values only. No Android device, private files or network. */
public final class WorkoutCopyTest {
    private static void check(boolean pass) {
        if (!pass) throw new AssertionError();
    }

    private static JSONArray run(long rev, long id, String summary) throws JSONException {
        return WorkoutCopy.row(rev, id, "Run", 1000, 1600L, "done", "[[1100,1200]]",
                "[{\"reps\":8,\"at\":1050}]", summary);
    }

    private static void rows() throws JSONException {
        check(run(3, 7, "{\"avg\":120}").toString().equals(
                "[3,7,\"Run\",1000,1600,\"done\",[[1100,1200]],[{\"reps\":8,\"at\":1050}],{\"avg\":120}]"));
        check(run(3, 7, null).isNull(8));
        StringBuilder large = new StringBuilder("{\"x\":\"");
        while (large.length() <= WorkoutCopy.SUMMARY) large.append("0123456789");
        JSONArray kept = run(3, 7, large.append("\"}").toString());
        check(kept.isNull(8) && kept.getJSONArray(7).length() == 1);
        JSONArray live = WorkoutCopy.row(4, 8, "Walk", 1000, null, "live", "[]", "[]", null);
        check(live.isNull(4) && live.length() == 9);
        // One unreadable row is named, so the changes after it still go out.
        check(run(5, 9, "{").toString().equals("[5,9,null]"));
        check(WorkoutCopy.row(5, 9, "Run", 1, 2L, "done", null, "[]", null).length() == 3);
        String many = "[" + "1,".repeat(WorkoutCopy.DETAILS) + "1]";
        check(WorkoutCopy.row(5, 9, "Run", 1, 2L, "done", "[]", many, null).length() == 3);
    }

    private static void part() throws JSONException {
        check(WorkoutCopy.part(new JSONArray(), -1) == null);
        check(WorkoutCopy.part(new JSONArray(), 0).toString().equals("{\"want\":0}"));
        JSONObject both = WorkoutCopy.part(new JSONArray().put(WorkoutCopy.removed(5, 1)), 4);
        check(both.length() == 2 && both.getJSONArray("rows").length() == 1 && both.getLong("want") == 4);
        PixelSync.Request request = new PixelSync.Request("0123456789abcdef0123456789abcdef", "off", 0, 0,
                new ArrayList<>(), new ArrayList<>(), false, null, null, null, 0, null, null, both);
        JSONObject sent = new JSONObject(new String(request.body, StandardCharsets.UTF_8));
        check(sent.getJSONObject("workouts").toString().equals(both.toString()));
        check(sent.getJSONArray("rows").length() == 0 && request.sentThrough == 0);
    }

    private static void held() throws JSONException {
        JSONObject sent = WorkoutCopy.part(new JSONArray().put(WorkoutCopy.removed(5, 1))
                .put(WorkoutCopy.removed(9, 2)), -1);
        long unknown = WorkoutCopy.UNKNOWN;
        // An older Mac never names a change, so nothing is ever sent to it.
        check(WorkoutCopy.held(unknown, null, null) == unknown);
        check(WorkoutCopy.held(unknown, null, new JSONObject("{\"rev\":0}")) == 0);
        check(WorkoutCopy.held(7, null, null) == 7);
        check(WorkoutCopy.held(4, sent, new JSONObject("{\"rev\":9}")) == 9);
        check(WorkoutCopy.held(4, sent, new JSONObject("{\"rev\":5}")) == unknown);
        check(WorkoutCopy.held(4, sent, null) == unknown);
        for (String bad : new String[]{"{}", "{\"rev\":\"9\"}", "{\"rev\":9.5}"}) {
            try {
                WorkoutCopy.held(4, sent, new JSONObject(bad));
                throw new AssertionError();
            } catch (JSONException expected) { }
        }
    }

    private static void connection() {
        PixelSync.Reports<String> reports = new PixelSync.Reports<>();
        reports.fields("first");
        check(reports.workouts == WorkoutCopy.UNKNOWN);
        reports.workouts = 12;
        reports.fields("first");
        check(reports.workouts == 12);
        // The next connection may reach a restored Mac, which holds less.
        reports.fields("second");
        check(reports.workouts == WorkoutCopy.UNKNOWN);
    }

    private static JSONArray back(String type, long start, Object end, String state) throws JSONException {
        return new JSONArray().put(type).put(start).put(end).put(state).put(new JSONArray("[[1100,1200]]"))
                .put(new JSONArray("[{\"reps\":8,\"at\":1050}]")).put(new JSONObject());
    }

    private static void restored() throws JSONException {
        Workouts.Session s = WorkoutCopy.restored(back("Run", 1000, 1600, "done"), 900, 5000);
        check(s.start == 1000 && s.end == 1600 && s.activeSec(5000) == 500 && s.sets.get(0)[0] == 8);
        check(WorkoutCopy.restored(back("Run", 1000, 1600, "dismissed"), 1000, 1600) != null);
        check(WorkoutCopy.restored(back("Run", 1000, 1600, "done"), 1001, 5000) == null);
        check(WorkoutCopy.restored(back("Run", 1000, 1600, "live"), 900, 5000) == null);
        check(WorkoutCopy.restored(back("Run", 1000, JSONObject.NULL, "live"), 900, 5000) == null);
        check(WorkoutCopy.restored(back("Swim", 1000, 1600, "done"), 900, 5000) == null);
        check(WorkoutCopy.restored(back("Run", 1000, 999, "done"), 900, 5000) == null);
        check(WorkoutCopy.restored(back("Run", 1000, 1600, "done"), 900, 1200) == null);
        // Sleep corrections return as they were, without workout details.
        s = WorkoutCopy.restored(back("Asleep", 1200, 1800, "mark"), 900, 5000);
        check(s.start == 1200 && s.end == 1800 && s.state.equals("mark") && s.pauses.isEmpty());
        check(WorkoutCopy.restored(back("Awake", 1200, 1800, "mark"), 900, 5000) != null);
        check(WorkoutCopy.restored(back("Run", 1200, 1800, "mark"), 900, 5000) == null);
        check(WorkoutCopy.restored(back("Asleep", 1200, 1800, "done"), 900, 5000) == null);
        check(WorkoutCopy.restored(back("Asleep", 1200, 1800, "mark"), 1500, 5000) == null);
    }

    public static void main(String[] args) throws JSONException {
        rows();
        part();
        held();
        connection();
        restored();
        System.out.println("Workout rows, request part, held change, connection scope and restored rows passed");
    }
}
