"""The saved movement vectors still match the phone's weights."""
import base64
import json
import struct
import unittest
import zlib

import exercise_reference as reference


class Vectors(unittest.TestCase):
    def test_saved_results(self):
        table = reference.weights()
        cases = json.loads(reference.VECTORS.read_text())['cases']
        self.assertEqual(len(cases), len(reference.CASES))
        for c in cases:
            raw = zlib.decompress(base64.b64decode(c['frames']))
            frames = []
            for i in range(0, len(raw), 600):
                v = struct.unpack_from('<300h', raw, i)
                frames.append(reference.frame(list(zip(v[:100], v[100:200], v[200:]))))
            windows = [reference.window(frames[i:i + 5]) for i in range(0, len(frames), 5)]
            self.assertEqual(reference.minute(windows, table), c['minute'])
            for a, b in zip((*windows[0][0], windows[0][1]), c['first']):
                self.assertAlmostEqual(a, b, places=8)

    def test_every_kind_is_covered(self):
        cases = json.loads(reference.VECTORS.read_text())['cases']
        self.assertEqual({c['minute'][0] for c in cases}, set(range(7)))


if __name__ == '__main__':
    unittest.main()
