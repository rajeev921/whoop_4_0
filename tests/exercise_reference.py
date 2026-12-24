"""The phone's movement recogniser, computed a second way with made-up frames.

`python3 tests/exercise_reference.py write` renews tests/exercise_vectors.json,
which ExerciseModelTest.java must reproduce. The weights have one home, the
Java file. Everything else here is written independently of it.
"""
import json
import math
import random
import re
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JAVA = ROOT / 'mobile/android/src/local/straplab/phone/ExerciseModel.java'
VECTORS = Path(__file__).with_name('exercise_vectors.json')
KINDS = 'swrdgmo'


def weights():
    table = JAVA.read_text().split('WEIGHTS = {', 1)[1].split('};', 1)[0]
    rows = [[float(v) for v in row.split(',')] for row in re.findall(r'\{([^{}]+)\}', table)]
    assert len(rows) == 17 and all(len(r) == 7 for r in rows)
    return rows


def frame(samples):
    """A 1928-byte motion frame from 100 (x, y, z) counts."""
    raw = bytearray(1928)
    raw[4], raw[5] = 43, 10
    for axis, offset in enumerate((89, 289, 489)):
        struct.pack_into('<100h', raw, offset, *(s[axis] for s in samples))
    return bytes(raw)


def window(frames):
    """(features, steps or strides a second) of five frames."""
    axes = [[v / 4096 for raw in frames for v in struct.unpack_from('<100h', raw, o)] for o in (89, 289, 489)]
    size = [math.sqrt(x * x + y * y + z * z) for x, y, z in zip(*axes)]
    groups = [size[i:i + 4] for i in range(0, 500, 4)]
    block = [math.fsum(g) / 4 for g in groups]
    fine = math.sqrt(math.fsum((v - m) ** 2 for g, m in zip(groups, block) for v in g) / 500)
    middle = math.fsum(block) / 125
    s = [b - middle for b in block]
    power = math.fsum(v * v for v in s) / 125
    rms = math.sqrt(power)
    step = [b - a for a, b in zip(s, s[1:])]
    drift = math.fsum(step) / 124
    jerk = math.sqrt(math.fsum((d - drift) ** 2 for d in step) / 124) / (rms + .01)
    like = {k: math.fsum(a * b for a, b in zip(s, s[k:])) / (125 - k) / (power + 1e-9) for k in range(7, 40)}
    tops = [k for k in range(8, 39) if like[k] >= like[k - 1] and like[k] > like[k + 1]]
    best = max(tops, key=lambda k: like[k], default=None)
    if best and like[best] > 0:
        best = next(k for k in tops if like[k] >= .8 * like[best])
    rhythm = max(0, like[best]) if best else 0
    rate = 26 / (best or 7)
    exact = 0
    if best and rhythm >= .4:
        a, b, c = like[best - 1], like[best], like[best + 1]
        exact = 26 / (best + ((a - c) / (2 * (a - 2 * b + c)) if a - 2 * b + c < 0 else 0))
    sway = 0
    for axis in axes:
        parts = [math.fsum(axis[i:i + 25]) / 25 for i in range(0, 500, 25)]
        m = math.fsum(parts) / 20
        sway += math.fsum((p - m) ** 2 for p in parts) / 20
    a, b, c = math.log(rms + .01), math.log(fine + .005), math.log(math.sqrt(sway) + .01)
    return [a, rhythm, 2 * rate if rate < 1.4 else rate, jerk * min(1, rms / .05), b, c, b - a, c - a], exact


def score(z, table):
    row = [1, *z, *(v * v for v in z)]
    logit = [math.fsum(v * r[k] for v, r in zip(row, table)) for k in range(7)]
    top = max(logit)
    p = [math.exp(v - top) for v in logit]
    return [v / sum(p) for v in p]


def median(v):
    v = sorted(v)
    return (v[(len(v) - 1) // 2] + v[len(v) // 2]) / 2


def minute(windows, table):
    """[kind, steps a minute, strength windows] of one minute's windows."""
    marks = [(score(z, table), exact) for z, exact in windows]
    kind = max(range(7), key=lambda k: math.fsum(math.log(p[k] + .001) for p, _ in marks))
    pace = [2 * e if e < (1.9 if kind == 2 else 1.2) else e for _, e in marks if e > 0]
    steps = math.floor(60 * median(pace) + .5) if kind in (1, 2) and pace else 0
    return [kind, steps, sum(max(range(7), key=lambda k: p[k]) == 4 for p, _ in marks)]


def made_up(seed, rate, bounce, stride, shake, tilt, frames=30):
    """Frames of a wrist that bounces at rate, swings at half of it and shakes."""
    rng = random.Random(seed)
    out = []
    for f in range(frames):
        rows = []
        for i in range(100):
            t = (f * 100 + i) / 104
            up = bounce * math.sin(2 * math.pi * rate * t) + bounce / 3 * math.sin(4 * math.pi * rate * t + 1)
            side = stride * math.sin(math.pi * rate * t) + tilt * math.sin(2 * math.pi * .11 * t)
            rows.append(tuple(max(-32768, min(32767, round(4096 * v + rng.gauss(0, 4096 * shake))))
                              for v in (side, .3 + side / 2, .95 + up)))
        out.append(rows)
    return out


CASES = [  # seed, rate, bounce, stride, shake, tilt
    (1, 1.0, 0, 0, .001, 0), (2, 1.7, .2, .12, .02, 0), (3, 1.55, .15, .08, .03, .05), (4, 2.7, 1.1, .7, .2, 0),
    (5, 2.9, .9, .5, .25, .1), (6, 9.0, .06, 0, .12, .02), (7, .4, .05, .5, .01, .4), (8, 2.05, .95, .3, .3, 0),
    (9, .7, .1, .2, .08, .5)]


def vectors():
    table, cases = weights(), []
    for case in CASES:
        frames = [frame(rows) for rows in made_up(*case)]
        windows = [window(frames[i:i + 5]) for i in range(0, 30, 5)]
        cases.append({'case': case, 'crc': __import__('zlib').crc32(b''.join(frames)),
                      'first': [round(v, 9) for v in (*windows[0][0], windows[0][1])],
                      'score': [round(v, 9) for v in score(windows[0][0], table)],
                      'minute': minute(windows, table)})
    return cases


if __name__ == '__main__' and sys.argv[1:] == ['write']:
    data = {'cases': vectors()}
    # The frames themselves, so that Java needs no second generator.
    import base64
    import zlib
    for c in data['cases']:
        raw = b''.join(struct.pack('<300h', *(rows[i][a] for a in range(3) for i in range(100)))
                       for rows in made_up(*c['case']))
        c['frames'] = base64.b64encode(zlib.compress(raw, 9)).decode()
    VECTORS.write_text(json.dumps(data, separators=(',', ':')) + '\n')
