"""The shared sleep model, with made-up nights only.

`python3 tests/test_sleepmodel.py write` renews tests/sleep_vectors.json,
which SleepModelTest.java must reproduce exactly.
"""
import json
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sleepmodel as model

VECTORS = Path(__file__).with_name('sleep_vectors.json')
NOON = 1_600_000_200 // 86400 * 86400 + 43200
MIN = 60


def awake(rng):
    return 300, rng.randint(740, 1050), rng.randint(250, 1000)


def asleep(rng, pulse=600):
    return 300, pulse + rng.randint(-25, 25), rng.choice((0, 0, 10, 30, 60, 90, 130))


def night(*parts, seed=1, start=NOON):
    """Parts are (minutes, kind). Kinds: awake, asleep, a callable, or None for no data."""
    rng, t, rows = random.Random(seed), start, []
    for minutes, kind in parts:
        for _ in range(minutes // 5):
            if kind is not None:
                rows.append(model.Block(t, *kind(rng)))
            t += 300
    return rows, t


def at(hours):
    return NOON + round(hours * 3600)


def day(rows, now, marks=(), offset=0):
    midnight = NOON + 43200 + offset * 86400
    return model.day(model.sleeps(rows, now, marks), midnight, midnight + 86400, midnight + 6 * 3600)


def spans(sleeps):
    return [((s.start - NOON) / 3600, (s.end - NOON) / 3600) for s in sleeps]


class Nights(unittest.TestCase):
    def near(self, sleep, start, end, slack=10):
        self.assertIsNotNone(sleep)
        self.assertAlmostEqual(sleep.start, at(start), delta=slack * MIN)
        self.assertAlmostEqual(sleep.end, at(end), delta=slack * MIN)

    def test_night_and_naps(self):
        rows, now = night((630, awake), (420, asleep), (90, awake), (115, asleep), (300, awake), (25, asleep), (60, awake))
        main, naps, unsure = day(rows, now)
        self.near(main, 10.5, 17.5)
        self.assertEqual(len(naps), 2)
        self.near(naps[0], 19, 20.9167)
        self.assertEqual(unsure, [])
        self.assertTrue(main.ended)

    def test_onset_with_a_high_pulse(self):
        # Pulse keeps falling for hours. The first hours still count.
        def early(rng):
            return asleep(rng, 760)
        rows, now = night((630, awake), (120, early), (300, asleep), (120, awake))
        self.near(day(rows, now)[0], 10.5, 17.5)

    def test_turns_do_not_split_a_nap(self):
        def turn(rng):
            return 300, 620, 280
        rows, now = night((630, awake), (420, asleep), (120, awake), (25, asleep), (5, turn), (30, asleep), (5, turn),
                          (25, asleep), (90, awake))
        self.assertEqual(len(day(rows, now)[1]), 1)

    def test_wake_up_inside_the_night(self):
        rows, now = night((600, awake), (200, asleep), (20, awake), (220, asleep), (120, awake))
        main, naps, _ = day(rows, now)
        self.near(main, 10, 17.333)
        self.assertEqual([(b - a) // MIN for a, b in main.wakes], [20])
        self.assertEqual(main.seconds, 420 * MIN)
        self.assertEqual(naps, [])

    def test_a_restless_block_is_not_counted(self):
        def thrash(rng):
            return 300, 640, 600
        rows, now = night((600, awake), (200, asleep), (5, thrash), (215, asleep), (120, awake))
        main = day(rows, now)[0]
        self.assertEqual(main.seconds, 415 * MIN)
        self.assertEqual(len(main.wakes), 1)

    def test_a_long_break_makes_two_sleeps(self):
        rows, now = night((600, awake), (240, asleep), (60, awake), (200, asleep), (120, awake))
        main, naps, _ = day(rows, now)
        self.near(main, 10, 14)
        self.assertEqual(len(naps), 1)

    def test_still_asleep(self):
        rows, now = night((630, awake), (300, asleep))
        self.assertFalse(day(rows, now)[0].ended)
        rows, now = night((630, awake), (300, asleep), (20, awake))
        self.assertFalse(day(rows, now)[0].ended)
        rows, now = night((630, awake), (300, asleep), (35, awake))
        self.assertTrue(day(rows, now)[0].ended)

    def test_a_nap_waits_for_waking(self):
        rows, now = night((630, awake), (420, asleep), (120, awake), (40, asleep), (10, awake))
        self.assertEqual(day(rows, now)[1:], ([], []))

    def test_lost_signal_is_not_waking(self):
        rows, _ = night((630, awake), (300, asleep))
        self.assertFalse(day(rows, at(20))[0].ended)

    def test_short_dropout_stays_inside(self):
        rows, now = night((630, awake), (200, asleep), (60, None), (200, asleep), (120, awake))
        main = day(rows, now)[0]
        self.near(main, 10.5, 18.1667)
        self.assertEqual(main.seconds, 400 * MIN)
        self.assertEqual(main.wakes, [])

    def test_strap_put_back_hours_later_does_not_confirm_the_end(self):
        rows, now = night((630, awake), (420, asleep), (180, None), (60, awake))
        self.assertFalse(day(rows, now)[0].ended)

    def test_strap_on_the_table(self):
        def table(rng):
            return 0, -1, 0
        rows, now = night((630, awake), (400, table), (120, awake))
        self.assertEqual(day(rows, now), (None, [], []))

    def test_pulse_without_movement(self):
        def quiet(rng):
            return 300, 590 + rng.randint(-20, 20), -1
        def busy(rng):
            return 300, rng.randint(760, 1000), -1
        rows, now = night((630, busy), (420, quiet), (180, busy))
        self.near(day(rows, now)[0], 10.5, 17.5, slack=30)

    def test_quiet_sitting_is_a_question(self):
        # Still for half an hour, but the pulse never drops.
        def sofa(rng):
            return 300, 820, rng.choice((10, 60, 110))
        rows, now = night((630, awake), (420, asleep), (300, awake), (30, sofa), (90, awake))
        main, naps, unsure = day(rows, now)
        self.assertEqual(naps, [])
        self.assertEqual(len(unsure), 1)

    def test_a_racing_pulse_is_awake(self):
        def still(rng):
            return 300, 1150, 0
        rows, now = night((630, awake), (420, asleep), (60, still), (60, awake))
        self.near(day(rows, now)[0], 10.5, 17.5)

    def test_a_quiet_evening_is_not_sleep(self):
        def sofa(rng):
            return 300, 880, 130
        rows, now = night((630, awake), (420, asleep), (840, awake), (180, sofa), (420, asleep), (60, awake),
                          start=NOON - 86400)
        self.near(day(rows, now)[0], 10.5, 17.5)

    def test_fifteen_minutes_is_a_question(self):
        rows, now = night((630, awake), (420, asleep), (300, awake), (15, asleep), (90, awake))
        _, naps, unsure = day(rows, now)
        self.assertEqual((len(naps), len(unsure)), (0, 1))

    def test_one_wake_date_each(self):
        rows, now = night((630, awake), (420, asleep), (960, awake), (420, asleep), (120, awake))
        self.near(day(rows, now)[0], 10.5, 17.5)
        self.near(day(rows, now, offset=1)[0], 33.5, 40.5)

    def test_nothing(self):
        self.assertEqual(model.sleeps([], NOON), [])


class Marks(unittest.TestCase):
    def setUp(self):
        self.rows, self.now = night((630, awake), (420, asleep), (300, awake), (15, asleep), (90, awake))

    def test_own_times_win(self):
        main, _, _ = day(self.rows, self.now, [(at(10), at(10.5), True), (at(17), at(17.5), False)])
        self.assertEqual(spans([main]), [(10, 17)])
        self.assertTrue(main.marked and main.ended)
        self.assertEqual(main.seconds, 420 * MIN)

    def test_nap_added_removed_and_confirmed(self):
        added = day(self.rows, self.now, [(at(19), at(20), True)])[1]
        self.assertEqual(spans(added), [(19, 20)])
        sure = day(self.rows, self.now, [(at(22.5), at(22.75), True)])
        self.assertEqual((spans(sure[1]), sure[2]), ([(22.5, 22.75)], []))
        none = day(self.rows, self.now, [(at(22), at(23.25), False)])
        self.assertEqual(none[1:], ([], []))

    def test_corrected_ends_land_exactly(self):
        # The spans the phone sends, on a night that starts and ends restlessly.
        def restless(rng):
            return 300, 640, 500
        rows, now = night((630, awake), (60, asleep), (15, restless), (300, asleep), (10, restless), (40, asleep), (90, awake))
        main = day(rows, now)[0]
        a, b = main.start, main.end
        for c in range(a - 3600, a + 6000, 300):
            for d in range(b - 3600, b + 3600, 900):
                marks = [m for m in ((a, c, False), (d, b, False)) if m[1] > m[0]]
                marks += [(c, max(a, c + 300), True)] * (c != a) + [(min(b, d - 300), d, True)] * (d != b)
                main, naps, _ = day(rows, now, marks)
                self.assertEqual((main.start, main.end, naps), (c, d, []))

    def test_last_mark_wins(self):
        naps = day(self.rows, self.now, [(at(19), at(20), True), (at(19), at(20), False)])[1]
        self.assertEqual(naps, [])

    def test_mark_without_readings(self):
        rows, _ = night((630, awake), (200, None), (60, awake))
        main = day(rows, at(16), [(at(10.5), at(13.8333), True)])[0]
        self.assertEqual(main.seconds, 200 * MIN)

    def test_never_past_now(self):
        found = model.sleeps(self.rows, self.now, [(self.now - 600, self.now + 86400, True)])
        self.assertLessEqual(found[-1].end, self.now)


def summary(rows, now, marks):
    def one(s):
        return [s.start, s.end, s.seconds, s.measured, s.level, int(s.ended), int(s.marked),
                [list(w) for w in s.wakes]]
    found = model.sleeps(rows, now, marks)
    days = []
    for offset in (-1, 0, 1):
        main, naps, unsure = day(rows, now, marks, offset)
        days.append([main and main.start, [s.start for s in naps], [s.start for s in unsure]])
    return [one(s) for s in found], days


def cases():
    """Random two-day recordings with every kind of gap and correction."""
    for seed in range(36):
        rng = random.Random(seed)
        parts = []
        for _ in range(rng.randint(5, 14)):
            level = rng.randint(520, 900)
            busy = rng.randint(0, 1000)
            kind = rng.choice((awake, asleep, None,
                               lambda r, p=level: asleep(r, p),
                               lambda r, p=level, m=busy: (r.randint(0, 300), p + r.randint(-60, 60), r.randint(0, m)),
                               lambda r, p=level: (r.choice((40, 200, 300)), p + r.randint(-40, 40), -1),
                               lambda r: (0, -1, 0)))
            parts.append((5 * rng.randint(1, 90), kind))
        rows, now = night(*parts, seed=seed)
        now -= 300 * rng.randint(0, 3) if rows else 0
        rows = [b for b in rows if b.t + 300 <= now]
        marks = []
        for _ in range(rng.choice((0, 0, 1, 2, 4))):
            a = NOON + 300 * rng.randint(0, max(1, (now - NOON) // 300))
            marks.append((a, a + 300 * rng.randint(1, 60), rng.random() < .6))
        yield rows, now, marks


def vectors():
    result = []
    for rows, now, marks in cases():
        found, days = summary(rows, now, marks)
        result.append(dict(blocks=[[(b.t - NOON) // 300, b.seconds, b.pulse, b.moving] for b in rows],
                           now=now, marks=[[a, b, int(c)] for a, b, c in marks], sleeps=found, days=days))
    return dict(noon=NOON, cases=result)


class Vectors(unittest.TestCase):
    def test_shared_with_the_phone(self):
        saved = json.loads(VECTORS.read_text())
        self.assertEqual(saved, json.loads(json.dumps(vectors())))
        self.assertGreater(sum(len(c['sleeps']) for c in saved['cases']), 60)
        self.assertTrue(any(c['marks'] for c in saved['cases']))


if __name__ == '__main__':
    if sys.argv[1:] == ['write']:
        VECTORS.write_text(json.dumps(vectors(), separators=(',', ':')) + '\n')
    else:
        unittest.main()
