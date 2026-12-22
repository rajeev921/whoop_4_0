"""Schedule-independent rest detection on five-minute sensor windows."""
from datetime import date, timedelta
import struct
import unittest
from unittest.mock import patch

import coach
import protocol
import staging


DAY = date(2026, 12, 10)
MID = int(coach.stamp(DAY, '00:00'))


def at(hour):
    return MID + round(hour * 3600)


def recording(*intervals):
    rows = []
    for t in range(at(-8), at(25), 300):
        resting = any(at(a) <= t < at(b) for a, b in intervals)
        pulse, movement = (60, 3) if resting else (86, 45)
        rows.append(dict(t=t, hr=pulse, seconds=300, movement=movement,
                         movementSeconds=299, hrv=45, resp=15,
                         samples=[(t+i, pulse) for i in range(0, 300, 5)]))
    return rows


def detect(rows, entry=None, prefs=None):
    return coach.sleep_summary(DAY, rows, entry or {}, prefs or {}, at(25))


class RestEpisodes(unittest.TestCase):
    def test_partial_pulse_bridge_needs_quiet_measured_flanks_and_wake(self):
        def replay(mode):
            rows = []
            for r in recording((-2, 8)):
                t = r['t']
                if mode == 'truncated' and t >= at(8):
                    break
                if t >= at(6):
                    r.update(movement=None, movementSeconds=0)
                if at(7) <= t < at(7)+600:
                    continue
                if t in (at(7)-300, at(7)+600):
                    n = 175 if t < at(7) else 100
                    if mode == 'silent':
                        continue
                    if mode == 'thin':
                        n = 90
                    if mode == 'active':
                        r.update(movement=80, movementSeconds=100, movingFraction=.8)
                    if mode == 'gyro':
                        r.update(gyroActiveFraction=.65)
                    if mode == 'elevated':
                        r.update(hr=82)
                    r.update(seconds=n, samples=r['samples'][:n//5])
                rows.append(r)
            return detect(rows)

        observed = replay('quiet')
        self.assertEqual((observed['start'], observed['end']), (at(-2), at(8)))
        self.assertLessEqual(observed['covered'], 590)
        self.assertEqual(observed['confidence'], 'limited')
        for mode in ('truncated', 'silent', 'thin', 'active', 'gyro', 'elevated'):
            with self.subTest(mode=mode):
                self.assertTrue(replay(mode)['planned'])

    def test_wake_bump_dip_and_pulse_handoff(self):
        for values, expected, motion in [
                ([66, 64, 65, 64, 65, 64], 6, False),
                ([72, 65, 75, 78], 5.5, False),
                ([72, 65, 65], 5.75, False),
                ([66], 5.5+1/12, True)]:
            rows = recording((-2, 5.5))
            for r in rows:
                i = (r['t'] - at(5.5)) // 300
                if i < 0:
                    continue
                if not motion or i < len(values):
                    r.update(movement=None, movementSeconds=0)
                if i < len(values):
                    r.update(hr=values[i], samples=[(s, values[i]) for s, _ in r['samples']])
            with self.subTest(values=values):
                self.assertEqual(detect(rows)['end'], at(expected))

    def test_settling_drop_needs_joint_onset_and_low_initial_pulse(self):
        for joint, drop in [(True, True), (False, True), (True, False)]:
            rows = recording((-2, 6))
            for r in rows:
                if r['t'] < at(-2) and not joint:
                    r.update(movement=None, movementSeconds=0)
                if at(-2) <= r['t'] < at(-1):
                    pulse = 65 if drop and r['t'] < at(-2)+600 else 71
                    r.update(hr=pulse, movingFraction=.01,
                             samples=[(s, pulse) for s, _ in r['samples']])
            with self.subTest(joint=joint, drop=drop):
                self.assertEqual(detect(rows)['start'], at(-2 if joint and drop else -1))

    def test_turn_after_break_does_not_split_long_rest_or_chain_decoy(self):
        rows = recording((-2, 0), (.25, .75), (5/6, 2+5/6))
        night = detect(rows)
        self.assertEqual((night['start'], night['end']), (at(-2), at(2+5/6)))
        by = {r['t']: r for r in rows}
        by[at(-2)+300] = dict(by[at(-2)], hr=63, movement=None)
        self.assertFalse(coach._can_merge([by[at(-2)]],
                         [by[at(-2)+i*300] for i in range(2, 7)], by, 15))

    def test_motion_conflicts_stay_local_and_do_not_create_wake_flicker(self):
        samples = [(t, 62) for t in range(0, 3600, 5)]
        movement = [(t, 50., .65, 25, 16., .4) for t in (600, 900, 930)]
        def labels(motion):
            with patch.object(staging, 'predict_proba', return_value=[.001, .009, .01, .98]):
                return {t: k for a, b, k in staging.classify(0, 3600, samples, motion)
                        for t in range(a, b, 30)}
        still, active = labels([]), labels(movement)
        self.assertEqual(still[600], 'REM')
        self.assertNotIn(600, active)
        self.assertEqual([active[t] for t in (900, 930)], ['Awake', 'Awake'])
        self.assertTrue(all(active.get(t) == v for t, v in still.items() if t not in (600, 900, 930)))
        self.assertFalse(staging.has_heavy_motion([(0, 80., .7, 4)]))
        self.assertTrue(staging.has_heavy_motion([(0, None, None, 0, 20., .6)]))

    def test_motion_loss_with_an_isolated_pulse_spike_and_four_hour_limit(self):
        for lost in (2, 5.5):
            rows = recording((-2, 6))
            for r in rows:
                if r['t'] >= at(lost):
                    r.update(movement=None, movementSeconds=0)
                if r['t'] == at(lost):
                    r.update(hr=66, samples=[(t, 66) for t, _ in r['samples']])
            night = detect(rows)
            self.assertEqual((night['start'], night['end']), (at(-2), at(6)))
            self.assertEqual(night['confidence'], 'limited')

    def test_short_off_grid_interruptions_keep_both_sleep_anchors(self):
        def block(t, lo, hi):
            def packets():
                for ts in range(t, t + 300):
                    active = ts < at(-2) or ts >= at(6) or lo <= ts < hi
                    yield ts, 'motion', dict(hr=86 if active else 60, ay=0, az=1,
                                             ax=(ts % 2) * (.05 if active else .002),
                                             w_rms=40 if active else 1)
            return coach.block(t, packets())
        data = {t: block(t, 0, 0) for t in range(at(-3), at(7), 300)}
        for offset in range(5):
            for minutes in (10, 12, 15):
                with self.subTest(offset=offset, minutes=minutes):
                    lo = at(2) + offset * 60
                    hi = lo + minutes * 60
                    rows = [block(t, lo, hi) if t < hi and lo < t + 300 else row
                            for t, row in data.items()]
                    night = detect(rows)
                    self.assertEqual((night['start'], night['end']), (at(-2), at(6)))
                    self.assertTrue(night['complete'])

    def test_rollovers_keep_a_night_but_are_excluded_from_vitals(self):
        rows = recording((-2, 6))
        for r in rows:
            middle = at(2) <= r['t'] < at(2.5)
            r.update(hrv=42 if middle else None, resp=13 if middle else None)
            if middle:
                r.update(gyroActiveFraction=.2, gyroP90=15, movingFraction=.2)
        night = detect(rows)
        self.assertEqual((night['start'], night['end']), (at(-2), at(6)))
        daily = dict(sleep=night)
        coach._night_signals(daily, rows, rows, 15)
        self.assertIsNone(daily['hrv'])
        self.assertIsNone(daily['resp'])
        for r in rows:
            if at(2) <= r['t'] < at(2.5):
                r.update(gyroActiveFraction=.85)
        self.assertFalse(detect(rows)['complete'])

    def test_awake_overlap_excludes_only_touched_vital_bins(self):
        rows = recording((-2, 6))
        for r in rows:
            r['hrv'] = 40 if at(2) <= r['t'] < at(2.25) else None
        daily = dict(sleep=dict(source='detected', start=at(-2), end=at(6),
                                stages=[(at(-2), at(2), 'Light'), (at(2.25), at(6), 'Deep')]))
        # The only HRV windows occupy an unclassified gap.
        coach._night_signals(daily, rows, rows, 15)
        self.assertIsNone(daily['hrv'])
        daily['sleep']['stages'] = [(at(-2), at(2.25) - 30, 'Light'),
                                    (at(2.25) - 30, at(2.25), 'Awake')]
        coach._night_signals(daily, rows, rows, 15)
        self.assertIsNone(daily['hrv'])
        daily['sleep']['stages'] = [(at(-2), at(2.25), 'Light'),
                                    (at(2.25), at(2.25) + 30, 'Awake')]
        coach._night_signals(daily, rows, rows, 15)
        self.assertEqual(daily['hrv'], 40)

    def test_early_wake_and_separate_morning_and_afternoon_naps(self):
        rows = recording((-3, 5), (7, 8.5), (14, 16))
        night = detect(rows, prefs={'alarm': '18:30', 'restGoal': 360})
        self.assertEqual((night['start'], night['end']), (at(-3), at(5)))
        self.assertTrue(night['complete'])
        self.assertEqual([(e['kind'], e['start'], e['end']) for e in night['episodes']],
                         [('nap', at(7), at(8.5)), ('nap', at(14), at(16))])
        self.assertTrue(all(at(-3) <= a < b <= at(5) for a, b, _ in night['stages']))
        self.assertEqual(night['stages'], detect(rows)['stages'])
        self.assertEqual(night['totalAsleep'], night['asleep'] +
                         sum(e['asleep'] for e in night['episodes']))
        for e in night['episodes']:
            self.assertTrue(e['complete'])
            self.assertTrue(all(e['start'] <= a < b <= e['end'] for a, b, _ in e['stages']))
        manual = detect(rows, entry={'bed': '21:15', 'wake': '05:05'})
        self.assertEqual(manual['source'], 'logged')
        self.assertEqual(manual['episodes'], night['episodes'])

    def test_dominant_night_survives_additional_long_rest(self):
        night = detect(recording((-3, 5), (13, 16)))
        self.assertEqual((night['start'], night['end']), (at(-3), at(5)))
        self.assertEqual(night['episodes'][0]['kind'], 'rest')
        split = detect(recording((-3, 1), (2, 6)))
        self.assertFalse(split['complete'])
        self.assertEqual(len(split['episodes']), 2)
        self.assertEqual(split['totalAsleep'], sum(e['asleep'] for e in split['episodes']))
        self.assertIsNone(split['totalPerformance'])

    def test_return_to_sleep_counts_only_scored_epochs_and_recomputes(self):
        rows = recording((-1, 4), (10, 11))
        main = detect(recording((-1, 4)))
        for row in rows:
            if at(10) <= row['t'] < at(11):
                row['samples'] = []
        sparse = detect(rows)
        self.assertEqual(sparse['totalAsleep'], main['asleep'])
        self.assertIsNone(sparse['episodes'][0]['asleep'])
        for row in rows:
            if at(10) <= row['t'] < at(11):
                row['samples'] = [(row['t'] + i, 60) for i in range(0, 300, 5)]
        updated = detect(rows)
        for k in ('stages', 'performance', 'asleep', 'start', 'end'):
            self.assertEqual(updated[k], main[k])
        extra = updated['episodes'][0]
        self.assertGreater(extra['covered'], 48)
        credited = sum((b - a) / 60 for a, b, label in extra['stages'] if label != 'Awake')
        self.assertEqual(updated['totalAsleep'], main['asleep'] + credited)
        self.assertEqual(updated['totalPerformance'], round(100 * updated['totalAsleep'] / 480))
        logged = detect(rows, entry={'bed': '09:30', 'wake': '11:30'})
        self.assertFalse(any(x['start'] < logged['end'] and x['end'] > logged['start']
                             for x in logged['episodes']))

    def test_no_plan_scoring_even_with_full_pulse_and_no_night(self):
        for rows in (recording(), recording((8, 9.5)), recording((-8, 25))):
            with patch.object(coach, '_stages', wraps=coach._stages) as classify:
                night = detect(rows)
            # Only the independently observed nap may be classified. Never
            # classify the alarm plan, even when it has full signal coverage.
            self.assertEqual([call.args[:2] for call in classify.call_args_list],
                             [(at(8), at(9.5))] if night['episodes'] else [])
            self.assertFalse(night['complete'])
            self.assertIsNone(night['performance'])
            self.assertEqual(night['stages'], [])
            daily = dict(sleep=night)
            coach._night_signals(daily, rows, rows, 15)
            self.assertIsNone(daily['rhr'])
            self.assertIsNone(daily['hrv'])
            self.assertIsNone(daily['resp'])
        self.assertEqual(detect(recording((8, 9.5)))['episodes'][0]['kind'], 'nap')

    def test_day_sleep_and_midnight_attribution(self):
        for a, b in [(8, 15), (18, 23.75), (-4, 0)]:
            rows = recording((a, b))
            night = detect(rows)
            self.assertEqual((night['start'], night['end']), (at(a), at(b)))
            tomorrow = coach.sleep_summary(DAY+timedelta(days=1), rows, {}, {}, at(25))
            self.assertFalse(tomorrow['complete'])

    def test_quiet_high_pulse_before_bed_is_trimmed(self):
        rows = recording((-3, 5))
        for r in rows:
            if at(-6) <= r['t'] < at(-3):
                r['movement'] = 3
        self.assertEqual(detect(rows)['start'], at(-3))

    def test_motion_ending_cannot_be_a_wake_up(self):
        rows = recording((-3, 5.5))
        for r in rows:
            if r['t'] >= at(5):
                r.update(movement=None, movementSeconds=0)
        self.assertFalse(detect([r for r in rows if r['t'] < at(5.5)])['complete'])
        night = detect(rows)
        self.assertEqual(night['confidence'], 'limited')
        self.assertEqual(night['end'], at(5.5))
        self.assertFalse(detect([r for r in rows if not at(5) <= r['t'] < at(5.5)])['complete'])

    def test_repeated_motion_bursts_and_complementary_history(self):
        for pulse_first in (True, False):
            frames = []
            for t in range(300):
                data = [dict(hr=68), dict(gx=.2 if t % 5 == 0 else 0, gy=0, gz=1)]
                frames.extend((t, 'history', v) for v in (data if pulse_first else data[::-1]))
            row = coach.block(0, frames)
            self.assertEqual((row['seconds'], row['movementSeconds']), (300, 299))
            self.assertEqual(row['movement'], 0)
            self.assertFalse(coach._still(row, 15))

    def test_weekly_spread_around_noon_and_midnight(self):
        for center in (0, 12):
            days = []
            for sign in (-1, 1, -1, 1):
                t = at(center) + sign*300
                days.append(dict(training=dict(observed=0, minutes=0), rhr=None, steps=None,
                                 lean=None, vo2=None, sleep=dict(complete=True, asleep=400,
                                 stages=[[t, t+60, 'Light']])))
            self.assertEqual(coach.weekly(days)[0]['current'], 5.0)

    def test_gyro_and_subminute_motion30_extraction(self):
        # Static gravity with active horizontal wrist rotation (e.g. phone/mouse use)
        # must populate gyroP90/motion30 and fail _still().
        twist_frames = [
            (t, 'motion', dict(hr=66, ax=0.0, ay=0.0, az=1.0,
                               wx=18.0 if t % 3 == 0 else 1.0, wy=0.0, wz=0.0))
            for t in range(300)
        ]
        twist = coach.block(0, twist_frames)
        self.assertGreater(twist['gyroP90'], 6.0)
        self.assertGreater(twist['gyroActiveFraction'], 0.12)
        self.assertEqual(len(twist['motion30']), 10)
        self.assertFalse(coach._still(twist, 15))
        calm_frames = [
            (t, 'motion', dict(hr=58, ax=0.0, ay=0.0, az=1.0, wx=0.8, wy=0.4, wz=0.3))
            for t in range(300)
        ]
        calm = coach.block(0, calm_frames)
        self.assertLess(calm['gyroP90'], 2.0)
        self.assertTrue(coach._still(calm, 15))
        hist_frames = [(t, 'history', dict(hr=58, gx=0.0, gy=0.0, gz=1.0)) for t in range(300)]
        hist = coach.block(0, hist_frames)
        self.assertIsNone(hist['gyroP90'])
        self.assertEqual(len(hist['motion30']), 10)

    def test_evening_decoy_activity_not_chained_onto_sleep(self):
        # Reproduce Dec 14-15: isolated 5m still bin + active walking spikes +
        # elevated pre-sleep sitting must not chain onto 23:20-05:00 sleep.
        rows = recording((-2 / 3, 5))  # 23:20 -> 05:00
        by_t = {r['t']: r for r in rows}
        # Set 21:25 (1 bin) and 21:45 (1 bin) still with elevated HR, and 22:20..22:45 quiet sitting.
        by_t[at(-2.5) - 300].update(hr=72, movement=4, movingFraction=0.05)  # 21:25
        by_t[at(-2.25)].update(hr=76, movement=4, movingFraction=0.07)       # 21:45
        for h in (-1.6667, -1.5833, -1.5, -1.4167, -1.3333):                 # 22:20..22:40
            t = int(round(at(h) / 300) * 300)
            by_t[t].update(hr=70, movement=3, movingFraction=0.06)
        night = detect(rows)
        self.assertEqual(night['source'], 'detected')
        self.assertEqual(night['start'], int(round(at(-2 / 3) / 300) * 300))
        self.assertEqual(night['end'], at(5))

    def test_quiet_sitting_rejected_and_deep_still_nap_with_calm_edge_accepted(self):
        # Main night 00:00-06:00 (hr=58) + active waking (hr=86).
        rows = recording((0, 6))
        by_t = {r['t']: r for r in rows}
        # 1) 75-minute quiet desk meeting 10:00-11:15 at waking HR (88 bpm, mf=0.08): must be rejected.
        for t in range(at(10), at(11.25), 300):
            by_t[t].update(hr=88, movement=3, movingFraction=0.08, gyroP90=2.5, gyroActiveFraction=0.04)
        # 2) 75-minute genuine deeply-still nap 15:00-16:15 (hr=60, mf=0.0) with a calm
        #    pre-nap flank (movement-only on left: hr=62, mv=20; joint on right: hr=86, mv=45).
        for t in range(at(14.5), at(15), 300):
            by_t[t].update(hr=62, movement=20, movingFraction=0.35)
        for t in range(at(15), at(16.25), 300):
            by_t[t].update(hr=60, movement=1.5, movingFraction=0.0, gyroP90=1.1, gyroActiveFraction=0.0)
        night = detect(rows)
        self.assertEqual((night['start'], night['end']), (at(0), at(6)))
        self.assertEqual([(e['kind'], e['start'], e['end']) for e in night['episodes']],
                         [('nap', at(15), at(16.25))])

    def test_extended_pulse_wake_recovers_3h_motion_dropout_and_rejects_outage(self):
        # Motion cuts out at 03:00 (3 hours before 06:00 wake-up), pulse stays continuous.
        rows = recording((-2, 6))
        for r in rows:
            if r['t'] >= at(3):
                r.update(movement=None, movementSeconds=0, movingFraction=None)
        night = detect(rows)
        self.assertEqual(night['source'], 'detected')
        self.assertEqual(night['confidence'], 'limited')
        self.assertEqual((night['start'], night['end']), (at(-2), at(6)))
        self.assertTrue(night['complete'])
        # Truncating the recording at 06:00 (no observed wake rise) must still reject.
        self.assertEqual(detect([r for r in rows if r['t'] < at(6)])['source'], 'planned')
        # A 30-minute outage inside the pulse-only stretch must still reject.
        gapped = [r for r in rows if not at(4) <= r['t'] < at(4.5)]
        self.assertEqual(detect(gapped)['source'], 'planned')
        # A single transient high-HR bin before a 30-min outage must not bridge the outage.
        spike_gap = [dict(r) for r in rows if not at(4) + 300 <= r['t'] < at(4.5) + 300]
        for r in spike_gap:
            if r['t'] in (at(4), at(4.5) + 300, at(4.5) + 600):
                r['hr'] = 86
        self.assertEqual(detect(spike_gap)['source'], 'planned')
        # Motion returning with joint active wake at moderate HR (in [wake_lo, wake_hi))
        # after 3h pulse-only must still confirm wake-up.
        joint_ret = [dict(r) for r in rows]
        for r in joint_ret:
            if r['t'] >= at(6):
                r.update(hr=68, movement=40, movementSeconds=299, movingFraction=0.60)
        night_joint = detect(joint_ret)
        self.assertEqual(night_joint['source'], 'detected')
        self.assertEqual((night_joint['start'], night_joint['end']), (at(-2), at(6)))

    def test_float_stamp_timestamps_with_motion30_do_not_crash_refinement(self):
        # coach.stamp() returns float timestamps; refinement must handle floats cleanly.
        mid_f = coach.stamp(DAY, '00:00')
        rows = []
        for h_idx in range(-48, 120):
            t = mid_f + h_idx * 300
            resting = mid_f <= t < mid_f + 7 * 3600
            hr, mv, mf = (58, 2.0, 0.0) if resting else (86, 40.0, 0.6)
            m30 = [(t + k * 30, mv, mf, 28, 1.0 if resting else 15.0, 0.0 if resting else 0.4)
                   for k in range(10)]
            rows.append(dict(t=t, hr=hr, seconds=300, movement=mv, movementSeconds=299,
                             movingFraction=mf, motion30=m30,
                             samples=[(t + s, hr) for s in range(0, 300, 5)]))
        night = coach.sleep_summary(DAY, rows, {}, {}, mid_f + 10 * 3600)
        self.assertEqual(night['source'], 'detected')
        self.assertEqual((night['start'], night['end']), (int(mid_f), int(mid_f + 7 * 3600)))

    def test_one_minute_boundary_refinement(self):
        # Build real 1 Hz packets switching from active -> still at 23:42 and still -> active at 07:18.
        t_start = at(-1) + 42 * 60   # 23:42
        t_end = at(7) + 18 * 60      # 07:18
        rows = []
        for bt in range(at(-3), at(9), 300):
            frames = []
            for s in range(300):
                t = bt + s
                if t_start <= t < t_end:
                    frames.append((t, 'motion', dict(hr=58, ax=0.0, ay=0.0, az=1.0, wx=0.5, wy=0.2, wz=0.2)))
                else:
                    ax = 0.08 if s % 2 else 0.0
                    frames.append((t, 'motion', dict(hr=86, ax=ax, ay=0.0, az=1.0, wx=15.0, wy=5.0, wz=5.0)))
            rows.append(coach.block(bt, frames))
        night = detect(rows)
        self.assertEqual(night['source'], 'detected')
        self.assertEqual((night['start'], night['end']), (t_start, t_end))

    def test_viterbi_hmm_and_actigraphy_staging_and_cache_invalidation(self):
        # 40 minutes of 5-second samples with a controlled probability stream.
        start, end = 0, 2400
        samples = [(t, 60) for t in range(start, end, 5)]
        # Sequence of 80 epochs: mostly Light, with one single-epoch Deep flicker at ep 20,
        # marginal Awake at ep 32..43 (P=[0.48, 0.32, 0.10, 0.10]), clear Awake at ep 55..62,
        # and Light at ep 65..74 where motion will spike.
        seq = []
        for ep in range(80):
            if ep == 20:
                seq.append([0.05, 0.30, 0.55, 0.10])
            elif 32 <= ep < 44:
                seq.append([0.48, 0.32, 0.10, 0.10])
            elif 55 <= ep < 63:
                seq.append([0.82, 0.10, 0.04, 0.04])
            else:
                seq.append([0.05, 0.75, 0.10, 0.10])
        it_iter = iter(seq)
        with patch.object(staging, 'predict_proba', side_effect=lambda _t, _v: next(it_iter)):
            no_mot = staging.classify(start, end, samples)
        # Single-epoch Deep flicker at ep 20 (t=600..630) must be smoothed away by Viterbi.
        self.assertTrue(all(lab != 'Deep' for _, _, lab in no_mot))
        # Without motion, marginal Awake (ep 32..43) and strong Awake (ep 55..62) both decode Awake.
        awake_no_mot = sum((b - a) for a, b, lab in no_mot if lab == 'Awake')
        self.assertGreaterEqual(awake_no_mot, 500)

        # Now provide 30 s motion: dead still during ep 32..62, active movement during ep 65..74.
        motion = []
        for ep in range(80):
            t30 = start + ep * 30
            if 65 <= ep < 75:
                motion.append((t30, 32.0, 0.48, 28, 18.0, 0.40))
            else:
                motion.append((t30, 1.5, 0.0, 28, 1.0, 0.0))
        it_iter2 = iter(seq)
        with patch.object(staging, 'predict_proba', side_effect=lambda _t, _v: next(it_iter2)):
            with_mot = staging.classify(start, end, samples, motion=motion)
        # Ep 32..43 (marginal motionless Awake, t=960..1320) flips to Light.
        self.assertTrue(all(lab != 'Awake' for a, b, lab in with_mot if a >= 960 and b <= 1320))
        # Ep 55..62 (strong HR Awake, t=1650..1890) remains Awake even while motionless.
        self.assertTrue(any(lab == 'Awake' and a < 1890 and b > 1650 for a, b, lab in with_mot))
        # Ep 65..74 (active movement, t=1950..2250) flips to Awake.
        self.assertTrue(any(lab == 'Awake' and a < 2250 and b > 1950 for a, b, lab in with_mot))

        # _stages cache must invalidate when motion30 arrives on late backfill.
        row_a = dict(t=0, samples=samples, motion30=())
        row_b = dict(t=0, samples=samples, motion30=tuple(motion))
        coach._sleep_cache.clear()
        with patch.object(staging, 'classify', return_value=[[0, 30, 'Light']]) as cls:
            coach._stages(start, end, [row_a])
            coach._stages(start, end, [row_a])
            self.assertEqual(cls.call_count, 1)
            coach._stages(start, end, [row_b])
            self.assertEqual(cls.call_count, 2)

    def test_ten_minute_motion_dropout_mid_sleep_preserves_night(self):
        # Losing motion for 10 or 20 minutes mid-sleep while sleeping pulse continues
        # must keep the single 8-hour night intact.
        for drop_min in (10, 20):
            rows = recording((-1, 7))
            for r in rows:
                if at(3) <= r['t'] < at(3) + drop_min * 60:
                    r.update(movement=None, movementSeconds=0, movingFraction=None)
            night = detect(rows)
            self.assertEqual(night['source'], 'detected', f'drop_min={drop_min}')
            self.assertEqual((night['start'], night['end']), (at(-1), at(7)))
            self.assertTrue(night['complete'])

    def test_ten_and_fifteen_minute_bathroom_breaks_preserve_night_and_recovery(self):
        # Brief 10-min or 15-min active bathroom break mid-night must not split the night
        # or lose recovery eligibility.
        for break_min in (10, 15):
            rows = recording((-1, 7))
            for r in rows:
                if at(3) <= r['t'] < at(3) + break_min * 60:
                    r.update(hr=86, movement=45, movingFraction=0.65,
                             samples=[(r['t'] + s, 86) for s in range(0, 300, 5)])
            night = detect(rows)
            self.assertEqual(night['source'], 'detected', f'break_min={break_min}')
            self.assertEqual((night['start'], night['end']), (at(-1), at(7)))
            self.assertTrue(night['complete'])
            daily = dict(date=DAY.isoformat(), sleep=night)
            coach._night_signals(daily, rows, rows, 15)
            self.assertEqual((daily['rhr'], daily['hrv'], daily['resp']), (60, 45, 15))
            self.assertTrue(coach.recovery_eligible(daily))

    def test_motion_stop_at_0530_with_0600_wake_reports_0600(self):
        # Motion stops at 05:30 while sleeping pulse continues to 06:00; waking at 06:00
        # (with resumed active motion OR pulse-only) must place wake at 06:00, not 05:30.
        for resume_motion in (True, False):
            rows = recording((-2, 6))
            for r in rows:
                if at(5.5) <= r['t'] < at(6) or (not resume_motion and r['t'] >= at(6)):
                    r.update(movement=None, movementSeconds=0, movingFraction=None)
            night = detect(rows)
            self.assertEqual(night['source'], 'detected', f'resume={resume_motion}')
            self.assertEqual((night['start'], night['end']), (at(-2), at(6)))
            self.assertEqual(night['confidence'], 'limited')
        # Symmetric onset case: motion starts 30 min after sleep onset (00:00 -> 00:30).
        rows_late_mot = recording((0, 7))
        for r in rows_late_mot:
            if at(0) <= r['t'] < at(0.5):
                r.update(movement=None, movementSeconds=0, movingFraction=None)
        night_onset = detect(rows_late_mot)
        self.assertEqual(night_onset['source'], 'detected')
        self.assertEqual((night_onset['start'], night_onset['end']), (at(0), at(7)))
        self.assertEqual(night_onset['confidence'], 'limited')

    def test_refined_boundary_excludes_partial_post_wake_block_from_night_signals(self):
        # A refined 23:18 -> 04:56 window must exclude partial 5-min blocks 23:15-23:20
        # and 04:55-05:00 from overnight RHR/HRV/resp.
        t_start = at(-1) + 18 * 60   # 23:18
        t_end = at(4) + 56 * 60      # 04:56
        rows = recording((-1, 5))
        by_t = {r['t']: r for r in rows}
        # Inject extreme post-wake/pre-sleep values into partial edge blocks that stay <= quiet.
        by_t[at(-1) + 15 * 60].update(hr=88, hrv=180, resp=22, movement=5)  # 23:15-23:20
        by_t[at(4) + 55 * 60].update(hr=88, hrv=180, resp=22, movement=5)   # 04:55-05:00
        # Make interior 4 blocks deterministic so including either edge block changes the median.
        interior = [r for r in rows if t_start <= r['t'] and r['t'] + 300 <= t_end]
        for idx, r in enumerate(interior):
            r.update(hr=58, hrv=40 if idx < len(interior) // 2 else 42, resp=14)
        daily_a = dict(sleep=dict(source='detected', start=t_start, end=t_end, complete=True))
        coach._night_signals(daily_a, rows, rows, 15)
        # Mutate the partial edge blocks further; overnight vitals must be completely invariant.
        by_t[at(-1) + 15 * 60].update(hr=120, hrv=250, resp=25)
        by_t[at(4) + 55 * 60].update(hr=120, hrv=250, resp=25)
        daily_b = dict(sleep=dict(source='detected', start=t_start, end=t_end, complete=True))
        coach._night_signals(daily_b, rows, rows, 15)
        self.assertEqual((daily_a['rhr'], daily_a['hrv'], daily_a['resp']),
                         (daily_b['rhr'], daily_b['hrv'], daily_b['resp']))
        self.assertEqual(daily_a['rhr'], 58)
        self.assertLessEqual(daily_a['hrv'], 42)

    def test_motionless_68pct_awake_stays_awake(self):
        # 20 minutes (40 epochs) at 68% predicted Awake must stay Awake even when motionless.
        start, end = 0, 3600  # 120 epochs = 60 min
        samples = [(t, 62) for t in range(start, end, 5)]
        seq = []
        for ep in range(120):
            if 40 <= ep < 80:
                seq.append([0.68, 0.25, 0.04, 0.03])
            else:
                seq.append([0.05, 0.80, 0.08, 0.07])
        motion = tuple((start + ep * 30, 1.5, 0.0, 28, 1.0, 0.0) for ep in range(120))
        it_iter = iter(seq)
        with patch.object(staging, 'predict_proba', side_effect=lambda _t, _v: next(it_iter)):
            segs = staging.classify(start, end, samples, motion=motion)
        awake_in_band = sum(
            max(0, min(b, 80 * 30) - max(a, 40 * 30))
            for a, b, lab in segs if lab == 'Awake'
        )
        self.assertGreaterEqual(awake_in_band, 1140)  # >= 19 of 20 min decoded Awake

    def test_gyro_opposite_oscillation_does_not_cancel_in_protocol_metrics(self):
        # Opposite +/-50 deg/s rotations inside one 100-sample WHOOP 4.0 motion burst
        # cancel in signed mean wx (~0) but remain ~50 deg/s in w_rms and fail _still().
        body = bytearray(1920)
        body[0], body[1] = 43, 10
        body[17] = 62  # hr at b[21] (offset 4 + 17)
        body[18] = 0   # 0 RR intervals
        # 1g on az (counts = 4096), +/-50 deg/s on wx (counts = +/-819 -> +/-49.988 deg/s)
        struct.pack_into('<100h', body, 489 - 4, *([4096] * 100))
        osc = [819 if i < 50 else -819 for i in range(100)]
        struct.pack_into('<100h', body, 692 - 4, *osc)
        frame = protocol.frame(bytes(body))
        kind, _, vals, _ = protocol.metrics(protocol.DATA, frame, wave=False)
        self.assertEqual(kind, 'motion')
        self.assertAlmostEqual(vals['wx'], 0.0, places=3)
        self.assertGreater(vals['w_rms'], 49.0)
        blk = coach.block(0, [(t, 'motion', vals) for t in range(300)])
        self.assertGreater(blk['gyroP90'], 49.0)
        self.assertFalse(coach._still(blk, 15))

    def test_staging_one_hour_outage_has_zero_cross_gap_persistence(self):
        # Stages before a 1-hour HR outage must have zero effect on post-outage stages.
        start, end = 0, 6000  # 200 epochs = 100 min
        # Keep epochs 0..39 (0..1200 s) and epochs 160..199 (4800..6000 s), 1-hour gap in between.
        samples = ([(t, 60) for t in range(0, 1200, 5)]
                   + [(t, 60) for t in range(4800, 6000, 5)])
        post_prob = [0.20, 0.36, 0.24, 0.20]
        # vector[2] is epoch / 120, so >= 1.0 selects strictly post-outage epochs (>= 3600 s).
        with patch.object(staging, 'predict_proba',
                          side_effect=lambda _t, v: post_prob if v[2] >= 1.0 else [0.02, 0.06, 0.90, 0.02]):
            segs_a = staging.classify(start, end, samples)
        with patch.object(staging, 'predict_proba',
                          side_effect=lambda _t, v: post_prob if v[2] >= 1.0 else [0.90, 0.06, 0.02, 0.02]):
            segs_b = staging.classify(start, end, samples)
        post_a = [s for s in segs_a if s[0] >= 4800]
        post_b = [s for s in segs_b if s[0] >= 4800]
        self.assertTrue(post_a)
        self.assertEqual(post_a, post_b)

    def test_partial_wear_two_day_sleep_not_rejected_by_prior_night_hr(self):
        # Wearing the strap only around sleep across two consecutive days (1h active 84 bpm
        # + 6h sleep 56/57 bpm + 1h active 84 bpm each day) must not let Day 1's sleep pull
        # wake_ref down and reject Day 2's sleep.
        rows = []
        for day_offset, sleep_hr in ((-24, 56), (0, 57)):
            for h in range(0, 8 * 12):  # 00:00..08:00 in 5-min bins
                t = at(day_offset) + h * 300
                resting = 12 <= h < 84  # 01:00..07:00
                hr, mv, mf = (sleep_hr, 2.0, 0.0) if resting else (84, 45.0, 0.6)
                rows.append(dict(t=t, hr=hr, seconds=300, movement=mv, movementSeconds=299,
                                 movingFraction=mf, hrv=45, resp=15,
                                 samples=[(t + s, hr) for s in range(0, 300, 5)]))
        night = coach.sleep_summary(DAY, rows, {}, {}, at(10))
        self.assertEqual(night['source'], 'detected')
        self.assertEqual((night['start'], night['end']), (at(1), at(7)))
