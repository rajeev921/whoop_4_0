package local.straplab.phone;

import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/** Sleep and wake from five-minute blocks of pulse and movement. The Mac's
 * sleepmodel.py holds the same rules. Whole numbers only, so that the two
 * cannot differ by rounding. tests/sleep_vectors.json keeps them together.
 * Quiet wakefulness can still resemble sleep. */
final class SleepModel {
    static final int BLOCK = 300, DAY_BLOCKS = 288;
    static final int MIN_REFERENCE = 36;    // three hours of pulse before it counts
    static final int PULSE_SECONDS = 150;   // pulse seconds needed to compare a block
    static final int WORN_SECONDS = 60;     // below this the strap may be off the wrist
    static final int MOTION_SECONDS = 60;
    static final int FULL_SECONDS = 240;    // enough pulse to count the whole block
    static final int JOIN_AWAKE = 8;        // up to 40 min awake stays inside one sleep
    static final int JOIN_SPAN = 24;        // including lost signal, up to two hours
    static final int MAIN_SECONDS = 180 * 60, SHORT_MAIN_SECONDS = 60 * 60;
    static final int NAP_SECONDS = 20 * 60, ASK_SECONDS = 10 * 60;
    static final int NAP_PULSE = 55;        // percent of the way from resting to daytime pulse
    static final int SETTLED = 1800;        // a sleep has ended after 30 min
    static final int WAKE_BLOCKS = 3;
    static final int RESTLESS = 400;        // per mille of a block spent moving is not sleep
    static final int LONGEST = 14 * 3600;

    // Evidence for sleep in thousandths of a natural logarithm. Movement
    // decides. Pulse falls for hours after sleep begins and can be lower on a
    // quiet morning than in bed, so it only tips the balance, or helps when
    // movement is missing.
    private static final int[] MOTION_EDGES = {20, 50, 100, 150, 200, 300, 400, 550}; // moving, per mille
    private static final int[] MOTION_SCORE = {3000, 3000, 2250, 850, -300, -1800, -2300, -2700, -3500};
    private static final int[] PULSE_EDGES = {0, 20, 40, 60, 80, 100, 130}; // percent of the range
    private static final int[] PULSE_WITH_MOTION = {300, 285, 195, 75, -165, -195, -1285, -1905};
    private static final int[] PULSE_ALONE = {1000, 950, 650, 250, -550, -650, -950, -1350};
    private static final int RACING = 150, RACING_SCORE = -4000; // awake, however still
    private static final int STAY_ASLEEP = -57, WAKE = -2890, STAY_AWAKE = -17, SLEEP = -4094;
    private static final int UNKNOWN = Integer.MIN_VALUE;

    private SleepModel() { }

    static final class Block {
        final long t;
        final int seconds, pulse, moving;

        /** Pulse in tenths of a beat or -1. Moving per mille or -1. */
        Block(long t, int seconds, int pulse, int moving) {
            this.t = t;
            this.seconds = seconds;
            this.pulse = pulse;
            this.moving = moving;
        }
    }

    /** The owner's correction of one span. */
    static final class Mark {
        final long start, end;
        final boolean asleep;

        Mark(long start, long end, boolean asleep) {
            this.start = start;
            this.end = end;
            this.asleep = asleep;
        }
    }

    static final int MARKS = 24;

    /** Whole blocks within the recording, never the future. */
    static boolean valid(List<Mark> marks, long from, long now) {
        if (marks == null || marks.isEmpty() || marks.size() > MARKS) return false;
        for (Mark m : marks) {
            if (m.start % BLOCK != 0 || m.end % BLOCK != 0 || m.start < from || m.end > now
                    || m.end <= m.start || m.end - m.start > LONGEST) return false;
        }
        return true;
    }

    private static final class Row {
        final Block block;
        final int level;
        final boolean asleep, calm, marked;

        Row(Block block, int level, boolean asleep, boolean calm, boolean marked) {
            this.block = block;
            this.level = level;
            this.asleep = asleep;
            this.calm = calm;
            this.marked = marked;
        }
    }

    /** One sleep with the wake-ups inside it. Seconds are recorded sleep. */
    static final class Sleep {
        final List<Long> blocks;
        final List<long[]> wakes = new ArrayList<>();
        final long start, end;
        final Integer level;
        final boolean ended, marked;
        int seconds, measured;

        private Sleep(List<Long> times, Map<Long, Row> rows, long now) {
            blocks = times;
            start = times.get(0);
            end = times.get(times.size() - 1) + BLOCK;
            boolean owner = false;
            List<Integer> known = new ArrayList<>();
            for (long t : times) {
                Row row = rows.get(t);
                owner |= row.marked;
                seconds += row.marked || row.block.seconds >= FULL_SECONDS ? BLOCK : row.block.seconds;
                if (row.block.moving >= 0) measured += BLOCK;
                if (row.level != UNKNOWN) known.add(row.level);
            }
            marked = owner;
            Collections.sort(known);
            level = known.isEmpty() ? null : known.get((known.size() - 1) / 2);
            // Lost signal is not waking up, inside a sleep or at its end. Look
            // for a worn strap soon after, or the owner's word. One put back
            // hours later may follow a night that was cut off.
            long[] wake = null;
            for (long t = start; t < end; t += BLOCK) {
                Row row = rows.get(t);
                if (row == null || row.calm || !(row.marked || row.block.seconds >= WORN_SECONDS)) continue;
                if (wake == null || wake[1] != t) wakes.add(wake = new long[]{t, t});
                wake[1] = t + BLOCK;
            }
            Row next = rows.get(end);
            int worn = 0;
            for (int i = 0; i < SETTLED / BLOCK * 3; i++) {
                Row row = rows.get(end + i * (long)BLOCK);
                if (row != null && row.block.seconds >= PULSE_SECONDS) worn++;
            }
            ended = rows.get(end - BLOCK).marked || (next != null && next.marked)
                    || (now >= end + SETTLED && worn >= WAKE_BLOCKS);
        }
    }

    // Each block's pulse between the 10th and 60th percentile of the 24 hours
    // before it, in percent. Resting is 0, ordinary daytime 100.
    private static int[] levels(List<Block> blocks) {
        int[] counts = new int[242], result = new int[blocks.size()];
        int held = 0, first = 0;
        for (int i = 0; i < result.length; i++) {
            Block b = blocks.get(i);
            while (blocks.get(first).t <= b.t - DAY_BLOCKS * BLOCK) {
                Block old = blocks.get(first++);
                if (old.seconds >= PULSE_SECONDS && old.pulse >= 0) {
                    counts[Math.min(241, (old.pulse + 5) / 10)]--;
                    held--;
                }
            }
            result[i] = UNKNOWN;
            if (b.seconds < PULSE_SECONDS || b.pulse < 0) continue;
            counts[Math.min(241, (b.pulse + 5) / 10)]++;
            if (++held < MIN_REFERENCE) continue;
            int low = -1, high = 0, seen = 0;
            for (int bpm = 0; bpm < counts.length; bpm++) {
                seen += counts[bpm];
                if (low < 0 && seen > held / 10) low = bpm;
                if (seen > held * 6 / 10) {
                    high = bpm;
                    break;
                }
            }
            // Rounded down on both devices, also below the resting pulse.
            result[i] = Math.floorDiv(10 * (b.pulse - 10 * low), Math.max(8, high - low));
        }
        return result;
    }

    private static int score(int[] edges, int[] scores, int value) {
        int i = 0;
        while (i < edges.length && value >= edges[i]) i++;
        return scores[i];
    }

    private static int evidence(Block b, int level) {
        if (b.seconds < WORN_SECONDS) return 0;
        int result = 0;
        int[] pulse = PULSE_ALONE;
        if (b.moving >= 0) {
            result = score(MOTION_EDGES, MOTION_SCORE, b.moving);
            pulse = PULSE_WITH_MOTION;
        }
        if (level >= RACING) return result + RACING_SCORE;
        return level == UNKNOWN ? result : result + score(PULSE_EDGES, pulse, level);
    }

    private static int steps(Block a, Block b) {
        return (int)Math.min(DAY_BLOCKS, (b.t - a.t) / BLOCK);
    }

    // Best explanation of the whole recording with each block asleep, minus
    // the best with it awake. Missing blocks carry no evidence.
    private static int[] margins(List<Block> blocks, int[] levels) {
        int n = blocks.size();
        int[] result = new int[n];
        int asleep = 0;
        for (int i = 0; i < n; i++) {
            int awake = 0;
            for (int k = i == 0 ? 0 : steps(blocks.get(i - 1), blocks.get(i)); k > 0; k--) {
                int stays = Math.max(asleep + STAY_ASLEEP, awake + SLEEP);
                awake = Math.max(awake + STAY_AWAKE, asleep + WAKE);
                asleep = stays;
            }
            // Only the difference matters. Keep the numbers small.
            asleep += evidence(blocks.get(i), levels[i]) - awake;
            result[i] = asleep;
        }
        int after = 0;
        for (int i = n - 2; i >= 0; i--) {
            asleep = after + evidence(blocks.get(i + 1), levels[i + 1]);
            int awake = 0;
            for (int k = steps(blocks.get(i), blocks.get(i + 1)); k > 0; k--) {
                int stays = Math.max(asleep + STAY_ASLEEP, awake + WAKE);
                awake = Math.max(awake + STAY_AWAKE, asleep + SLEEP);
                asleep = stays;
            }
            after = asleep - awake;
            result[i] += after;
        }
        return result;
    }

    /** Every sleep in time order. Blocks are complete and in time order. The
     * last of the owner's marks wins. */
    static List<Sleep> sleeps(List<Block> blocks, long now, List<Mark> marks) {
        int[] levels = levels(blocks), margins = margins(blocks, levels);
        Map<Long, Row> rows = marks.isEmpty() ? new HashMap<>() : new TreeMap<>();
        List<Long> times = new ArrayList<>();
        for (int i = 0; i < levels.length; i++) {
            Block b = blocks.get(i);
            boolean calm = margins[i] > 0 && b.moving < RESTLESS;
            rows.put(b.t, new Row(b, levels[i], calm && b.seconds >= WORN_SECONDS, calm, false));
            times.add(b.t);
        }
        for (Mark m : marks) {
            for (long t = m.start - m.start % BLOCK; t < Math.min(m.end, now); t += BLOCK) {
                Row old = rows.get(t);
                rows.put(t, new Row(old == null ? new Block(t, 0, -1, -1) : old.block,
                        old == null ? UNKNOWN : old.level, m.asleep, m.asleep, true));
            }
        }
        if (!marks.isEmpty()) times = new ArrayList<>(rows.keySet());
        List<Sleep> result = new ArrayList<>();
        List<Long> group = new ArrayList<>();
        int awake = 0;
        for (long t : times) {
            Row row = rows.get(t);
            if (!row.asleep) {
                if (!row.calm) awake++;
                continue;
            }
            if (!group.isEmpty() && (awake > JOIN_AWAKE
                    || t - group.get(group.size() - 1) > (JOIN_SPAN + 1) * (long)BLOCK
                    || t + BLOCK - group.get(0) > LONGEST)) {
                result.add(new Sleep(group, rows, now));
                group = new ArrayList<>();
            }
            group.add(t);
            awake = 0;
        }
        if (!group.isEmpty()) result.add(new Sleep(group, rows, now));
        return result;
    }

    /** The sleeps that ended on one local date. */
    static final class Day {
        Sleep main;
        final List<Sleep> naps = new ArrayList<>(), unsure = new ArrayList<>();

        /** Night end is six in the morning. Three hours make a main sleep at
         * any time of day. A shorter one must touch the night. */
        Day(List<Sleep> found, long midnight, long tomorrow, long nightEnd) {
            for (Sleep s : found) {
                if (s.end < midnight || s.end >= tomorrow || s.seconds < SHORT_MAIN_SECONDS
                        || (s.seconds < MAIN_SECONDS && s.start >= nightEnd)) continue;
                // A long sleep always comes before one that only touches the night.
                if (main == null || s.seconds > main.seconds) main = s;
            }
            for (Sleep s : found) {
                if (s == main || !s.ended || s.end < midnight || s.end >= tomorrow) continue;
                int length = s.blocks.size() * BLOCK;
                boolean moved = 2 * s.measured >= length;
                if (s.marked || (length >= NAP_SECONDS && moved
                        && (s.level == null || s.level <= NAP_PULSE))) naps.add(s);
                else if (length >= ASK_SECONDS && moved) unsure.add(s);
            }
        }
    }
}
