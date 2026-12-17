"""Use the real sleep forest to check data isolation across recording outages."""
import math
import unittest

import coach
import staging


class StageGaps(unittest.TestCase):
    def test_pulse_before_one_hour_outage_cannot_change_later_stages(self):
        after = [(t, 62 + round(7 * math.sin(t / 60))) for t in range(6000, 7800, 5)]
        results = []
        for pulse in (55, 72):
            before = [(t, pulse + round(2 * math.cos(t / 60))) for t in range(0, 2400, 5)]
            stages = staging.classify(0, 7800, before + after)
            self.assertTrue(all(b <= 2400 or a >= 6000 for a, b, _ in stages))
            results.append([s for s in stages if s[0] >= 6000])
        self.assertTrue(results[0])
        self.assertEqual(results[0], results[1])

    def test_feature_windows_and_epoch_grid_are_isolated_in_both_directions(self):
        # Six minutes exceeds the decoder cutoff but is shorter than the
        # largest feature window. The outage is off the 30-second grid.
        start = 173.5
        end = start + 4490
        left = [(start + t, 60 + t % 7) for t in range(0, 2105, 5)]
        right = [(start + t, 65 + t % 9) for t in range(2465, 4490, 5)]
        expected = list(staging.features(start, end, left + right))
        self.assertTrue(expected)
        self.assertEqual(expected, list(staging.features(start, end, left)) +
                         list(staging.features(start, end, right)))
        for epoch, vector in expected:
            self.assertEqual(vector[2], epoch / 120)
            self.assertLessEqual((epoch + 1) * 30 + start, end)

    def test_sparse_bins_cannot_connect_two_scored_runs(self):
        # One pulse sample per epoch cannot be staged, even if the heart
        # rate series never has a single long gap between individual samples.
        middle = [(t, 70) for t in range(1800, 2700, 30)]
        after = [(t, 64) for t in range(2700, 4500, 5)]
        post = []
        for pulse in (50, 90):
            before = [(t, pulse) for t in range(0, 1800, 5)]
            features = list(staging.features(0, 4500, before + middle + after))
            self.assertFalse(any(60 <= idx < 90 for idx, _ in features))
            post.append([(idx, vec) for idx, vec in features if idx >= 90])
        self.assertTrue(post[0])
        self.assertEqual(post[0], post[1])

    def test_night_threshold_and_short_recording_fragments(self):
        before = [(t, 60) for t in range(0, 1200, 5)]
        after = [(t, 65) for t in range(4800, 5400, 5)]
        self.assertEqual(staging.classify(0, 5400, before + after[:-1]), [])
        stages = staging.classify(0, 5400, before + after)
        self.assertTrue(any(b <= 1200 for _, b, _ in stages))
        self.assertTrue(any(a >= 4800 for a, _, _ in stages))
        self.assertTrue(all(b <= 1200 or a >= 4800 for a, b, _ in stages))

    def test_gyro_coverage_does_not_require_consecutive_acceleration_pairs(self):
        def slot(speed, interval):
            frames = [(t, 'motion', dict(hr=60, ax=0, ay=0, az=1, w_rms=speed))
                      for t in range(0, 300, interval)]
            block = coach.block(0, frames)
            self.assertEqual(block['movementSeconds'], 0)
            return staging._motion_index(0, block['motion30'])

        probs = [0.2, 0.6, 0.1, 0.1]
        neutral = staging._emission_log(probs, None)
        strong = slot(40, 2)
        self.assertEqual(len(strong), 10)
        self.assertGreater(staging._emission_log(probs, strong[0])[0], neutral[0])
        # No rotation alone cannot establish a quiet wrist.
        self.assertEqual(staging._emission_log(probs, slot(1, 2).get(0)), neutral)
        self.assertFalse(slot(40, 3))
