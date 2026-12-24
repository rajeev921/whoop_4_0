package local.straplab.phone;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.time.LocalDate;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.TreeMap;
import java.util.function.LongSupplier;

/** Synthetic values only. No Android device, private files or Bluetooth. */
public final class WorkoutsTest {
    private static final int[] ZONES = {100, 120, 140, 160, 180};
    private static final ZoneId BERLIN = ZoneId.of("Europe/Berlin");

    private static void check(boolean pass) {
        if (!pass) throw new AssertionError();
    }

    private static Workouts.Pulses pulses(long from, long to, int bpm) {
        Workouts.Pulses result = new Workouts.Pulses();
        for (long t = from; t < to; t++) result.add(t, bpm);
        return result;
    }

    private static void pauses() throws JSONException {
        Workouts.Session live = Workouts.Session.begin(7, "Run", 1000);
        check(live.resume(1001) == null && live.open() && live.pausedAt() == null);
        Workouts.Session paused = live.pause(1100);
        check(paused.pause(1101) == null && paused.pausedAt() == 1100 && live.pauses.isEmpty());
        // A running pause grows with the clock and counts for nothing.
        check(paused.activeSec(1400) == 100 && paused.pausedSec(1400) == 300);
        Workouts.Session again = paused.resume(1400).pause(1500).resume(1600);
        check(again.activeSec(1700) == 300 && again.pausedSec(1700) == 400);
        check(!again.paused(1099) && again.paused(1100) && again.paused(1399) && !again.paused(1400));

        Workouts.Pulses all = new Workouts.Pulses();
        for (long t = 1000; t < 1700; t++) all.add(t, again.paused(t) ? 200 : 110);
        JSONObject item = Workouts.item(again, all, 1700, ZONES);
        check(item.getInt("observedSec") == 300 && item.getInt("avg") == 110 && item.getInt("max") == 110);
        check(item.getInt("activeSec") == 300 && item.getInt("pausedSec") == 400 && item.isNull("end"));
        check(item.getJSONArray("zones").getInt(1) == 300 && item.getJSONArray("zones").getInt(5) == 0);
        check(item.getDouble("load") == Math.round(1000 * (1 - Math.exp(-300 / 7200.0))) / 10.0);

        JSONObject detail = Workouts.detail(again, all, 1700, ZONES);
        JSONArray series = detail.getJSONArray("series");
        // 300 active seconds in 240 steps, placed on the wall clock around the pauses.
        check(series.length() == 240 && detail.getJSONArray("trace").length() == 50);
        check(series.getJSONArray(0).getLong(0) == 1000);
        for (int i = 0; i < series.length(); i++) {
            long t = series.getJSONArray(i).getLong(0);
            check(!again.paused(t) && series.getJSONArray(i).getInt(1) == 110);
        }
        check(series.getJSONArray(80).getLong(0) == 1400 && series.getJSONArray(239).getLong(0) == 1699);
        JSONArray five = detail.getJSONArray("five");
        check(five.length() == 3 && five.getJSONArray(1).getInt(0) == 300
                && five.getJSONArray(2).getInt(1) == 700 && five.getJSONArray(0).getInt(3) == 110);
        check(detail.isNull("drop"));

        // Finishing while paused closes the pause at the end.
        Workouts.Session done = live.pause(1100).finish(1200);
        check(done.state.equals("done") && done.end == 1200 && done.activeSec(9999) == 100);
        check(done.pauses.get(0)[1] == 1200 && done.finish(1300) == null && done.addSet(5, 1) == null);
        check(live.addSet(1000, 1) == null && live.addSet(-1, 1) == null);
        check(live.retype("Swim") == null && live.retype("Ride").type.equals("Ride"));
    }

    // What the database holds is enough to continue after the process dies.
    private static void reopen() throws JSONException {
        Workouts.Session before = Workouts.Session.begin(3, "Strength", 5000)
                .pause(5100).resume(5200).addSet(12, 5210).pause(5300);
        Workouts.Session after = Workouts.Session.read(before.id, before.type, before.start, before.end,
                before.state, before.pausesJson().toString(), before.setsJson().toString());
        check(after.open() && after.pausedAt() == 5300 && after.activeSec(6000) == 200);
        check(after.setsJson().getJSONObject(0).getInt("reps") == 12);
        Workouts.Session resumed = after.resume(6000);
        check(resumed.pausedSec(6000) == 800 && resumed.finish(6060).activeSec(0) == 260);
        JSONObject snapshot = Workouts.snapshot(after, pulses(5000, 6000, 90), 6000, ZONES);
        check(snapshot.getLong("pausedAt") == 5300 && snapshot.getLong("now") == 6000);
        check(Workouts.snapshot(resumed, new Workouts.Pulses(), 6001, ZONES).isNull("pausedAt"));
    }

    private static void closing() throws JSONException {
        Workouts.Session live = Workouts.Session.begin(1, "Other", 100);
        check(!live.stale(100 + Workouts.STALE - 1) && live.stale(100 + Workouts.STALE));
        check(!live.finish(200).stale(100 + 2 * Workouts.STALE));
        check(Workouts.closeAt(100, 2000) == 2000);
        check(Workouts.closeAt(100, -1) == 100 + Workouts.STALE);
        check(Workouts.closeAt(100, 100 + 2 * Workouts.STALE) == 100 + Workouts.STALE);
        // A pause pressed after the last pulse is where such a workout ends.
        Workouts.Session cut = live.pause(3000).finish(Workouts.closeAt(100, 2000));
        check(cut.end == 3000 && cut.pauses.isEmpty() && cut.activeSec(0) == 2900);
        // Under a minute of active time is discarded by the store.
        check(live.finish(159).activeSec(0) < Workouts.MIN_ACTIVE);
        check(live.finish(160).activeSec(0) == Workouts.MIN_ACTIVE);
        check(live.pause(130).finish(1000).activeSec(0) < Workouts.MIN_ACTIVE);
    }

    // The wall clock steps back between actions.
    private static void clockStep() throws JSONException {
        Workouts.Session s = Workouts.Session.begin(1, "Run", 1000).pause(1001).resume(1500)
                .pause(1002).resume(1010);
        check(s.activeSec(1500) >= 0 && s.pausedSec(1500) == 499 && s.pauses.size() == 1);
        check(s.pause(900).pausedAt() == 1500 && s.addSet(8, 900).sets.get(0)[1] == 1500);
        Workouts.Session later = s.addSet(8, 1600);
        check(later.finish(1200).end == 1600 && later.pause(1200).pausedAt() == 1600);
        check(later.pause(1700).resume(1200).pausedSec(1700) == 499);
        for (long now : new long[]{900, 1010, 1499, 1500, 2000}) {
            for (Workouts.Session step : new Workouts.Session[]{s, s.pause(now), later.finish(now)}) {
                check(step.activeSec(now) >= 0);
                Workouts.detail(step, pulses(990, 1700, 120), now, ZONES);
            }
        }
        // Even overlapping pauses give empty series instead of failing.
        Workouts.Session bad = Workouts.Session.read(1, "Run", 1000, null, "live",
                "[[1001,1500],[1002,1500]]", "[]");
        check(bad.activeSec(1500) < 0);
        JSONObject detail = Workouts.detail(bad, pulses(1000, 1500, 120), 1500, ZONES);
        check(detail.getJSONArray("trace").length() == 0 && detail.getJSONArray("series").length() == 0);
    }

    // The page reads a null workout as ended, so a failure never sends one.
    private static void failedSnapshot() throws JSONException {
        Workouts.Tail tail = new Workouts.Tail();
        Workouts.Session s = Workouts.Session.begin(4, "Ride", 1000);
        Workouts.Tail.Reader good = (from, to, into) -> {
            for (long t = from; t <= to; t++) into.add(t, 130);
        };
        Workouts.Tail.Reader broken = (from, to, into) -> { throw new IllegalStateException(); };
        JSONObject bare = tail.field(s, 1100, ZONES, 0, broken);
        JSONObject full = tail.field(s, 1100, ZONES, 0, good);
        check(bare.length() == full.length());
        for (java.util.Iterator<String> keys = full.keys(); keys.hasNext();) check(bare.has(keys.next()));
        check(bare.getLong("id") == 4 && bare.getString("state").equals("live") && bare.getInt("activeSec") == 0
                && bare.getJSONArray("trace").length() == 0 && bare.isNull("avg") && bare.isNull("end"));
        check(tail.field(s, 1200, ZONES, 0, broken).toString().equals(full.toString()));
        JSONObject paused = tail.field(s.pause(1150), 1200, ZONES, 0, broken);
        check(paused.getString("state").equals("paused") && paused.getLong("pausedAt") == 1150
                && paused.getInt("activeSec") == 100 && full.getString("state").equals("live"));
        // Another workout never inherits them, nor does one after clear().
        check(tail.field(Workouts.Session.begin(5, "Ride", 1000), 1200, ZONES, 0, broken).getInt("activeSec") == 0);
        check(tail.field(Workouts.Session.begin(4, "Ride", 1001), 1200, ZONES, 0, broken).getInt("activeSec") == 0);
        tail.clear();
        check(tail.field(s, 1200, ZONES, 0, broken).getInt("activeSec") == 0);
    }

    private static void closeGuard() throws JSONException {
        Workouts.Session open = Workouts.Session.begin(1, "Run", 1000);
        long[] read = new long[2];
        Workouts.Close close = new Workouts.Close(open, 1100, ZONES, (from, to, into) -> {
            read[0] = from;
            read[1] = to;
            into.add(from, 150);
        });
        check(read[0] == 1000 && read[1] == 1100 && close.done.state.equals("done"));
        check(new JSONObject(close.summary).getInt("observedSec") == 1);
        // Anything done to the workout while it was read rejects the commit.
        check(close.fits(open) && !close.fits(null) && !close.fits(open.addSet(3, 1050))
                && !close.fits(open.pause(1050)) && !close.fits(open.retype("Walk")));
        check(new Workouts.Close(open, 1059, ZONES, (from, to, into) -> check(false)).summary == null);
    }

    // A write is judged against the clock after its commit.
    private static void lateReport() throws JSONException {
        long now = System.currentTimeMillis() / 1000;
        TreeMap<Long, Integer> store = new TreeMap<>();
        Workouts.Tail tail = new Workouts.Tail();
        Workouts.Session s = Workouts.Session.begin(1, "Run", now - 1000);
        Workouts.Tail.Reader reader = (from, to, into) -> {
            for (Map.Entry<Long, Integer> e : store.subMap(from, true, to, true).entrySet()) {
                into.add(e.getKey(), e.getValue());
            }
        };
        tail.snapshot(s, now, ZONES, 0, reader);
        store.put(now - 500, 130);
        tail.wrote(now - 500, now - 500);
        check(tail.snapshot(s, now, ZONES, 0, reader).getInt("observedSec") == 1);
    }

    private static void figures() throws JSONException {
        Workouts.Session done = Workouts.Session.begin(1, "Run", 0).finish(600);
        JSONObject missing = Workouts.detail(done, new Workouts.Pulses(), 600, ZONES);
        check(missing.isNull("avg") && missing.isNull("max") && missing.isNull("maxAt")
                && missing.isNull("load") && missing.isNull("drop") && missing.getInt("observedSec") == 0);
        check(missing.getJSONArray("trace").length() == 50 && missing.getJSONArray("trace").isNull(0));
        check(missing.getJSONArray("five").getJSONArray(1).isNull(2));
        check(Workouts.item(done, pulses(0, 59, 150), 600, ZONES).isNull("load"));

        Workouts.Pulses edges = new Workouts.Pulses();
        int[] values = {29, 30, 99, 100, 119, 120, 139, 140, 159, 160, 179, 180, 240, 241};
        for (int i = 0; i < values.length; i++) edges.add(i, values[i]);
        JSONObject item = Workouts.item(done, edges, 600, ZONES);
        check(item.getInt("observedSec") == 12 && item.getInt("max") == 240 && item.getLong("maxAt") == 12);
        check(item.getJSONArray("zones").toString().equals("[2,2,2,2,2,2]"));

        // Late history adds seconds, so a recomputation replaces the saved figures.
        JSONObject early = Workouts.detail(done, pulses(0, 200, 110), 600, ZONES);
        JSONObject late = Workouts.detail(done, pulses(0, 600, 130), 700, ZONES);
        check(early.getInt("avg") == 110 && late.getInt("avg") == 130
                && late.getDouble("load") > early.getDouble("load"));
        check(Workouts.latest(late, early) == late);
        // Expired samples leave the saved figures, under the row's current fields.
        JSONObject gone = Workouts.detail(done.retype("Walk"), new Workouts.Pulses(), 700, ZONES);
        JSONObject kept = Workouts.latest(gone, new JSONObject(late.toString()));
        check(kept.getInt("avg") == 130 && kept.getString("type").equals("Walk")
                && kept.getInt("observedSec") == 600);
        check(Workouts.latest(early, null) == early);
        JSONObject brief = Workouts.brief(kept);
        check(!brief.has("series") && !brief.has("five") && !brief.has("drop") && brief.has("trace"));
    }

    private static void drop() throws JSONException {
        Workouts.Session done = Workouts.Session.begin(1, "Run", 0).finish(1000);
        Workouts.Pulses p = new Workouts.Pulses();
        for (long t = 990; t < 1000; t++) p.add(t, t < 995 ? 160 : 161);
        for (long t = 1000; t <= 1200; t++) {
            if (t >= 1115 && t <= 1125) continue;
            p.add(t, t >= 1055 && t <= 1065 ? 130 : 140);
        }
        JSONObject drop = Workouts.detail(done, p, 1300, ZONES).getJSONObject("drop");
        check(drop.getDouble("at0") == 160.5 && drop.getDouble("after60") == 130 && drop.isNull("after120"));
        JSONArray series = drop.getJSONArray("series");
        check(series.getJSONArray(0).getInt(0) == 0 && series.length() == 181 - 11);
        check(series.getJSONArray(series.length() - 1).getInt(0) == 180);

        Workouts.Pulses sparse = new Workouts.Pulses();
        sparse.add(995, 150);
        sparse.add(1065, 120);
        sparse.add(1126, 110);
        drop = Workouts.detail(done, sparse, 1300, ZONES).getJSONObject("drop");
        check(drop.getDouble("after60") == 120 && drop.isNull("after120"));
        // Nothing before the end, or nothing after it yet.
        check(Workouts.detail(done, pulses(1000, 1100, 100), 1300, ZONES).isNull("drop"));
        check(Workouts.detail(done, pulses(900, 1000, 100), 1300, ZONES).isNull("drop"));
        // A saved drop survives when only the samples after the end have expired.
        JSONObject had = Workouts.detail(done, p, 1300, ZONES);
        JSONObject now = Workouts.detail(done, pulses(900, 1000, 100), 1300, ZONES);
        now.put("observedSec", had.getInt("observedSec"));
        check(!Workouts.latest(now, had).isNull("drop"));
    }

    private static List<DayViews.Past> previous(LocalDate today, TreeMap<Long, int[]> pulse) {
        List<DayViews.Past> result = new ArrayList<>();
        for (int back = 7; back >= 1; back--) {
            result.add(DayViews.past(today.minusDays(back), BERLIN, pulse));
        }
        return result;
    }

    private static JSONObject view(LocalDate date, int hour, TreeMap<Long, int[]> pulse) throws JSONException {
        long now = date.atTime(hour, 2).atZone(BERLIN).toEpochSecond();
        return DayViews.day(now, BERLIN, pulse, new TreeMap<>(), null, previous(date, pulse));
    }

    // {observed, sum, active, weight} for every block in [from, to).
    private static void fill(TreeMap<Long, int[]> pulse, long from, long to, int active) {
        for (long t = from; t < to; t += 300) pulse.put(t, new int[]{300, 300 * 70, active, active});
    }

    private static void days() throws JSONException {
        LocalDate spring = LocalDate.of(2026, 3, 29), autumn = LocalDate.of(2026, 10, 25);
        TreeMap<Long, int[]> pulse = new TreeMap<>();
        long midnight = spring.atStartOfDay(BERLIN).toEpochSecond();
        long next = spring.plusDays(1).atStartOfDay(BERLIN).toEpochSecond();
        check(next - midnight == 23 * 3600);
        fill(pulse, midnight, next, 60);
        JSONArray hours = view(spring, 23, pulse).getJSONArray("hours");
        JSONObject today = hours.getJSONObject(6);
        check(hours.length() == 7 && hours.getJSONObject(0).getString("date").equals("2026-03-23"));
        JSONArray active = today.getJSONArray("active");
        check(active.length() == 24 && active.getInt(1) == 12 && active.getInt(2) == 0
                && active.getInt(3) == 12);

        pulse.clear();
        midnight = autumn.atStartOfDay(BERLIN).toEpochSecond();
        fill(pulse, midnight, midnight + 25 * 3600, 60);
        active = view(autumn, 23, pulse).getJSONArray("hours").getJSONObject(6).getJSONArray("active");
        check(active.getInt(1) == 12 && active.getInt(2) == 24 && active.getInt(3) == 12);

        // Bins, cumulative load and coverage end at the last completed block.
        LocalDate date = LocalDate.of(2026, 6, 10);
        long now = date.atTime(12, 2).atZone(BERLIN).toEpochSecond();
        long end = now / 300 * 300;
        midnight = date.atStartOfDay(BERLIN).toEpochSecond();
        pulse.clear();
        fill(pulse, midnight, midnight + 3600, 300);
        pulse.put(end - 300, new int[]{150, 150 * 80, 0, 0});
        PixelWellness.Bin still = new PixelWellness.Bin(end - 300);
        still.motion = 200;
        still.moving = 50;
        TreeMap<Long, PixelWellness.Bin> motion = new TreeMap<>();
        motion.put(still.t, still);
        JSONObject day = DayViews.day(now, BERLIN, pulse, motion, new JSONArray(), previous(date, pulse));
        JSONArray bins = day.getJSONArray("bins"), coverage = day.getJSONArray("coverage");
        check(bins.length() == 288 && bins.getJSONArray(0).getLong(0) == end - 86400);
        check(bins.getJSONArray(143).isNull(3) && bins.getJSONArray(143).isNull(1)); // before midnight
        check(bins.getJSONArray(144).getDouble(3) == Workouts.score(300));
        check(bins.getJSONArray(287).getDouble(3) == Workouts.score(3600)
                && bins.getJSONArray(287).getInt(1) == 80 && bins.getJSONArray(287).getDouble(2) == .25);
        check(bins.getJSONArray(200).isNull(1) && bins.getJSONArray(200).isNull(2));
        check(coverage.length() == 96 && coverage.getInt(48) == 100 && coverage.getInt(95) == 17
                && coverage.getInt(0) == 0);
        check(day.isNull("usualLoad") && day.getJSONArray("stress").length() == 0);
        check(view(date, 12, pulse).isNull("stress"));

        // Usual load needs three of the previous seven days with 8 h observed.
        for (int back = 1; back <= 4; back++) {
            long start = date.minusDays(back).atStartOfDay(BERLIN).toEpochSecond();
            fill(pulse, start, start + (back < 3 ? 8 : 7) * 3600, 30 * back);
        }
        check(view(date, 12, pulse).isNull("usualLoad"));
        long third = date.minusDays(3).atStartOfDay(BERLIN).toEpochSecond();
        fill(pulse, third, third + 8 * 3600, 90);
        JSONArray usual = view(date, 12, pulse).getJSONArray("usualLoad");
        check(usual.length() == 48 && usual.getJSONArray(0).getInt(0) == 1800
                && usual.getJSONArray(47).getInt(0) == 86400);
        check(usual.getJSONArray(0).getDouble(1) == Workouts.score(6 * 60)); // median day is two back
        check(usual.getJSONArray(47).getDouble(1) == Workouts.score(96 * 60));
    }

    private static void night() throws JSONException {
        TreeMap<Long, PixelWellness.Bin> bins = new TreeMap<>();
        PixelWellness.Bin b = new PixelWellness.Bin(3000);
        b.seconds = 300;
        b.sum = 300 * 55;
        b.motion = 30;
        bins.put(b.t, b);
        TreeMap<Long, double[]> vitals = new TreeMap<>();
        vitals.put(3000L, new double[]{41.26, Double.NaN});
        vitals.put(3300L, new double[]{40, 12.5});
        JSONArray rows = DayViews.night(3000, 3600, 100_000, bins, vitals);
        check(rows.getJSONArray(0).getLong(0) == 1200 && rows.getJSONArray(rows.length() - 1).getLong(0) == 5100);
        JSONArray row = rows.getJSONArray(6);
        check(row.getInt(1) == 55 && row.isNull(2) && row.getDouble(3) == 41.3 && row.isNull(4));
        check(rows.getJSONArray(7).isNull(1) && rows.getJSONArray(7).getDouble(4) == 12.5);
        check(DayViews.night(3000, 3600, 3900, bins, vitals).length() == 9);
    }

    private static WorkoutFinder.Window window(int slot, double bpm, int active, Double moving) {
        return new WorkoutFinder.Window(slot * 300L, bpm, 300, active, moving);
    }

    // One window per letter: q qualifies, - does not, space leaves it out.
    private static List<WorkoutFinder.Window> windows(String shape, double bpm) {
        List<WorkoutFinder.Window> result = new ArrayList<>();
        for (int i = 0; i < shape.length(); i++) {
            if (shape.charAt(i) == 'q') result.add(window(i, bpm, 200, .5));
            else if (shape.charAt(i) == '-') result.add(window(i, 70, 0, .1));
        }
        return result;
    }

    private static List<WorkoutFinder.Found> find(List<WorkoutFinder.Window> windows, long... excluded) {
        List<long[]> spans = new ArrayList<>();
        if (excluded.length > 0) spans.add(excluded);
        return WorkoutFinder.find(new ArrayList<>(), windows, 60., spans, ZONES, 100 * 300);
    }

    private static void finder() {
        List<WorkoutFinder.Found> found = find(windows("qqq--", 125));
        check(found.size() == 1 && found.get(0).start == 0 && found.get(0).end == 900
                && found.get(0).type.equals("Other"));
        check(find(windows("qq-q--", 125)).get(0).end == 1200);
        check(find(windows("qq q--", 125)).size() == 1); // a missing window is one gap too
        check(find(windows("qq--q--", 125)).isEmpty());
        check(find(windows("qq--", 125)).isEmpty());     // too short
        check(find(windows("q-q--", 125)).isEmpty());
        // Only one gap inside a run. A second one ends it.
        found = find(windows("qq-q-qqq--", 125));
        check(found.size() == 2 && found.get(0).end == 1200 && found.get(1).start == 1500);
        // Without detailed motion the kind stays open, and only a clear pulse asks.
        check(find(windows("qqq--", 119.9)).isEmpty());
        check(find(windows("qqq--", 120)).get(0).type.equals("Other"));

        // Touching is not overlapping. Rests, workouts and dismissals all exclude.
        check(find(windows("qqq--", 125), 899, 2000).isEmpty());
        check(find(windows("qqq--", 125), 900, 2000).size() == 1);
        check(find(windows("qqq--", 125), 0, 1).isEmpty());
        check(find(windows("qqq--", 125), 0, Long.MAX_VALUE).isEmpty());
        // A run which can still grow is not suggested yet.
        check(WorkoutFinder.find(new ArrayList<>(), windows("qqq-", 125), null, new ArrayList<>(), ZONES, 1200).isEmpty());
        check(WorkoutFinder.find(new ArrayList<>(), windows("qqq--", 125), null, new ArrayList<>(), ZONES, 1500).size() == 1);

        check(!WorkoutFinder.qualifies(window(0, 150, 300, null), 60.)); // unknown motion
        check(!WorkoutFinder.qualifies(window(0, 150, 300, .34), 60.));
        check(WorkoutFinder.qualifies(window(0, 150, 150, .35), null));
        check(!WorkoutFinder.qualifies(window(0, 94, 149, .9), 60.));
        check(WorkoutFinder.qualifies(window(0, 95, 0, .9), 60.));
        check(!WorkoutFinder.qualifies(window(0, 95, 0, .9), null));
        check(!WorkoutFinder.qualifies(new WorkoutFinder.Window(0, 150., 209, 200, .9), 60.));
        check(WorkoutFinder.qualifies(new WorkoutFinder.Window(0, 150., 210, 200, .9), 60.));
    }

    // One minute per letter. Capitals are strength-like windows, a dash is a
    // minute with too little motion and a space leaves it out.
    private static List<ExerciseModel.Minute> minutes(String shape) {
        List<ExerciseModel.Minute> result = new ArrayList<>();
        for (int i = 0; i < shape.length(); i++) {
            char c = shape.charAt(i);
            if (c == ' ') continue;
            int kind = Math.max(0, ExerciseModel.LETTERS.indexOf(c));
            result.add(new ExerciseModel.Minute(i * 60L, c == '-' ? 5 : 12, kind,
                    kind == ExerciseModel.WALK ? 100 : kind == ExerciseModel.RUN ? 160 : 0, kind == ExerciseModel.GYM ? 12 : 0));
        }
        return result;
    }

    private static String moved(String shape, String pulse, double bpm, long... excluded) {
        List<long[]> spans = new ArrayList<>();
        if (excluded.length > 0) spans.add(excluded);
        StringBuilder out = new StringBuilder();
        for (WorkoutFinder.Found f : WorkoutFinder.find(minutes(shape), windows(pulse, bpm), 60., spans, ZONES,
                shape.length() * 60L)) {
            out.append(f.type).append(' ').append(f.start / 60).append('-').append(f.end / 60).append(' ');
        }
        return out.toString().trim();
    }

    private static String times(String s, int n) {
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < n; i++) out.append(s);
        return out.toString();
    }

    private static void movement() throws JSONException {
        String rest = times("s", 12);
        // Times come from the steps, not from a five-minute grid.
        check(moved("ss" + times("w", 10) + rest, "", 0).equals("Walk 2-12"));
        check(moved("ss" + times("w", 9) + rest, "", 0).isEmpty());
        check(moved("wwwwoowwww" + rest, "", 0).equals("Walk 0-10"));        // a road to cross
        check(moved("wwwwwooowwwww" + rest, "", 0).isEmpty());               // two short ones
        check(moved(times("woo", 6) + rest, "", 0).isEmpty());               // mostly something else
        check(moved("wwwww--www" + rest, "", 0).equals("Walk 0-10"));
        check(moved("rrr" + rest, "", 0).equals("Run 0-3"));
        check(moved("rr" + rest, "", 0).isEmpty());
        check(moved("wwwwwwwrrrrrwwrrrwww" + rest, "", 0).equals("Run 0-20"));
        check(moved(times("w", 20) + "rrr" + times("w", 7) + rest, "", 0).equals("Walk 0-30")); // for the bus
        // A ride needs a raised pulse, or it may be a bus.
        check(moved(times("d", 10) + rest, "qq--", 75).equals("Ride 0-10"));
        check(moved(times("d", 10) + rest, "qq--", 74).isEmpty());
        check(moved(times("d", 10) + rest, "", 0).isEmpty());
        check(moved(times("d", 7) + rest, "qq--", 90).isEmpty());
        // One which may still grow waits, and its pulse asks nothing meanwhile.
        check(moved(times("w", 20) + times("s", 9), "qqqq--", 130).isEmpty());
        check(moved(times("w", 20) + times("s", 10), "qqqq--", 130).equals("Walk 0-20"));
        check(moved(times("w", 20) + rest, "", 0, 0, 1).isEmpty());
        check(moved(times("w", 20) + rest, "", 0, 1200, 9000).equals("Walk 0-20"));

        // Sets are a quarter strength-like windows over a raised pulse.
        String sets = times("gsss", 5), chores = times("gssss", 4);
        check(moved(sets + rest, "qqqq--", 100).equals("Strength 0-20"));
        check(moved(chores + rest, "qqqq--", 100).isEmpty());                // housework
        check(moved(chores + rest, "qqqq--", 120).equals("Other 0-20"));
        // A still wrist and a working pulse, as on a fixed bicycle.
        List<WorkoutFinder.Window> still = new ArrayList<>();
        for (int i = 0; i < 4; i++) still.add(new WorkoutFinder.Window(i * 300L, 130., 300, 300, .02));
        check(WorkoutFinder.find(minutes(times("s", 20)), still, 60., new ArrayList<>(), ZONES, 9000).size() == 1);
        check(WorkoutFinder.find(new ArrayList<>(), still, 60., new ArrayList<>(), ZONES, 9000).isEmpty());

        // The saved record: one letter a minute, pauses left out.
        List<long[]> pauses = new ArrayList<>();
        pauses.add(new long[]{120, 180});
        Workouts.Session s = new Workouts.Session(1, "Run", 30, 330L, Workouts.DONE, pauses, new ArrayList<>());
        JSONObject m = Workouts.motion(s, minutes("wrrr-ow"));
        check(m.getString("kinds").equals("wr-r-o") && m.getInt("known") == 4 && m.getInt("run") == 2
                && m.getInt("walk") == 1 && m.getInt("steps") == 420 && m.getInt("runPace") == 160 && m.getLong("from") == 0);
        check(Workouts.motion(s, new ArrayList<>()) == null && Workouts.motion(s, minutes("------")) == null);
        // Minutes expire first. The fuller record stays.
        Workouts.Pulses pulses = new Workouts.Pulses();
        for (int t = 30; t < 330; t++) pulses.add(t, 120);
        JSONObject saved = Workouts.detail(s, pulses, 400, ZONES).put("motion", m);
        JSONObject later = Workouts.latest(Workouts.detail(s, pulses, 400, ZONES).put("motion", JSONObject.NULL),
                new JSONObject(saved.toString()));
        check(later.getJSONObject("motion").getInt("known") == 4);
        later = Workouts.latest(Workouts.detail(s, new Workouts.Pulses(), 400, ZONES).put("motion", JSONObject.NULL),
                new JSONObject(saved.toString()));
        check(later.getInt("avg") == 120 && later.getJSONObject("motion").getInt("known") == 4);
        check(!Workouts.brief(later).getJSONObject("motion").has("kinds") && later.getJSONObject("motion").has("walkPace"));
    }

    // The kept snapshot must equal a full read, whatever was written meanwhile.
    private static void incremental() throws JSONException {
        Random random = new Random(5);
        long start = 10_000, now = start;
        TreeMap<Long, Integer> store = new TreeMap<>();
        Workouts.Tail tail = new Workouts.Tail();
        Workouts.Session s = Workouts.Session.begin(1, "Run", start);
        long[] rows = {0};
        Workouts.Tail.Reader reader = (from, to, into) -> {
            for (Map.Entry<Long, Integer> e : store.subMap(from, true, to, true).entrySet()) {
                into.add(e.getKey(), e.getValue());
                rows[0]++;
            }
        };
        long full = 0, late = 0;
        for (int step = 0; step < 4000; step++) {
            now += 3;
            for (long t = now - 3; t < now; t++) {
                if (random.nextInt(8) != 0) store.put(t, 60 + random.nextInt(150));
            }
            if (random.nextInt(5) == 0) { // recent, so it is not reported
                long t = now - random.nextInt(178);
                store.put(t, 60 + random.nextInt(150));
                tail.wrote(t, t, now);
            }
            if (random.nextInt(40) == 0 && now - start > 400) { // history or Mac import
                long first = start - 200 + random.nextInt((int)(now - start)), last = first + random.nextInt(90);
                for (long t = first; t <= last; t++) store.put(t, 60 + random.nextInt(150));
                tail.wrote(first, last, now);
                late++;
            }
            if (random.nextInt(150) == 0) {
                Workouts.Session next = s.state.equals("live") ? s.pause(now - 1) : s.resume(now - 1);
                s = random.nextBoolean() ? next : next.addSet(5, now);
            }
            Workouts.Pulses all = new Workouts.Pulses();
            for (Map.Entry<Long, Integer> e : store.subMap(start, true, now, true).entrySet()) {
                all.add(e.getKey(), e.getValue());
                full++;
            }
            check(tail.snapshot(s, now, ZONES, 0, reader).toString()
                    .equals(Workouts.snapshot(s, all, now, ZONES).toString()));
        }
        check(late > 50 && rows[0] * 4 < full);
        // Another workout in the same store starts from its own pulses.
        Workouts.Session other = Workouts.Session.begin(2, "Walk", now - 600);
        Workouts.Pulses own = new Workouts.Pulses();
        for (Map.Entry<Long, Integer> e : store.subMap(now - 600, true, now, true).entrySet()) {
            own.add(e.getKey(), e.getValue());
        }
        check(tail.snapshot(other, now, ZONES, 0, reader).toString()
                .equals(Workouts.snapshot(other, own, now, ZONES).toString()));

        // Between full reads only the last three minutes are read.
        long before = rows[0];
        tail.clear();
        tail.snapshot(s, now, ZONES, 0, reader);
        long whole = rows[0] - before;
        before = rows[0];
        tail.snapshot(s, now + 3, ZONES, 0, reader);
        long recent = rows[0] - before;
        check(recent <= 181 && whole > 20 * recent);
        // Writes which end before the workout start do not force a full read.
        tail.wrote(start - 500, start - 1, now + 3);
        before = rows[0];
        tail.snapshot(s, now + 6, ZONES, 0, reader);
        check(rows[0] - before <= 181);
        tail.wrote(start - 500, start, now + 6);
        before = rows[0];
        tail.snapshot(s, now + 9, ZONES, 0, reader);
        check(rows[0] - before > 20 * recent);
        // Once a minute, and after a new collection start, everything is read.
        before = rows[0];
        tail.snapshot(s, now + 9 + Workouts.Tail.REBUILD, ZONES, 0, reader);
        check(rows[0] - before > 20 * recent);
        before = rows[0];
        tail.snapshot(s, now + 12 + Workouts.Tail.REBUILD, ZONES, 1000, reader);
        check(rows[0] - before > 20 * recent);
        // A failed read leaves nothing half built.
        try {
            tail.snapshot(s, now + 15 + Workouts.Tail.REBUILD, ZONES, 0, (from, to, into) -> {
                into.add(from, 100);
                throw new IllegalStateException();
            });
            check(false);
        } catch (IllegalStateException expected) {
            Workouts.Pulses all = new Workouts.Pulses();
            for (Map.Entry<Long, Integer> e : store.tailMap(start, true).entrySet()) all.add(e.getKey(), e.getValue());
            long later = now + 18 + Workouts.Tail.REBUILD;
            check(tail.snapshot(s, later, ZONES, 0, reader).toString()
                    .equals(Workouts.snapshot(s, all, later, ZONES).toString()));
        }
    }

    // Zone figures follow the active thresholds while the samples exist.
    private static void thresholds() throws JSONException {
        int[] other = {90, 110, 130, 150, 170};
        Workouts.Session done = Workouts.Session.begin(1, "Run", 0).finish(600);
        long later = 600 + Workouts.SETTLE;
        LongSupplier held = () -> 500;
        JSONObject saved = new JSONObject(
                Workouts.detail(done, pulses(0, 781, 115), later, ZONES).toString());
        check(Workouts.reuse(done, saved, later, ZONES.clone(), held));
        check(!Workouts.reuse(done, saved, later, other, held));
        JSONObject unmarked = new JSONObject(saved.toString());
        unmarked.remove("limits");
        check(!Workouts.reuse(done, unmarked, later, ZONES, held));

        JSONObject again = Workouts.latest(Workouts.detail(done, pulses(0, 781, 115), later, other),
                new JSONObject(saved.toString()));
        check(again.getJSONArray("zones").toString().equals("[0,0,600,0,0,0]"));
        check(Workouts.reuse(done, again, later, other, held));

        // Expired samples keep the old figures, and are not tried twice.
        JSONObject kept = Workouts.latest(Workouts.detail(done, new Workouts.Pulses(), later, other),
                new JSONObject(saved.toString()));
        check(kept.getInt("observedSec") == 600
                && kept.getJSONArray("zones").toString().equals("[0,600,0,0,0,0]"));
        kept = new JSONObject(kept.toString());
        check(Workouts.reuse(done, kept, later, other, held) && Workouts.reuse(done, kept, later, ZONES, held));

        for (JSONObject out : new JSONObject[]{Workouts.current(new JSONObject(kept.toString()), done),
                Workouts.brief(new JSONObject(kept.toString())), Workouts.shown(again)}) {
            check(!out.has("limits") && !out.has("checked") && !out.has("held"));
        }
    }

    private static void reuse() throws JSONException {
        Workouts.Session done = Workouts.Session.begin(1, "Run", 0).finish(600);
        long settled = 600 + Workouts.SETTLE;
        int[] asked = {0};
        LongSupplier held = () -> { asked[0]++; return 500; };
        JSONObject whole = Workouts.detail(done, pulses(0, 781, 120), settled, ZONES);
        check(Workouts.complete(whole) && !Workouts.reuse(done, whole, settled - 1, ZONES, held));
        check(Workouts.reuse(done, whole, settled, ZONES, held) && asked[0] == 0);
        check(!Workouts.reuse(done, null, settled, ZONES, held));
        check(!Workouts.reuse(Workouts.Session.begin(2, "Run", 0), whole, settled, ZONES, held));

        JSONObject gaps = Workouts.detail(done, pulses(0, 500, 120), settled, ZONES);
        check(!Workouts.complete(gaps) && !Workouts.reuse(done, gaps, settled, ZONES, held));
        gaps.put("held", 500);
        check(Workouts.reuse(done, gaps, settled, ZONES, held));
        gaps.put("held", 499); // more pulse has been committed since
        check(!Workouts.reuse(done, gaps, settled, ZONES, held) && asked[0] == 3);
        // All of the workout but not all of the drop tail is still a gap.
        check(!Workouts.complete(Workouts.detail(done, pulses(0, 700, 120), settled, ZONES)));

        JSONObject shown = Workouts.current(gaps, done.retype("Walk"));
        check(!shown.has("held") && shown.getString("type").equals("Walk") && shown.getInt("avg") == 120);
        gaps.put("held", 1);
        check(!Workouts.brief(gaps).has("held"));
    }

    private static void cache() {
        DayViews.Cache cache = new DayViews.Cache();
        LocalDate date = LocalDate.of(2026, 6, 10), oldest = date.minusDays(7);
        long noon = date.atTime(12, 0).atZone(BERLIN).toEpochSecond();
        TreeMap<Long, int[]> pulse = new TreeMap<>();
        fill(pulse, noon, noon + 3600, 60);
        DayViews.Past past = DayViews.past(date, BERLIN, pulse);
        check(past.observed == 3600 && past.minutes[12] == 12 && past.load[23] == 0 && past.load[47] > 0);

        long seen = cache.open(BERLIN, ZONES, 0, oldest);
        cache.put(seen, past);
        check(cache.get(date) == past);
        cache.changed(noon + 86400); // another day
        check(cache.get(date) == past);
        cache.changed(noon);
        check(cache.get(date) == null);
        cache.put(seen, past); // read before that change
        check(cache.get(date) == null);

        for (int change = 0; change < 4; change++) {
            seen = cache.open(BERLIN, ZONES, 0, oldest);
            cache.put(seen, past);
            check(cache.get(date) == past);
            if (change == 0) cache.open(ZoneId.of("UTC"), ZONES, 0, oldest);
            else if (change == 1) cache.open(BERLIN, ZONES.clone(), 0, oldest);
            else if (change == 2) cache.open(BERLIN, ZONES, 1, oldest);
            else cache.open(BERLIN, ZONES, 0, date.plusDays(1));
            check(cache.get(date) == null);
        }
    }

    public static void main(String[] args) throws JSONException {
        pauses();
        reopen();
        closing();
        clockStep();
        failedSnapshot();
        closeGuard();
        lateReport();
        figures();
        drop();
        days();
        night();
        finder();
        movement();
        incremental();
        reuse();
        thresholds();
        cache();
        System.out.println("Workout pauses, reopening, closing, late samples, missing pulse, zones, drop, " +
                "day and night shaping, DST, finder, incremental snapshot, summary reuse and day cache passed");
    }
}
