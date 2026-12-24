package local.straplab.phone;

import java.util.Arrays;

/** Kind of movement from the strap's 104 Hz wrist acceleration. Five frames
 * make one window. A small fixed model, trained on public labelled wrist
 * recordings and on none of the owner's, scores each window. A minute takes
 * the best mean score. tests/exercise_reference.py computes the same. */
final class ExerciseModel {
    static final int STILL = 0, WALK = 1, RUN = 2, RIDE = 3, GYM = 4, MACHINE = 5, OTHER = 6, KINDS = 7;
    static final String LETTERS = "swrdgmo";
    static final int FRAMES = 5, BLOCKS = 25 * FRAMES, MIN_WINDOWS = 6;
    private static final int FIRST_LAG = 7, LAST_LAG = 39;
    private static final double RATE = 26; // block means per second

    // One row for the constant, eight for the features and eight for their
    // squares. One column for each kind.
    private static final double[][] WEIGHTS = {
            {-0.65533, -0.17341, -7.8688, 1.1007, 2.7929, 0.089237, 4.7147},
            {-0.36248, -0.238, 0.25659, -0.44153, 0.48293, 0.31164, -0.0091483},
            {-2.784, 4.5209, 3.4102, -1.1994, -4.2879, 0.4153, -0.075038},
            {-0.10086, -0.64521, 0.77944, 0.0162, -0.70206, 0.73279, -0.080306},
            {0.26423, 0.82947, 2.2843, -0.75755, -2.5177, 0.53042, -0.63322},
            {-0.38905, -0.16027, -0.12972, 0.21118, 0.54545, -0.11784, 0.040251},
            {-0.32611, -0.79758, 0.36575, -0.62211, 0.45305, 0.51247, 0.41454},
            {0.34044, 0.54805, -1.6223, 2.7506, -0.36108, -1.835, 0.17932},
            {0.065215, -1.9329, 0.41066, -0.68205, -0.023992, 0.72983, 1.4332},
            {0.058719, -0.23537, -2.6324e-05, -0.0070988, 0.14001, -0.028176, 0.071943},
            {-2.1443, -1.4887, 3.9121, -2.042, 1.7305, 3.213, -3.1806},
            {-0.067447, -0.080315, 0.19683, 0.0041348, 0.17149, -0.18852, -0.036179},
            {-0.26613, -0.64327, 0.1405, 2.1933, 1.3399, -2.3843, -0.37995},
            {-0.017237, 0.1642, -0.049386, -0.12399, 0.12495, 0.0020293, -0.10056},
            {0.1689, -0.15061, 0.1667, 0.046275, 0.22626, -0.37003, -0.087497},
            {-0.13571, 0.43088, -0.15738, -0.11524, 1.0272, -0.50605, -0.54369},
            {0.45752, -0.019601, -0.72989, 0.3991, 0.57625, -0.16518, -0.5182}
    };

    /** One minute. steps is per minute, or 0. gym counts strength-like windows. */
    static final class Minute {
        final long t;
        final int windows, kind, steps, gym;

        Minute(long t, int windows, int kind, int steps, int gym) {
            this.t = t;
            this.windows = windows;
            this.kind = kind;
            this.steps = steps;
            this.gym = gym;
        }

        boolean known() { return windows >= MIN_WINDOWS; }
        boolean is(int kind) { return known() && this.kind == kind; }
    }

    /** Frames in, minutes out. Holds a few kilobytes and allocates per window. */
    static final class Stream {
        private final double[] blocks = new double[BLOCKS];
        private final double[] swing = new double[3 * 4 * FRAMES];
        private final double[] total = new double[KINDS], pace = new double[64];
        private double fine;
        private long lastClock, began, minute = -1;
        private int frames, windows, gym;
        double[] latest; // the last window's features, for the tests

        /** clock is in 1/32768 s. Returns the minute that just ended, or null. */
        Minute accept(long received, long clock, byte[] raw) {
            long gap = clock - lastClock;
            if (gap == 0) return null;
            lastClock = clock;
            if (gap < 0 || gap > 49152) frames = 0;
            if (frames == 0) {
                began = received;
                fine = 0;
            }
            read(raw);
            if (++frames < FRAMES) return null;
            frames = 0;
            Minute ended = null;
            long now = Math.floorDiv(began, 60) * 60;
            if (now != minute) {
                ended = end();
                minute = now;
            }
            double[] z = latest = features(blocks, swing, fine / BLOCKS);
            double[] p = score(z);
            int best = 0;
            for (int k = 0; k < KINDS; k++) {
                total[k] += Math.log(p[k] + .001);
                if (p[k] > p[best]) best = k;
            }
            if (best == GYM) gym++;
            if (windows < pace.length) pace[windows] = z[8];
            windows++;
            return ended;
        }

        private Minute end() {
            if (windows == 0) return null;
            int best = 0;
            for (int k = 1; k < KINDS; k++) if (total[k] > total[best]) best = k;
            Minute result = new Minute(minute, windows, best,
                    steps(best, pace, Math.min(windows, pace.length)), gym);
            Arrays.fill(total, 0);
            windows = gym = 0;
            return result;
        }

        // Four samples to a block, 25 samples to a quarter-frame axis mean.
        private void read(byte[] raw) {
            for (int block = 0; block < 25; block++) {
                double sum = 0, square = 0;
                for (int i = block * 4; i < block * 4 + 4; i++) {
                    double x = g(raw, 89, i), y = g(raw, 289, i), z = g(raw, 489, i), m2 = x*x + y*y + z*z;
                    sum += Math.sqrt(m2);
                    square += m2;
                }
                double mean = sum / 4;
                blocks[frames * 25 + block] = mean;
                fine += Math.max(0, square / 4 - mean * mean);
            }
            for (int axis = 0; axis < 3; axis++) {
                for (int part = 0; part < 4; part++) {
                    double sum = 0;
                    for (int i = part * 25; i < part * 25 + 25; i++) sum += g(raw, 89 + 200 * axis, i);
                    swing[axis * 4 * FRAMES + frames * 4 + part] = sum / 25;
                }
            }
        }

        private static double g(byte[] b, int offset, int i) {
            int at = offset + 2 * i;
            return (short)((b[at] & 255) | (b[at + 1] << 8)) / 4096.0;
        }
    }

    /** Eight model features, then the raw rhythm in steps or strides a second. */
    static double[] features(double[] blocks, double[] swing, double fineSquare) {
        int n = blocks.length;
        double mean = 0, square = 0, jump = 0, jumps = 0;
        for (double b : blocks) mean += b / n;
        double[] s = new double[n];
        for (int i = 0; i < n; i++) {
            s[i] = blocks[i] - mean;
            square += s[i] * s[i] / n;
            if (i == 0) continue;
            double d = s[i] - s[i - 1];
            jump += d / (n - 1);
            jumps += d * d / (n - 1);
        }
        double rms = Math.sqrt(square), jerk = Math.sqrt(Math.max(0, jumps - jump * jump)) / (rms + .01);
        double[] like = new double[LAST_LAG - FIRST_LAG + 1];
        for (int k = 0; k < like.length; k++) {
            int lag = FIRST_LAG + k;
            double sum = 0;
            for (int i = lag; i < n; i++) sum += s[i] * s[i - lag];
            like[k] = sum / (n - lag) / (square + 1e-9);
        }
        // The strongest repeat, then the earliest one nearly as strong.
        int peak = -1;
        for (int k = 1; k < like.length - 1; k++) if (top(like, k) && (peak < 0 || like[k] > like[peak])) peak = k;
        if (peak >= 0 && like[peak] > 0) {
            for (int k = 1; k < peak; k++) {
                if (top(like, k) && like[k] >= .8 * like[peak]) { peak = k; break; }
            }
        }
        double rhythm = 0, rate = RATE / FIRST_LAG, exact = 0;
        if (peak >= 0) {
            rhythm = Math.max(0, like[peak]);
            rate = RATE / (FIRST_LAG + peak);
            double bend = like[peak - 1] - 2 * like[peak] + like[peak + 1];
            double shift = bend < 0 ? .5 * (like[peak - 1] - like[peak + 1]) / bend : 0;
            if (rhythm >= .4) exact = RATE / (FIRST_LAG + peak + shift);
        }
        double step = rate < 1.4 ? 2 * rate : rate, sway = 0;
        int m = swing.length / 3;
        for (int axis = 0; axis < 3; axis++) {
            double centre = 0;
            for (int i = 0; i < m; i++) centre += swing[axis * m + i] / m;
            for (int i = 0; i < m; i++) {
                double d = swing[axis * m + i] - centre;
                sway += d * d / m;
            }
        }
        double a = Math.log(rms + .01), b = Math.log(Math.sqrt(fineSquare) + .005), c = Math.log(Math.sqrt(sway) + .01);
        return new double[]{a, rhythm, step, jerk * Math.min(1, rms / .05), b, c, b - a, c - a, exact};
    }

    private static boolean top(double[] v, int k) { return v[k] >= v[k - 1] && v[k] > v[k + 1]; }

    /** The probability of each kind. */
    static double[] score(double[] z) {
        double[] p = new double[KINDS];
        double most = Double.NEGATIVE_INFINITY, sum = 0;
        for (int k = 0; k < KINDS; k++) {
            p[k] = WEIGHTS[0][k];
            for (int i = 0; i < 8; i++) p[k] += z[i] * (WEIGHTS[1 + i][k] + z[i] * WEIGHTS[9 + i][k]);
            most = Math.max(most, p[k]);
        }
        for (int k = 0; k < KINDS; k++) sum += p[k] = Math.exp(p[k] - most);
        for (int k = 0; k < KINDS; k++) p[k] /= sum;
        return p;
    }

    // The arm swings once for two steps, so the rhythm is steps or half of it.
    private static int steps(int kind, double[] pace, int n) {
        if (kind != WALK && kind != RUN) return 0;
        double[] seen = new double[n];
        int count = 0;
        for (int i = 0; i < n; i++) {
            if (pace[i] > 0) seen[count++] = pace[i] < (kind == RUN ? 1.9 : 1.2) ? 2 * pace[i] : pace[i];
        }
        if (count == 0) return 0;
        Arrays.sort(seen, 0, count);
        return (int)Math.round(30 * (seen[(count - 1) / 2] + seen[count / 2]));
    }
}
