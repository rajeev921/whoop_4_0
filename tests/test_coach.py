from datetime import date, timedelta
import math
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import alarm4
import archive
import coach
import logbook
import protocol as p
import staging


class Coach(unittest.TestCase):
    def test_strongest_rr_stream_rejects_contact_gaps_and_replays(self):
        readings = [(i, 'realtime', dict(hr=62, rr=[0, 0])) for i in range(120)]
        for i in range(62):
            readings.extend([(i, 'history', dict(hr=62, rr=[950+10*(i % 2)]))]*2)
        readings.append((122, 'history', dict(contact=0, rr=[900])))
        current = coach.block(0, sorted(readings, key=lambda x: x[0]))
        self.assertEqual((current['hrv'], current['pairs']), (10, 61))
        self.assertEqual(current['lastRR'], dict(t=61, ms=960))
        self.assertIn('motion', coach.signal_reasons(current, 15, 4)[1])
        current.update(movement=0)
        self.assertIn('2 of 4', coach.signal_reasons(current, 15, 2)[1])
        self.assertEqual(coach.signal_reasons(current, 15, 4), ('', ''))
        self.assertIn('2 of 3 prior nights', coach.recovery_reason(
            dict(recovery=None, recoveryBaseline=dict(hrv=3, rhr=3, resp=2))))

    def test_intervals(self):
        rows = [(i, [1000 + (10 if i%2 else -10)]) for i in range(75)]
        self.assertEqual(coach.intervals(rows), (20, None, 74))
        self.assertEqual(coach.intervals([(i*6, rr) for i,rr in rows]), (None,None,0))

    def test_respiration(self):
        a = [(k, 1000+60*math.sin(math.tau*k*.25)) for k in range(180)]
        b = [(k, 1000+60*math.sin(math.tau*k*.15)) for k in range(180)]
        self.assertEqual(coach.respiratory(a), 15)
        self.assertIsNone(coach.respiratory(a[:90]+b[90:]))
        self.assertIsNone(coach.respiratory([(k,1000) for k in range(180)]))

    def test_activity(self):
        rows = coach.block(0, [(i, kind, dict(hr=125 if kind=='realtime' else 110))
                               for i in range(90) for kind in ('history','motion','realtime')])
        session = dict(kg=30, reps=8, sets=3, minutes=20, effort=6)
        d = coach.training([rows], [session], coach.DEFAULT_ZONES)
        self.assertEqual((d['zones'],d['kg'],d['reps']), ([0,0,90,0,0,0],720,24))
        self.assertGreater(d['muscle'], 0)
        self.assertIsNone(coach.training([],[],coach.DEFAULT_ZONES)['cardio'])

    def test_reserve_load_uses_full_range_and_bounds(self):
        rows = [dict(counts={45: 60, 120: 480, 200: 60})]
        original = coach.training(rows, [], coach.DEFAULT_ZONES)
        self.assertIsNone(original['reserveLoad'])
        measured = coach.training(rows, [], coach.DEFAULT_ZONES, 60, 180)
        self.assertEqual(measured['reserveLoad'], 5.0)
        self.assertEqual(measured['cardio'], original['cardio'])
        self.assertIsNone(coach.training(rows, [], coach.DEFAULT_ZONES, 60, 60)['reserveLoad'])
        self.assertIsNone(coach.training([dict(counts={120: 599})], [], coach.DEFAULT_ZONES,
                                         60, 180)['reserveLoad'])

    def test_optical_modulation(self):
        wave = [1000+100*math.sin(math.tau*15*i/(60*5.2015)) for i in range(315)]
        self.assertEqual(coach.modulation(wave), 15)
        self.assertIsNone(coach.modulation([200]*315))

    def test_stress(self):
        b = dict(seconds=250, hrv=60, hr=65, movement=5)
        rows = [dict(t=300*i, **b) for i in range(7)]
        rows[5].update(hr=100,hrv=20)
        rows[6]['movement'] = 300
        self.assertEqual(coach.stress_trace(rows,15), [[1200,1.0],[1500,3.0]])

    def test_stress_projection_keeps_full_reference_and_late_backfill(self):
        rows = [dict(t=i*300, seconds=250, hrv=60+i%11, hr=60+i%13, movement=5)
                for i in range(400)]
        for update in (0, 130):
            if update:
                rows[update]['movement'] = 35
            trace, hr, hrv = coach._stress_scan(rows, 15, cutoff=398*300)
            projected = coach._stress_scan(rows, 15, cutoff=398*300, trace_start=360*300)
            self.assertEqual(projected, (trace[-40:], hr, hrv))
            self.assertEqual((len(hr), len(hrv)), (288, 288))

    def test_sleep_reuses_only_equivalent_five_second_boundaries(self):
        rows = [dict(t=127, samples=[(127, 65), (132, 71)])]
        with patch.object(staging, 'classify', return_value=[]) as classify:
            coach._stages(127, 131.5, rows)
            coach._stages(127, 131.9, rows)
            self.assertEqual(classify.call_count, 1)
            coach._stages(127, 132, rows)
            coach._stages(127, 132.1, rows)
            self.assertEqual(classify.call_count, 3)

    def test_recovery(self):
        d = dict(hrv=35,rhr=55,resp=15,sleep={'performance':75})
        self.assertEqual(coach.recovery(d, [d]*3), (50, []))
        self.assertIsNone(coach.recovery(d, [d]*2)[0])
        score, alerts = coach.recovery(dict(d,rhr=70,resp=21), [d]*3)
        self.assertEqual(len(alerts),2)
        self.assertLess(score,50)
        self.assertIsNone(coach.recovery(dict(d,resp=None),[d]*3)[0])

    def test_recovery_reports_physical_deltas_separately_from_score(self):
        base = dict(hrv=35, rhr=60, resp=15, sleep={'performance': 75})
        _, alerts, drivers = coach.recovery_detail(dict(base, rhr=68), [base]*3)
        self.assertEqual(drivers['rhr']['delta'], 8)
        self.assertEqual(drivers['rhr']['impact'], -2)
        self.assertEqual(drivers['hrv']['delta'], 0)
        self.assertIn('above', alerts[0])

    @staticmethod
    def recovery_day(day, **updates):
        night = dict(date=date(2026, 12, day).isoformat(), hrv=35, rhr=55, resp=15,
                     sleep=dict(complete=True, performance=75))
        night.update(updates)
        return night

    def test_baseline_ready_on_third_night_but_no_self_scoring(self):
        prior = []
        for day in range(1, 5):
            current = self.recovery_day(day)
            coach._daily_recovery(current, prior, 0)
            self.assertEqual(current['recoveryPriorNights'], day - 1)
            self.assertEqual(current['recoveryNextNights'], day)
            self.assertTrue(current['recoveryEligible'])
            self.assertEqual(current['recovery'], 50 if day == 4 else None)
            if day == 3:
                self.assertEqual(current['recoveryReason'],
                                 '3 of 3 nights collected. First score after the next qualifying night.')
                self.assertIsNone(coach.recovery(current, prior + [current])[0])
                self.assertIsNone(coach.recovery(current, prior + prior)[0])
            prior.append(current)

    def test_recovery_requires_all_vitals_on_the_same_complete_nights(self):
        prior = [self.recovery_day(2, hrv=None), self.recovery_day(3, resp=None),
                 self.recovery_day(4, rhr=None), self.recovery_day(5),
                 self.recovery_day(6, sleep=dict(complete=False, performance=75)),
                 self.recovery_day(7, sleep=dict(complete=True, performance=None))]
        current = self.recovery_day(8)
        coach._daily_recovery(current, prior, 0)
        self.assertEqual(current['recoveryBaseline'], dict(hrv=5, rhr=5, resp=5))
        self.assertEqual(current['recoveryPriorNights'], 1)
        self.assertEqual(current['recoveryNextNights'], 2)
        self.assertIsNone(current['recovery'])
        self.assertIn('2 of 3 nights collected', current['recoveryReason'])
        baseline = [self.recovery_day(i) for i in (3, 4, 5)]
        for incomplete, clue in (
                (dict(sleep=dict(complete=False, performance=75)), 'coverage'),
                (dict(sleep=dict(complete=False, performance=None, end=100)), 'window to end'),
                (dict(hrv=None), 'HRV'), (dict(resp=None), 'breathing')):
            day = self.recovery_day(8, **incomplete)
            coach._daily_recovery(day, baseline, 0)
            self.assertFalse(day['recoveryEligible'])
            self.assertIsNone(day['recovery'])
            self.assertIn(clue, day['recoveryReason'])

    def test_recovery_reference_expires_by_date_and_excludes_partial_outliers(self):
        current = self.recovery_day(30)
        prior = [self.recovery_day(d) for d in (7, 8, 9, 29)]
        coach._daily_recovery(current, prior[:3:2] + prior[3:], 0)
        self.assertEqual(current['recoveryPriorNights'], 2)
        # The ninth is 21 days ago and leaves the reference tomorrow.
        self.assertEqual(current['recoveryNextNights'], 2)
        self.assertIsNone(current['recovery'])
        prior.extend([self.recovery_day(28), self.recovery_day(27, rhr=130, resp=None),
                      self.recovery_day(26, rhr=130, hrv=None), self.recovery_day(25, rhr=130, resp=None)])
        score, alerts, drivers = coach.recovery_detail(current, prior)
        self.assertEqual((score, alerts, drivers['rhr']['delta']), (50, [], 0))

    def test_naps_raise_recovery_but_not_the_vitals(self):
        prior = [self.recovery_day(d, sleep=dict(complete=True, performance=75, totalPerformance=75))
                 for d in (1, 2, 3)]
        short = self.recovery_day(4, sleep=dict(complete=True, performance=60, totalPerformance=60))
        napped = self.recovery_day(4, sleep=dict(complete=True, performance=60, totalPerformance=80))
        self.assertEqual(coach.recovery(napped, prior)[0] - coach.recovery(short, prior)[0], 7)

    def test_first_visible_day_has_its_full_reference_window(self):
        today = date(2026, 12, 24)
        with tempfile.TemporaryDirectory() as folder:
            store = archive.Archive(Path(folder)/'db', 'demo')
            self.addCleanup(store.close)
            now = coach.stamp(today, '12:00')
            with patch.object(coach, 'blocks', return_value=[]) as blocks:
                coach.summary(store.db, now)
                self.assertEqual(blocks.call_args.args[1], coach.stamp(today-timedelta(days=16), '00:00'))
            rows = []
            for age in (20, 17, 15, 13):
                _, samples = self.night_rows(today - timedelta(days=age))
                rows.extend(dict(r, hrv=35, resp=15, counts={60:300}, lastRR=None) for r in samples)
            store.add(p.HR, bytes([0, 60]), rows[0]['t'])
            store.db.commit()
            with patch.object(coach, 'blocks', return_value=rows):
                report = coach.summary(store.db, now)
            self.assertEqual(len(report['days']), 14)
            self.assertIsNotNone(report['days'][0]['recovery'])

    def test_stress_day_follows_berlin_clock(self):
        with patch.object(coach, 'ZONE', ZoneInfo('Europe/Berlin')), tempfile.TemporaryDirectory() as folder:
            store = archive.Archive(Path(folder)/'db', 'demo')
            try:
                for day, expected in [(date(2026, 3, 29), 276), (date(2026, 10, 25), 300),
                                      (date(2026, 12, 13), 288)]:
                    summary = coach.summary(store.db, coach.stamp(day, '12:00'))
                    start, end = summary['stressDay']
                    self.assertEqual(start, coach.stamp(day, '00:00'))
                    self.assertEqual((end - start) / 300, expected)
            finally:
                store.close()

    def test_stages_sparse(self):
        self.assertFalse(staging.classify(0,3600,[(i,60) for i in range(20)]))
        samples = [(i, 68+2*math.cos(i/37)) for i in range(0,7200,5) if not 2400<=i<3000]
        stages = staging.classify(0,7200,samples)
        self.assertTrue(stages)
        self.assertTrue(all(b<=2400 or a>=3000 for a,b,k in stages))
        self.assertTrue(all(k in staging.LABELS for _,_,k in stages))

    def test_planned_night(self):
        d = date(2026,12,10)
        t = coach.stamp(d, '07:00')
        night = coach.sleep_summary(d, [], {}, {}, t)
        self.assertEqual(night['end']-night['start'],28800)
        self.assertIsNone(night['performance'])
        self.assertEqual(night['source'], 'planned')
        self.assertEqual(night['coveragePct'], 0)
        self.assertEqual(night['motionCoveragePct'], 0)
        self.assertIsNone(night['confidence'])
        self.assertTrue(night['reason'])

    @staticmethod
    def night_rows(day):
        end = coach.stamp(day, '07:00')
        rows = []
        # 23:30–07:30 quiet period with a short active interruption.
        for i in range(-120, 36):
            t = end + i * 300
            pulse, movement = (60, 4) if -90 <= i < 6 and i != -30 else (83, 40)
            rows.append(dict(t=t, hr=pulse, movement=movement, movementSeconds=299,
                             phoneMotion=299, phoneMoving=180 if movement == 40 else 0,
                             seconds=300, samples=[(t+j, pulse) for j in range(0, 300, 5)]))
        return end, rows

    def test_automatic_sleep_requires_an_observed_wake_up(self):
        day = date(2026, 12, 10)
        end, rows = self.night_rows(day)
        night = coach.sleep_summary(day, rows, {}, {}, end + 10800)
        self.assertEqual(night['source'], 'detected')
        self.assertFalse(night['planned'])
        self.assertEqual((night['start'], night['end']), (end - 27000, end + 1800))
        self.assertEqual(night['confidence'], 'moderate')
        self.assertEqual(night['motionCoveragePct'], 100)
        self.assertGreater(night['coveragePct'], 95)
        self.assertTrue(night['complete'])
        # The end of a recording does not count as a wake transition.
        early = coach.sleep_summary(day, rows, {}, {}, end + 1800)
        self.assertEqual(early['source'], 'planned')
        self.assertIn('not confirmed', early['reason'])
        # Movement alone finds the same night when the pulse hardly changes.
        flat = [dict(row, hr=60, samples=[(t, 60) for t, _ in row['samples']]) for row in rows]
        night = coach.sleep_summary(day, flat, {}, {}, end + 10800)
        self.assertEqual((night['start'], night['end']), (end - 27000, end + 1800))

    def test_manual_bedtime_overrides_and_cached_stages_are_private(self):
        day = date(2026, 12, 10)
        end, rows = self.night_rows(day)
        entry = dict(bed='23:30', wake='07:30')
        night = coach.sleep_summary(day, rows, entry, {}, end + 10800)
        self.assertEqual(night['source'], 'logged')
        self.assertIsNone(night['confidence'])
        night['stages'][0][2] = 'changed'
        night['minutes']['REM'] = -1
        detected = coach.sleep_summary(day, rows, {}, {}, end + 10800)
        self.assertEqual(detected['source'], 'detected')
        self.assertNotEqual(detected['stages'][0][2], 'changed')
        self.assertGreaterEqual(detected['minutes']['REM'], 0)
        entry = dict(bed='23:45', wake='07:15')
        logged = coach.sleep_summary(day, rows, entry, {}, end + 10800)
        self.assertEqual((logged['start'], logged['end']), (end - 26100, end + 900))

    def test_late_motion_changes_detection_without_filling_gaps(self):
        day = date(2026, 12, 10)
        end, rows = self.night_rows(day)
        gap = end - 7200
        rows = [row for row in rows if row['t'] != gap]
        sparse = [dict(row, movementSeconds=40, phoneMotion=40) for row in rows]
        before = coach.sleep_summary(day, sparse, {}, {}, end + 10800)
        self.assertNotEqual(before['confidence'], 'moderate')
        self.assertEqual(before['motionCoveragePct'], 0)
        after = coach.sleep_summary(day, rows, {}, {}, end + 10800)
        self.assertEqual(after['source'], 'detected')
        self.assertLess(after['motionCoveragePct'], 100)
        self.assertTrue(all(b <= gap or a >= gap + 300 for a, b, _ in after['stages']))
        # A long gap is never counted, and never bridged.
        broken = [r for r in rows if not end - 19100 < r['t'] < end - 11000]
        night = coach.sleep_summary(day, broken, {}, {}, end + 10800)
        self.assertEqual((night['start'], night['end']), (end - 11000 + 200, end + 1800))
        self.assertLess(night['totalAsleep'], 60 * 6)

    def test_short_rest_does_not_replace_main_night(self):
        day = date(2026, 12, 10)
        end, rows = self.night_rows(day)
        only_nap = [r for r in rows if r['t'] < end - 23400 or r['t'] >= end + 1800]
        night = coach.sleep_summary(day, only_nap, {}, {}, end + 10800)
        self.assertEqual(night['source'], 'planned')
        self.assertIsNone(night['performance'])

    def test_a_wake_up_stays_inside_the_night(self):
        day = date(2026, 12, 10)
        end, rows = self.night_rows(day)
        for r in rows:
            if end - 13500 <= r['t'] < end - 12000:
                r.update(movement=40, phoneMoving=180, hr=83, samples=[(t, 83) for t, _ in r['samples']])
        night = coach.sleep_summary(day, rows, {}, {}, end + 10800)
        self.assertEqual((night['start'], night['end']), (end - 27000, end + 1800))
        self.assertEqual(night['wakes'], [[end - 13500, end - 12000], [end - 9000, end - 8700]])
        self.assertEqual(night['asleep'], 480 - 30)
        self.assertGreaterEqual(night['minutes']['Awake'], 25)
        self.assertTrue(night['complete'])

    def test_history_supports_rest_without_raw_waveforms(self):
        with tempfile.TemporaryDirectory() as folder:
            store = archive.Archive(Path(folder)/'db', 'demo')
            try:
                logbook.edit(store.db, dict(key='settings', rev=0,
                                            value={'maxHR': 180, 'restGoal': 240}))
                wake = coach.stamp(date(2026, 3, 29), '07:15')
                start = wake - 14400
                quiet = ['{"contact_raw":1,"hr":60,"gx":0,"gy":0,"gz":1}',
                         '{"contact_raw":1,"hr":60,"gx":0.001,"gy":0,"gz":1}']
                active = ['{"contact_raw":1,"hr":84,"gx":0,"gy":0,"gz":1}',
                          '{"contact_raw":1,"hr":84,"gx":0.04,"gy":0,"gz":1}']
                sql = "INSERT INTO packets(t, kind, vals) VALUES (?, 'history', ?)"
                store.db.executemany(sql, (
                    (start + i, (quiet if 0 <= i < 14400 else active)[i % 2])
                    for i in range(-1200, 15600)))
                # The previous day has three quiet bins and cannot yield HRV.
                prior = coach.stamp(date(2026, 3, 28), '03:15')
                store.db.executemany(sql, ((prior + i, quiet[i % 2]) for i in range(900)))
                store.db.commit()
                report = coach.summary(store.db, wake + 3600)
                day = report['today']
                self.assertEqual(day['sleep']['source'], 'detected')
                self.assertEqual((day['sleep']['start'], day['sleep']['end']), (start, wake))
                self.assertEqual(day['sleep']['motionCoveragePct'], 100)
                self.assertEqual(day['sleep']['rawCoverage']['seconds'], 0)
                self.assertEqual(day['sleep']['rawCoverage']['total'], 14400)
                self.assertEqual(day['rhr'], 60)
                self.assertEqual(day['training']['reserveLoad'], 8)
                self.assertEqual(day['recoveryBaseline'], dict(hrv=0, rhr=1, resp=0))
                self.assertIsNone(day['recovery'])
                self.assertEqual(report['days'][-1]['asleep'], day['sleep']['asleep'])
                self.assertIsNone(report['days'][-2]['asleep'])
            finally:
                store.close()

    def test_paired_score_wins_everywhere_without_altering_staging(self):
        from contextlib import closing
        now = coach.stamp(date(2026,12,10), '15:00')
        row = dict(date='2026-12-10', start=now-30000, end=now-9000, restMin=300,
                   recovery=55, eligible=True, provisional=False, baselineNights=5,
                   nextBaselineNights=6, inputs=[0,0,0,1,0,0,0,60])
        check = dict(received=now, asOf=now, days=[row], scores={})
        with tempfile.TemporaryDirectory() as folder:
            store = archive.Archive(Path(folder)/'db', 'demo')
            self.addCleanup(store.close)
            with closing(archive.readonly(store.path)) as db:
                original = coach.summary(db,now)
                with patch.object(coach,'_paired_nights',return_value=check):
                    s = coach.summary(db,now)
                    self.assertNotIn('pixelCheck',s)
                    self.assertEqual(coach.summary(db,now,dashboard=True)['pixelCheck']['days'],[row])
                    self.assertEqual(s['today']['sleep'], original['today']['sleep'])
                    self.assertEqual(s['today']['recoveryDrivers']['rest']['delta'],60)
                    self.assertEqual(s['today']['recoveryPriorNights'],5)
                    self.assertEqual(s['today']['recoveryNextNights'],6)
                    self.assertIn('55/100',s['insights']['cards'][0]['value'])
                    for view in (s['today'],s['days'][-1],s['longDays'][-1]):
                        self.assertEqual((view['recovery'],view['recoverySource']),(55,'Pixel'))
                    self.assertEqual(s['trend'][-1][1],55)
                    row.update(recovery=0, inputs=[-3,3,3,-3,-30,20,6,-220])
                    self.assertEqual(coach.summary(db,now)['today']['recovery'],0)
                    row.update(recovery=None,eligible=False,inputs=[],restMin=120)
                    corrected=coach.summary(db,now)
                    self.assertIsNone(corrected['trend'][-1][1])
                    self.assertIn('120 of 180',corrected['today']['recoveryReason'])
                self.assertEqual(coach.summary(db,now),original)

    def test_summary(self):
        with tempfile.TemporaryDirectory() as folder:
            store = archive.Archive(Path(folder)/'db', 'demo')
            try:
                now = coach.stamp(date(2026,12,10), '15:00')
                s = coach.summary(store.db,now)
                self.assertEqual(len(s['week']),9)
                self.assertIsNone(s['today']['rhr'])
                self.assertEqual(s['today']['recoveryBaseline'], dict(hrv=0, rhr=0, resp=0))
                self.assertEqual(len(s['days']), 14)
                self.assertEqual(s['days'][-1], dict(date='2026-12-10', rhr=None, hrv=None,
                                                    resp=None, recovery=None, cardio=None,
                                                    asleep=None, recoveryReason=s['today']['recoveryReason']))
                self.assertIn('0 of 3 prior nights', s['days'][-1]['recoveryReason'])
                self.assertIn('0 of 60', s['current']['hrvReason'])
                for i in range(150):
                    store.add(p.HR,bytes([16,75,0,4]),now-150+i)
                store.db.commit()
                s = coach.summary(store.db,now)
                self.assertEqual(s['current']['pairs'],149)
                self.assertEqual(s['today']['training']['observed'],150)
                self.assertEqual(s['days'][-1]['cardio'], s['today']['training']['cardio'])
                logbook.edit(store.db,dict(key='settings',rev=0,value={'maxHR':185}))
                logbook.edit(store.db,dict(key='2026-12-10',rev=0,value={'lean':82}))
                self.assertEqual(coach.summary(store.db,now)['today']['lean'],82)
            finally:
                store.close()

    def test_optical_rate_single_index_scan_and_empty_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = archive.Archive(Path(tmp)/'opt.sqlite', 'test')
            try:
                base = 1_700_000_000
                # Build 126 synthetic optical frames with a clear 15 bpm modulation.
                for k in range(126):
                    t = base + k * 0.96
                    sec = int(t)
                    tick = int((t - sec) * 32768)
                    raw = bytearray(1932)
                    raw[4:6] = bytes([43, 11])
                    struct.pack_into('<IH', raw, 11, sec, tick)
                    raw[18:20] = bytes([50, 4])
                    raw[1293:1296] = bytes([50, 2, 200])
                    vals = [int(1000 + 100 * math.sin(math.tau * 15 * (k * 5 + j // 10) / (60 * 5.2015)))
                            for j in range(50)]
                    for offset in (42, 242, 1317, 1517):
                        struct.pack_into('<50i', raw, offset, *vals)
                    store.db.execute("INSERT INTO packets(t,kind,raw) VALUES(?,?,?)",
                                     (t, 'optical', bytes(raw)))
                store.db.commit()
                queries = []
                store.db.set_trace_callback(queries.append)
                self.assertEqual(coach.blocks(store.db, base, base), [])
                self.assertEqual(coach.blocks(store.db, base + 10, base), [])
                self.assertEqual(queries, [])
                rate = coach.optical_rate(store.db, base - 1, base + 200)
                self.assertEqual(rate, 15.0)
                optical_scans = [q for q in queries if "kind='optical'" in q]
                pk_fetches = [q for q in queries if 'WHERE id IN (' in q]
                self.assertEqual(len(optical_scans), 1)
                self.assertEqual(len(pk_fetches), 1)
            finally:
                store.close()

    def test_tier2_long_days_baselines_active_minutes_and_insights(self):
        # 1. Motion minutes use 1-second motion comparisons, independent of pulse duration.
        rows = [
            dict(seconds=300, movementSeconds=300, movement=5),
            dict(seconds=300, movementSeconds=45, movement=60),
            dict(seconds=46, movementSeconds=299, movement=25),
        ]
        act = coach._active_minutes(rows, 15)
        self.assertEqual((act['activeMin'], act['moderateMin'], act['vigorousMin']), (5.7, 5.0, 0.8))
        self.assertIsNone(coach._active_minutes([dict(seconds=300, movementSeconds=0, movement=None)], 15)['activeMin'])

        # 2. Personal baselines include recovery as well as physical metrics.
        synth = [dict(date=(date(2026, 11, 1) + timedelta(days=i)).isoformat(),
                      recovery=60 + (i % 5) * 4,
                      hrv=50 + (i % 5) * 3, rhr=55 + (i % 3), resp=14.5 + (i % 2) * .5,
                      asleep=420 + (i % 4) * 15, cardio=40 + (i % 5) * 5, activeMin=30 + (i % 4) * 10)
                 for i in range(12)]
        synth.append(dict(date='2026-11-13', recovery=78, hrv=72, rhr=56, resp=15.0, asleep=450, cardio=52, activeMin=45))
        b = coach._personal_baselines(synth)
        self.assertIn('recovery', b)
        self.assertEqual(b['hrv']['status'], 'high')
        self.assertEqual(b['rhr']['status'], 'in')
        self.assertGreaterEqual(b['hrv']['count'], 10)

        # 3. targetCardio is strictly ordered (lo < hi) for all prior averages (2..100) and recoveries.
        for avg_c in (0, 2, 10, 45, 88, 100):
            for rec_v in (20, 50, 75):
                d_list = [dict(date=f'2026-11-{i+1:02d}', sleep=dict(complete=True, asleep=450, goal=480, performance=94),
                               training=dict(cardio=avg_c, observed=36000), activity=dict(activeMin=60),
                               recovery=rec_v, hrv=65, rhr=54, resp=14.5, alerts=[]) for i in range(8)]
                ins = coach._coach_insights(d_list[-1], d_list, synth, b, 0.5, dict(), 480, 0, 0)
                self.assertLess(ins['targetCardio'][0], ins['targetCardio'][1], (avg_c, rec_v, ins['targetCardio']))

        # 4. Readiness messaging never says "6 of 3" or "Building" once 3+ nights are collected.
        pending_ready = dict(date='2026-11-14', sleep=dict(complete=False, asleep=0, goal=480, performance=None),
                             training=dict(cardio=20, observed=3600), activity=dict(activeMin=10),
                             recovery=None, recoveryNextNights=6, recoveryReason='Waiting for sleep.',
                             hrv=None, rhr=None, resp=None, alerts=[])
        ins_ready = coach._coach_insights(pending_ready, [pending_ready], [], {}, None, dict(), 480, 0, 0)
        self.assertEqual(ins_ready['cards'][0]['title'], 'Baseline ready')
        self.assertEqual(ins_ready['cards'][0]['value'], 'Ready')

        # 5. Activity & cardio alone must never be counted as "vitals inside personal range".
        non_vital_baselines = dict(
            cardio=dict(lo=20, median=30, hi=45, count=5, current=30, status='in'),
            activeMin=dict(lo=20, median=30, hi=45, count=5, current=30, status='in'),
        )
        ins_nv = coach._coach_insights(pending_ready, [pending_ready], [], non_vital_baselines, None, dict(), 480, 0, 0)
        self.assertFalse(any('vital' in c['title'].lower() for c in ins_nv['cards']))

        # 6. 35-day _long_days cache populates on standalone reads & has zero splice recovery hole.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'long.sqlite'
            store = archive.Archive(path, 'test')
            try:
                coach._day_cache.clear()
                now = coach.stamp(date(2026, 12, 15), '14:00')
                old_t = coach.stamp(date(2026, 11, 10), '10:00')
                with store.db:
                    store.db.execute("INSERT INTO packets(t,kind,vals) VALUES(?,'standard','{\"hr\":68}')", (old_t,))
                    store.db.execute("INSERT INTO packets(t,kind,vals) VALUES(?,'standard','{\"hr\":72}')", (now - 60,))
                reader = archive.readonly(path)
                try:
                    s1 = coach.summary(reader, now)
                    self.assertEqual(len(s1['days']), 14)
                    self.assertGreaterEqual(len(s1['longDays']), 35)
                    self.assertGreater(len(coach._day_cache), 0)
                    self.assertIn('insights', s1)
                    self.assertTrue(s1['insights']['headline'])
                    self.assertIn('baselines', s1)
                    self.assertIn('activity', s1)
                    s2 = coach.summary(reader, now)
                    self.assertEqual(s1['longDays'], s2['longDays'])
                finally:
                    reader.close()
            finally:
                store.close()

        # 7. Chronological splice parity: 35 qualifying nights produce scores on every day from day 4..35.
        d0 = date(2026, 11, 10)
        full_35 = []
        for i in range(35):
            di = d0 + timedelta(days=i)
            full_35.append(dict(
                date=di.isoformat(),
                sleep=dict(complete=True, asleep=450, goal=480, performance=94),
                training=dict(cardio=45, observed=36000),
                activity=dict(activeMin=40),
                rhr=56, hrv=55, resp=14.5, steps=None, lean=None, vo2=None,
            ))
        stitched = []
        for d in full_35:
            copy_d = dict(d)
            coach._daily_recovery(copy_d, stitched, coach.stamp(date.fromisoformat(d['date']) + timedelta(days=1), '00:00'))
            stitched.append(copy_d)
        self.assertTrue(all(d['recovery'] is None for d in stitched[:3]))
        self.assertTrue(all(d['recovery'] is not None for d in stitched[3:]))

    def test_moving_90_day_window_preserves_recovery_scores(self):
        # In a 100-night archive, advancing the 90-day display window by 1 day
        # must keep all overlapping recovery scores identical (no warm-up drop on days 11-13).
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'hundred.sqlite'
            store = archive.Archive(path, 'test')
            try:
                base_day = date(2026, 9, 1)
                # Build synthetic cached 5-minute blocks directly via patch on coach.blocks
                # so 100 nights evaluate rapidly and deterministically.
                all_days = [base_day + timedelta(days=i) for i in range(101)]
                synth_rows = []
                for idx, d_obj in enumerate(all_days):
                    lo = coach.stamp(d_obj, '00:00')
                    # 8 hours of quiet overnight blocks (00:00..08:00) with deterministic vitals.
                    for b in range(96):
                        t = lo + b * 300
                        synth_rows.append(dict(
                            t=t, hr=56 + (idx % 3), hrv=55 + (idx % 5) * 2, resp=14.5,
                            movement=4.0, movementSeconds=280, seconds=295, pairs=200,
                            counts={56: 295}, lastRR=dict(t=t+10, ms=1050),
                            samples=[(t + s, 56 + (idx % 3)) for s in range(0, 300, 5)],
                        ))
                with store.db:
                    # Seed daily packet markers so _long_days sees the full 100-day span.
                    store.db.executemany(
                        "INSERT INTO packets(t,kind,vals) VALUES(?,'standard','{\"hr\":56}')",
                        ((coach.stamp(d_obj, '01:00'),) for d_obj in all_days))

                def fake_blocks(db, lo, hi):
                    return [r for r in synth_rows if lo <= r['t'] < hi]

                def fake_sleep(day, overnight, entry, pref, now, marks=()):
                    lo_s = coach.stamp(day, '00:00')
                    hi_s = coach.stamp(day, '08:00')
                    return dict(start=lo_s, end=hi_s, complete=True, asleep=460, goal=480,
                                performance=96, covered=480, minutes=dict(Awake=20, Light=200, Deep=120, REM=140),
                                stages=[[lo_s, hi_s, 'Light']], source='detected', confidence='high',
                                reason='Test', coveragePct=100, motionCoveragePct=100)

                reader = archive.readonly(path)
                try:
                    coach._day_cache.clear()
                    with patch.object(coach, 'blocks', side_effect=fake_blocks), \
                            patch.object(coach, 'sleep_summary', side_effect=fake_sleep):
                        day100 = coach.summary(reader, coach.stamp(all_days[99], '14:00'))['longDays']
                        day101 = coach.summary(reader, coach.stamp(all_days[100], '14:00'))['longDays']
                    self.assertEqual(len(day100), 90)
                    self.assertEqual(len(day101), 90)
                    # First three visible days of day100 (days 11-13) must all be scored (not None).
                    self.assertTrue(all(d['recovery'] is not None for d in day100[:3]), day100[:3])
                    map100 = {d['date']: d['recovery'] for d in day100}
                    map101 = {d['date']: d['recovery'] for d in day101}
                    overlap = sorted(set(map100) & set(map101))
                    self.assertEqual(len(overlap), 89)
                    for k in overlap:
                        self.assertEqual(map100[k], map101[k], f'drift on {k}')
                finally:
                    reader.close()
            finally:
                store.close()

    def test_pre_midnight_reference_night_preserved_and_respects_cutoff(self):
        # A logged sleep 16:00 -> 00:30 can qualify with measurements exclusively
        # before midnight on the preceding evening. Moving the 90-day horizon so
        # ref_start lands on that day must keep downstream recovery scores stable,
        # while still honoring settings.first as a hard collection cutoff.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'premidnight.sqlite'
            store = archive.Archive(path, 'test')
            try:
                jan3 = date(2026, 1, 3)
                jan4 = date(2026, 1, 4)
                jan6 = date(2026, 1, 6)
                jan8 = date(2026, 1, 8)
                jan11 = date(2026, 1, 11)
                logbook.edit(store.db, dict(key=jan4.isoformat(), rev=0, value=dict(bed='16:00', wake='00:30')))

                synth_rows = []
                packet_times = []
                # Jan 4 logged sleep 16:00..00:30 has packets ONLY on Jan 3 16:00..23:55 (8h of 8.5h = 94%).
                lo_jan3 = coach.stamp(jan3, '16:00')
                for b in range(96):
                    t = lo_jan3 + b * 300
                    synth_rows.append(dict(
                        t=t, hr=56, hrv=55, resp=14.5,
                        movement=4.0, movementSeconds=280, seconds=295, pairs=200,
                        counts={56: 295}, lastRR=dict(t=t+10, ms=1050),
                        samples=[(t + s, 56) for s in range(0, 300, 5)],
                    ))
                packet_times.append(coach.stamp(jan3, '20:00'))

                # Jan 6, Jan 8, Jan 11 have standard post-midnight qualifying nights.
                for idx, d_obj in enumerate((jan6, jan8, jan11), 1):
                    logbook.edit(store.db, dict(key=d_obj.isoformat(), rev=0, value=dict(bed='00:00', wake='08:00')))
                    lo = coach.stamp(d_obj, '00:00')
                    for b in range(96):
                        t = lo + b * 300
                        synth_rows.append(dict(
                            t=t, hr=56 + idx, hrv=55 + idx * 3, resp=14.5,
                            movement=4.0, movementSeconds=280, seconds=295, pairs=200,
                            counts={56 + idx: 295}, lastRR=dict(t=t+10, ms=1050),
                            samples=[(t + s, 56 + idx) for s in range(0, 300, 5)],
                        ))
                    packet_times.append(coach.stamp(d_obj, '01:00'))

                with store.db:
                    store.db.executemany(
                        "INSERT INTO packets(t,kind,vals) VALUES(?,'standard','{\"hr\":56}')",
                        ((t,) for t in packet_times))

                def fake_blocks(db, lo, hi):
                    return [r for r in synth_rows if lo <= r['t'] < hi]

                def fake_stages(start, end, relevant):
                    return [[r['t'], min(end, r['t'] + 300), 'Light']
                            for r in relevant if r['t'] < end and r['t'] + 300 > start]

                reader = archive.readonly(path)
                try:
                    coach._day_cache.clear()
                    # On 2026-04-09: horizon_start = 2026-01-10, ref_start = 2026-01-03.
                    # On 2026-04-10: horizon_start = 2026-01-11, ref_start = 2026-01-04.
                    with patch.object(coach, 'blocks', side_effect=fake_blocks), \
                            patch.object(coach, '_stages', side_effect=fake_stages):
                        day_before = coach.summary(reader, coach.stamp(date(2026, 4, 9), '14:00'))['longDays']
                        day_exact = coach.summary(reader, coach.stamp(date(2026, 4, 10), '14:00'))['longDays']
                        day_back = coach.summary(reader, coach.stamp(date(2026, 4, 9), '14:00'))['longDays']
                    r_before = {d['date']: d['recovery'] for d in day_before}[jan11.isoformat()]
                    r_exact = {d['date']: d['recovery'] for d in day_exact}[jan11.isoformat()]
                    r_back = {d['date']: d['recovery'] for d in day_back}[jan11.isoformat()]
                    self.assertIsNotNone(r_before)
                    self.assertEqual(r_exact, r_before)
                    self.assertEqual(r_back, r_before)

                    # Setting collection cutoff to 2026-01-04 must exclude Jan 3 evening packets,
                    # so Jan 4 cannot qualify and Jan 11 only has 2 prior nights (no recovery score).
                    logbook.edit(store.db, dict(key='settings', rev=0, value=dict(first=jan4.isoformat())))
                    coach._day_cache.clear()
                    with patch.object(coach, 'blocks', side_effect=fake_blocks), \
                            patch.object(coach, '_stages', side_effect=fake_stages):
                        day_cut = coach.summary(reader, coach.stamp(date(2026, 4, 10), '14:00'))['longDays']
                    r_cut = {d['date']: d['recovery'] for d in day_cut}[jan11.isoformat()]
                    self.assertIsNone(r_cut)
                finally:
                    reader.close()
            finally:
                store.close()


class Alarm(unittest.TestCase):
    def setUp(self):
        self.a = alarm4.Alarm()
        self.now = 1800000000
        self.target = self.now+600

    def reply(self, seq, code, body, result=1):
        self.a.receive(p.RESPONSE, p.frame(bytes([36,0,code,seq,result])+body), self.now)

    def test_explicit_and_idle_only(self):
        self.assertIsNone(self.a.poll(4, self.now, True))
        self.a.request(dict(action='set', when=self.target), self.now)
        self.assertIsNone(self.a.poll(4, self.now, False))
        self.assertEqual(self.a.poll(4, self.now, True), p.command(11,4))
        self.reply(3,11,bytes(11))
        self.assertIsNone(self.a.poll(4, self.now, True))
        self.reply(4,11,struct.pack('<I',self.now)+bytes(7))
        self.assertEqual(self.a.poll(5, self.now, True),
                         p.frame(bytes([35,5,66,1])+struct.pack('<I',self.target)+bytes(4)))
        self.reply(5,66,b'')
        self.assertEqual(self.a.poll(6,self.now,True),p.frame(bytes([35,6,67,1])))
        self.reply(6,67,struct.pack('<I',self.target))
        self.assertIn('read back',self.a.view()['status'])
        self.assertIsNone(self.a.poll(7, self.now, True))

    def test_bad_clock(self):
        self.a.request(dict(action='disable',when=None),self.now)
        self.a.poll(1,self.now,True)
        self.reply(1,11,bytes(11))
        self.assertFalse(self.a.view()['pending'])
        self.assertIsNone(self.a.poll(2,self.now,True))

    def test_disable(self):
        self.a.request(dict(action='disable',when=None),self.now)
        self.a.poll(1,self.now,True)
        self.reply(1,11,struct.pack('<I',self.now)+bytes(7))
        self.assertEqual(self.a.poll(2,self.now,True),p.frame(bytes([35,2,69,1])))
        self.a.disconnected()
        self.assertIsNone(self.a.poll(3,self.now,True))

    def test_expiry(self):
        self.a.request(dict(action='set',when=self.target),self.now)
        self.assertIsNone(self.a.poll(4, self.now+301, True))
        with self.assertRaises(ValueError):
            self.a.request(dict(action='set',when=self.now),self.now)
