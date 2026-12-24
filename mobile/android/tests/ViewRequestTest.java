package local.straplab.phone;

import local.straplab.phone.ViewRequest.Action;
import local.straplab.phone.ViewRequest.Kind;
import local.straplab.phone.ViewRequest.Title;

/** The page's title and link grammar. No Android service is required. */
public final class ViewRequestTest {
    private static void check(boolean ok) {
        if (!ok) throw new AssertionError();
    }

    private static void title(String text, boolean sensor, String view) {
        Title found = ViewRequest.title(text);
        check(found != null && found.sensor == sensor);
        check(view == null ? found.view == null : view.equals(found.view));
    }

    private static Action action(String url, Kind kind) {
        Action found = ViewRequest.action(url);
        check(found != null && found.kind == kind);
        return found;
    }

    private static void titles() {
        for (String prefix : new String[]{"Health", "Sensor"}) {
            boolean sensor = prefix.equals("Sensor");
            title("Strap Lab · " + prefix, sensor, null);
            for (String view : new String[]{"day", "workouts", "night:2026-12-22",
                    "workout:1", "workout:999999999999"}) {
                title("Strap Lab · " + prefix + " · " + view, sensor, view);
            }
        }
        for (String text : new String[]{
                null, "", "Strap Lab", "Strap Lab · Pixel 10", "Strap Lab · health",
                "strap lab · Health", "Strap Lab - Health", "Strap Lab · Health ",
                " Strap Lab · Health", "Strap Lab · Health\n", "Strap Lab · Health · ",
                "Strap Lab · Health · day ", "Strap Lab · Health · day\n",
                "Strap Lab · Health · days", "Strap Lab · Health · Day",
                "Strap Lab · Health · day · workouts", "Strap Lab · Health · night",
                "Strap Lab · Health · night:", "Strap Lab · Health · night:2026-1-02",
                "Strap Lab · Health · night:2026-12-222", "Strap Lab · Health · night:20261222",
                "Strap Lab · Health · night:٢٠٢٦-12-22", "Strap Lab · Health · workout",
                "Strap Lab · Health · workout:", "Strap Lab · Health · workout:-1",
                "Strap Lab · Health · workout:1a", "Strap Lab · Health · workout:1000000000000"}) {
            check(ViewRequest.title(text) == null);
        }
    }

    private static void sleep() {
        String a = "1797120000", b = "1797120900";
        Action saved = action("strap://sleep/save/s" + a + "-" + b + ",w" + b + "-1797121800", Kind.SLEEP_SAVE);
        check(saved.marks.size() == 2 && saved.marks.get(0).asleep && !saved.marks.get(1).asleep);
        check(saved.marks.get(0).start == 1797120000L && saved.marks.get(1).end == 1797121800L);
        check(action("strap://sleep/auto/w" + a + "-" + b, Kind.SLEEP_AUTO).marks.size() == 1);
        String many = "strap://sleep/save/s" + a + "-" + b;
        for (int i = 1; i < 24; i++) many += ",s" + a + "-" + b;
        action(many, Kind.SLEEP_SAVE);
        for (String bad : new String[]{many + ",s" + a + "-" + b, "strap://sleep/save/", "strap://sleep/save/x" + a + "-" + b,
                "strap://sleep/save/s" + a, "strap://sleep/save/s" + a + "-" + b + ",", "strap://sleep/save/s1-2",
                "strap://sleep/auto/w" + a + "-" + b + ",w" + a + "-" + b, "strap://sleep/drop/s" + a + "-" + b}) {
            check(ViewRequest.action(bad) == null);
        }
    }

    private static void actions() {
        sleep();
        action("strap://record", Kind.RECORD);
        action("strap://stop", Kind.STOP);
        action("strap://sync", Kind.SYNC);
        action("strap://connection", Kind.CONNECTION);
        action("strap://backup", Kind.BACKUP);
        action("strap://reload", Kind.RELOAD);
        for (int seconds : new int[]{300, 3600, 21600, 86400, 604800}) {
            check(action("strap://period/" + seconds, Kind.PERIOD).number == seconds);
        }
        for (String type : new String[]{"Run", "Walk", "Ride", "Strength", "Other"}) {
            check(type.equals(action("strap://workout/start/" + type, Kind.WORKOUT_START).type));
            Action retype = action("strap://workout/7/type/" + type, Kind.WORKOUT_TYPE);
            check(retype.id == 7 && type.equals(retype.type));
        }
        action("strap://workout/pause", Kind.WORKOUT_PAUSE);
        action("strap://workout/resume", Kind.WORKOUT_RESUME);
        action("strap://workout/finish", Kind.WORKOUT_FINISH);
        check(action("strap://workout/set/0", Kind.WORKOUT_SET).number == 0);
        check(action("strap://workout/set/12", Kind.WORKOUT_SET).number == 12);
        check(action("strap://workout/set/999", Kind.WORKOUT_SET).number == 999);
        check(action("strap://workout/42/keep", Kind.WORKOUT_KEEP).id == 42);
        check(action("strap://workout/42/dismiss", Kind.WORKOUT_DISMISS).id == 42);
        check(action("strap://workout/999999999999/delete", Kind.WORKOUT_DELETE).id == 999999999999L);
    }

    private static void rejected() {
        for (String url : new String[]{
                null, "", "strap://", "record", "strap:record", "strap:/record",
                "STRAP://record", "straps://record", "https://record", "intent://record",
                "https://straplab.invalid/strap://record",
                "strap://Record", "strap:///record", "strap://record/", "strap://record/now",
                "strap://record?x=1", "strap://record#x", "strap://record ", " strap://record",
                "strap://record\n", "strap://%72ecord", "strap://stop%20", "strap://pause",
                "strap://period", "strap://period/", "strap://period/0", "strap://period/600",
                "strap://period/0300", "strap://period/300/", "strap://period/3000",
                "strap://workout", "strap://workout/", "strap://workout/start",
                "strap://workout/start/", "strap://workout/start/run",
                "strap://workout/start/Swim", "strap://workout/start/Run/",
                "strap://workout/start/Ru%6E", "strap://workout/start/Run%20",
                "strap://workout/start/RunWalk", "strap://workout%2Fpause",
                "strap://workout/pause/", "strap://workout/pausenow", "strap://workout/set",
                "strap://workout/set/", "strap://workout/set/-1", "strap://workout/set/+1",
                "strap://workout/set/1000", "strap://workout/set/1.5", "strap://workout/set/١",
                "strap://workout/set/5/", "strap://workout/7", "strap://workout//keep",
                "strap://workout/-7/keep", "strap://workout/7/remove",
                "strap://workout/7/delete/", "strap://workout/7/delete/now",
                "strap://workout/1000000000000/delete", "strap://workout/7%2Fdelete",
                "strap://workout/7/type", "strap://workout/7/type/", "strap://workout/7/type/Swim",
                "strap://workout/x/type/Run", "strap://workout/7/type/Run/"}) {
            if (ViewRequest.action(url) != null) throw new AssertionError(url);
        }
    }

    public static void main(String[] args) {
        titles();
        actions();
        rejected();
        System.out.println("ViewRequestTest passed");
    }
}
