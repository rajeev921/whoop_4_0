import unittest

import coach


def day(seconds=0, asleep=None, active=None, rhr=None):
    return dict(training=dict(observed=seconds, zones=[0, seconds, 0, 0, 0, 0], minutes=0),
                sleep=dict(complete=asleep is not None, asleep=asleep,
                           stages=[[0, 60, 'Light']] if asleep else []),
                activity=dict(activeMin=active), rhr=rhr, steps=None, lean=None, vo2=None)


class WeekProgress(unittest.TestCase):
    def test_preview_includes_today_and_omits_incomplete_sleep(self):
        days = [day(86400, 600, 500, 60)] + [day() for _ in range(5)]
        days.append(day(3600, 400, 0, 58))
        days.append(day(300, 30, None, 62))
        days[-1]['sleep']['complete'] = False
        self.assertEqual(coach.week_progress(days), dict(
            pulseSeconds=3900, pulseDays=2, activeMin=0, motionDays=1,
            asleep=400, nights=1, rhr=60, rhrDays=2))
        empty = coach.week_progress([day()])
        self.assertEqual(empty['pulseDays'], 0)
        self.assertIsNone(empty['activeMin'])
        self.assertIsNone(empty['asleep'])

    def test_partial_week_counts_preserve_comparison_minimums(self):
        days = [day() for _ in range(10)] + [day(8 * 3600, 420, 60, 62) for _ in range(4)]
        days[-1]['sleep']['stages'] = [[0, 60, 'Awake']]
        days[-5] = day(8 * 3600 - 1)
        report = {r['name']: r for r in coach.weekly(days)}
        self.assertEqual(len(report), 9)
        for name, count, needed in [('Sleep onset spread', 3, 4), ('Zones 1–3', 4, 5),
                                    ('Steps', 0, 4), ('Strength sessions', 0, 1)]:
            row = report[name]
            self.assertEqual((row['currentCount'], row['required']), (count, needed))
            self.assertIsNone(row['current'])
        self.assertEqual(report['Time asleep']['current'], 420)
        self.assertEqual(report['Resting pulse']['current'], 62)
        self.assertTrue(all(r['previous'] is None for r in report.values()))
        days[-5] = day(8 * 3600)
        days[-1].update(vo2=40, lean=70)
        days[-1]['training']['minutes'] = 35
        for d in days[-4:]:
            d['steps'] = 0
        report = {r['name']: r for r in coach.weekly(days + [day() for _ in range(7)])}
        self.assertEqual(report['Zones 1–3']['previous'], 2400)
        self.assertEqual(report['Zones 4–5']['previous'], 0)
        self.assertEqual(report['Steps']['previous'], 0)
        self.assertEqual(report['Strength sessions']['previous'], 35)
        self.assertEqual(report['VO₂ max']['previous'], 40)
        self.assertEqual(report['Lean mass']['previous'], 70)
