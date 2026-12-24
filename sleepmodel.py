"""Sleep and wake from five-minute blocks of pulse and movement.

SleepModel.java holds the same rules. Whole numbers only, so that the phone
and the Mac cannot differ by rounding. tests/sleep_vectors.json keeps them
together. Quiet wakefulness can still resemble sleep.
"""
from bisect import bisect_right

BLOCK = 300
DAY_BLOCKS = 288
MIN_REFERENCE = 36           # three hours of pulse before it counts
PULSE_SECONDS = 150          # pulse seconds needed to compare a block
WORN_SECONDS = 60            # below this the strap may be off the wrist
FULL_SECONDS = 240           # enough pulse to count the whole block
MOTION_SECONDS = 60
JOIN_AWAKE = 8               # up to 40 min awake stays inside one sleep
JOIN_SPAN = 24               # including lost signal, up to two hours
MAIN_SECONDS = 180 * 60
SHORT_MAIN_SECONDS = 60 * 60
NAP_SECONDS = 20 * 60
ASK_SECONDS = 10 * 60
NAP_PULSE = 55               # percent of the way from resting to daytime pulse
SETTLED = 1800               # a sleep has ended after 30 min
WAKE_BLOCKS = 3
RESTLESS = 400               # per mille of a block spent moving is not sleep
LONGEST = 14 * 3600

# Evidence for sleep in thousandths of a natural logarithm. Movement decides.
# Pulse falls for hours after sleep begins and can be lower on a quiet morning
# than in bed, so it only tips the balance, or helps when movement is missing.
# An ordinary daytime pulse for hours is a quiet evening, not sleep.
MOTION_EDGES = (20, 50, 100, 150, 200, 300, 400, 550)          # moving, per mille
MOTION_SCORE = (3000, 3000, 2250, 850, -300, -1800, -2300, -2700, -3500)
PULSE_EDGES = (0, 20, 40, 60, 80, 100, 130)                    # percent of the range
PULSE_WITH_MOTION = (300, 285, 195, 75, -165, -195, -1285, -1905)
PULSE_ALONE = (1000, 950, 650, 250, -550, -650, -950, -1350)
RACING, RACING_SCORE = 150, -4000      # a pulse this high is awake, however still
STAY_ASLEEP, WAKE, STAY_AWAKE, SLEEP = -57, -2890, -17, -4094


class Block:
    __slots__ = ('t', 'seconds', 'pulse', 'moving')

    def __init__(self, t, seconds, pulse, moving):
        """Pulse in tenths of a beat or -1. Moving per mille or -1."""
        self.t, self.seconds, self.pulse, self.moving = t, seconds, pulse, moving


class Sleep:
    """One sleep with the wake-ups inside it. Seconds are recorded sleep."""
    __slots__ = ('start', 'end', 'seconds', 'measured', 'level', 'wakes', 'ended', 'marked', 'blocks')


def pulse_levels(blocks):
    """Each block's pulse between the 10th and 60th percentile of the 24 hours
    before it, in percent, or None. Resting is 0, ordinary daytime 100."""
    counts, held, first, result = [0] * 242, 0, 0, []
    for b in blocks:
        while blocks[first].t <= b.t - DAY_BLOCKS * BLOCK:
            old = blocks[first]
            first += 1
            if old.seconds >= PULSE_SECONDS and old.pulse >= 0:
                counts[min(241, (old.pulse + 5) // 10)] -= 1
                held -= 1
        if b.seconds < PULSE_SECONDS or b.pulse < 0:
            result.append(None)
            continue
        counts[min(241, (b.pulse + 5) // 10)] += 1
        held += 1
        if held < MIN_REFERENCE:
            result.append(None)
            continue
        low = high = None
        seen = 0
        for bpm, n in enumerate(counts):
            seen += n
            if low is None and seen > held // 10:
                low = bpm
            if seen > held * 6 // 10:
                high = bpm
                break
        # Rounded down on both devices, also below the resting pulse.
        result.append((10 * (b.pulse - 10 * low)) // max(8, high - low))
    return result


def evidence(b, level):
    if b.seconds < WORN_SECONDS:
        return 0
    score, pulse = 0, PULSE_ALONE
    if b.moving >= 0:
        score, pulse = MOTION_SCORE[bisect_right(MOTION_EDGES, b.moving)], PULSE_WITH_MOTION
    if level is not None and level >= RACING:
        score += RACING_SCORE
    elif level is not None:
        score += pulse[bisect_right(PULSE_EDGES, level)]
    return score


def margins(blocks, levels):
    """Best explanation of the whole recording with each block asleep, minus
    the best with it awake. Blocks missing from the list carry no evidence."""
    n = len(blocks)
    before, asleep, awake = [], 0, 0
    for i, b in enumerate(blocks):
        if i:
            for _ in range(min(DAY_BLOCKS, (b.t - blocks[i - 1].t) // BLOCK)):
                asleep, awake = max(asleep + STAY_ASLEEP, awake + SLEEP), max(awake + STAY_AWAKE, asleep + WAKE)
        asleep += evidence(b, levels[i])
        # Only the difference matters. Keep the numbers small.
        asleep, awake = asleep - awake, 0
        before.append(asleep)
    result, after = [0] * n, 0
    for i in range(n - 1, -1, -1):
        if i < n - 1:
            asleep, awake = after + evidence(blocks[i + 1], levels[i + 1]), 0
            for _ in range(min(DAY_BLOCKS, (blocks[i + 1].t - blocks[i].t) // BLOCK)):
                asleep, awake = max(asleep + STAY_ASLEEP, awake + WAKE), max(awake + STAY_AWAKE, asleep + SLEEP)
            after = asleep - awake
        result[i] = before[i] + after
    return result


def sleeps(blocks, now, marks=()):
    """Every sleep in time order. Blocks are complete and in time order.
    Marks are the owner's (start, end, asleep) spans. The last one wins."""
    levels = pulse_levels(blocks)
    rows = {}
    for b, level, margin in zip(blocks, levels, margins(blocks, levels)):
        calm = margin > 0 and b.moving < RESTLESS
        rows[b.t] = (b, level, calm and b.seconds >= WORN_SECONDS, calm, False)
    for start, end, asleep in marks:
        for t in range(start - start % BLOCK, min(end, now), BLOCK):
            b, level = rows[t][:2] if t in rows else (Block(t, 0, -1, -1), None)
            rows[t] = (b, level, asleep, asleep, True)
    times = sorted(rows)
    result, group, awake = [], [], 0
    for t in times:
        if not rows[t][2]:
            awake += not rows[t][3]
            continue
        if group and (awake > JOIN_AWAKE or t - group[-1] > (JOIN_SPAN + 1) * BLOCK
                      or t + BLOCK - group[0] > LONGEST):
            result.append(group)
            group = []
        group.append(t)
        awake = 0
    if group:
        result.append(group)
    return [_sleep(g, rows, now) for g in result]


def _sleep(times, rows, now):
    s = Sleep()
    s.start, s.end = times[0], times[-1] + BLOCK
    s.blocks = times
    s.marked = any(rows[t][4] for t in times)
    s.seconds = sum(BLOCK if rows[t][4] or rows[t][0].seconds >= FULL_SECONDS else rows[t][0].seconds
                    for t in times)
    s.measured = sum(BLOCK for t in times if rows[t][0].moving >= 0)
    known = sorted(rows[t][1] for t in times if rows[t][1] is not None)
    s.level = known[(len(known) - 1) // 2] if known else None
    # Lost signal is not waking up, inside a sleep or at its end. Look for a
    # worn strap soon after, or the owner's word. One put back hours later
    # may follow a night that was cut off.
    s.wakes = []
    for t in range(s.start, s.end, BLOCK):
        if t in rows and not rows[t][3] and (rows[t][4] or rows[t][0].seconds >= WORN_SECONDS):
            if s.wakes and s.wakes[-1][1] == t:
                s.wakes[-1] = (s.wakes[-1][0], t + BLOCK)
            else:
                s.wakes.append((t, t + BLOCK))
    after = [rows.get(s.end + i * BLOCK) for i in range(SETTLED // BLOCK * 3)]
    s.ended = (rows[times[-1]][4] or bool(after[0] and after[0][4]) or now >= s.end + SETTLED and sum(
        bool(r and r[0].seconds >= PULSE_SECONDS) for r in after) >= WAKE_BLOCKS)
    return s


def day(found, midnight, tomorrow, night_end):
    """The sleeps that ended on one local date as (main, naps, unsure).

    Night_end is six in the morning. Three hours make a main sleep at any
    time of day. A shorter one must touch the night."""
    mine = [s for s in found if midnight <= s.end < tomorrow]
    long = [s for s in mine if s.seconds >= MAIN_SECONDS]
    if not long:
        long = [s for s in mine if s.seconds >= SHORT_MAIN_SECONDS and s.start < night_end]
    main = max(long, key=lambda s: (s.seconds, -s.start)) if long else None
    naps, unsure = [], []
    for s in mine:
        if s is main or not s.ended:
            continue
        length = len(s.blocks) * BLOCK
        if s.marked or (length >= NAP_SECONDS and (s.level is None or s.level <= NAP_PULSE)
                        and 2 * s.measured >= length):
            naps.append(s)
        elif length >= ASK_SECONDS and 2 * s.measured >= length:
            unsure.append(s)
    return main, naps, unsure
