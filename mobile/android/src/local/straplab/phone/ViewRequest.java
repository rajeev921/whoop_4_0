package local.straplab.phone;

import java.util.ArrayList;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** What the bundled page may ask for: a view named in its title, or an action link. */
final class ViewRequest {
    static final class Title {
        final boolean sensor;
        final String view;

        private Title(boolean sensor, String view) {
            this.sensor = sensor;
            this.view = view;
        }
    }

    enum Kind {
        RECORD, STOP, SYNC, CONNECTION, BACKUP, RELOAD, PERIOD, WORKOUT_START, WORKOUT_PAUSE,
        WORKOUT_RESUME, WORKOUT_FINISH, WORKOUT_SET, WORKOUT_TYPE, WORKOUT_KEEP,
        WORKOUT_DISMISS, WORKOUT_DELETE, SLEEP_SAVE, SLEEP_AUTO
    }

    static final class Action {
        final Kind kind;
        final String type;
        final long id;
        final int number; // Seconds for PERIOD, repetitions for WORKOUT_SET.
        final List<SleepModel.Mark> marks; // Sleep times. One span for SLEEP_AUTO.

        private Action(Kind kind, String type, long id, int number) { this(kind, type, id, number, null); }

        private Action(Kind kind, String type, long id, int number, List<SleepModel.Mark> marks) {
            this.marks = marks;
            this.kind = kind;
            this.type = type;
            this.id = id;
            this.number = number;
        }
    }

    private static final String TYPE = "(Run|Walk|Ride|Strength|Other)";
    private static final Pattern TITLE = Pattern.compile("Strap Lab · (Health|Sensor)"
            + "(?: · (day|workouts|night:\\d{4}-\\d\\d-\\d\\d|workout:\\d{1,12}))?");
    private static final Pattern PERIOD = Pattern.compile("strap://period/(300|3600|21600|86400|604800)");
    private static final Pattern START = Pattern.compile("strap://workout/start/" + TYPE);
    private static final Pattern SET = Pattern.compile("strap://workout/set/(\\d{1,3})");
    private static final Pattern RETYPE = Pattern.compile("strap://workout/(\\d{1,12})/type/" + TYPE);
    private static final Pattern EDIT = Pattern.compile("strap://workout/(\\d{1,12})/(keep|dismiss|delete)");

    // "s" for asleep, "w" for awake, then start and end in epoch seconds.
    private static final String SPAN = "[sw]\\d{10}-\\d{10}";
    private static final Pattern SLEEP = Pattern.compile("strap://sleep/(save|auto)/(" + SPAN + "(?:," + SPAN + "){0,23})");

    private ViewRequest() { }

    static Title title(String text) {
        if (text == null) return null;
        Matcher m = TITLE.matcher(text);
        return m.matches() ? new Title("Sensor".equals(m.group(1)), m.group(2)) : null;
    }

    static Action action(String url) {
        if (url == null) return null;
        switch (url) {
            case "strap://record": return plain(Kind.RECORD);
            case "strap://stop": return plain(Kind.STOP);
            case "strap://sync": return plain(Kind.SYNC);
            case "strap://connection": return plain(Kind.CONNECTION);
            case "strap://backup": return plain(Kind.BACKUP);
            case "strap://reload": return plain(Kind.RELOAD);
            case "strap://workout/pause": return plain(Kind.WORKOUT_PAUSE);
            case "strap://workout/resume": return plain(Kind.WORKOUT_RESUME);
            case "strap://workout/finish": return plain(Kind.WORKOUT_FINISH);
            default: break;
        }
        Matcher m = PERIOD.matcher(url);
        if (m.matches()) return new Action(Kind.PERIOD, null, 0, Integer.parseInt(m.group(1)));
        m = START.matcher(url);
        if (m.matches()) return new Action(Kind.WORKOUT_START, m.group(1), 0, 0);
        m = SET.matcher(url);
        if (m.matches()) return new Action(Kind.WORKOUT_SET, null, 0, Integer.parseInt(m.group(1)));
        m = RETYPE.matcher(url);
        if (m.matches()) return new Action(Kind.WORKOUT_TYPE, m.group(2), Long.parseLong(m.group(1)), 0);
        m = SLEEP.matcher(url);
        if (m.matches()) {
            List<SleepModel.Mark> marks = new ArrayList<>();
            for (String span : m.group(2).split(",")) {
                marks.add(new SleepModel.Mark(Long.parseLong(span.substring(1, 11)),
                        Long.parseLong(span.substring(12)), span.charAt(0) == 's'));
            }
            boolean save = "save".equals(m.group(1));
            return !save && marks.size() > 1 ? null
                    : new Action(save ? Kind.SLEEP_SAVE : Kind.SLEEP_AUTO, null, 0, 0, marks);
        }
        m = EDIT.matcher(url);
        if (!m.matches()) return null;
        Kind kind = "keep".equals(m.group(2)) ? Kind.WORKOUT_KEEP
                : "dismiss".equals(m.group(2)) ? Kind.WORKOUT_DISMISS : Kind.WORKOUT_DELETE;
        return new Action(kind, null, Long.parseLong(m.group(1)), 0);
    }

    private static Action plain(Kind kind) { return new Action(kind, null, 0, 0); }
}
