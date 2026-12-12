"""Experimental four-class sleep staging from a wrist pulse sequence.

Derived from Walch (2019), PhysioNet sleep-accel 1.0.0, ODC-By.
See COACH.md for the training population and limitations.
"""
import json
import statistics as stats
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

LABELS = ('Awake', 'Light', 'Deep', 'REM')


def features(start, end, rows):
    """Same 5 s resampling for study and local data. Withhold sparse epochs."""
    grouped = defaultdict(list)
    for t, hr in rows:
        if start <= t < end and 30 <= hr <= 220:
            grouped[int((t - start) // 5)].append(hr)
    values = {k: stats.median(v) for k, v in grouped.items()}
    if len(values) < 360:
        return
    baseline = stats.median(values.values())
    spread = max(3, stats.median(abs(x-baseline) for x in values.values()))
    for epoch in range(int((end-start)//30)):
        center = epoch*6
        if sum(i in values for i in range(center, center+6)) < 4:
            continue
        vector = [baseline, spread, epoch / 120]
        for radius in (0, 3, 10, 20):
            window = range(center - radius*6, center + radius*6 + 6)
            a = [values[i] for i in window if i in values]
            if radius == 3 and len(a) < 25:
                break
            mid = stats.median(a)
            diff = [abs(values[i]-values[i-1]) for i in window
                    if i in values and i-1 in values]
            vector.extend([(mid-baseline)/spread, max(a)-min(a),
                           stats.median(abs(x-mid) for x in a),
                           sum(diff)/max(len(diff), 1), max(diff, default=0),
                           (a[-1]-a[0])/spread])
        else:
            yield epoch, vector


@lru_cache(maxsize=1)
def forest():
    return json.loads(Path(__file__).with_name('stages.json').read_text())['trees']


def predict(trees, vector):
    scores = [0.0]*4
    for tree in trees:
        node = tree[0]
        while node[0] >= 0:
            feature, threshold, left, right = node
            node = tree[left if vector[feature] <= threshold else right]
        for k, value in enumerate(node[1:]):
            scores[k] += value
    return max(range(4), key=scores.__getitem__), max(scores)/len(trees)


def classify(start, end, rows):
    segments = []
    for i, vector in features(start, end, rows):
        stage, score = predict(forest(), vector)
        t = start + i*30
        label = LABELS[stage]
        if segments and segments[-1][2] == label and segments[-1][1] == t:
            segments[-1][1] += 30
        else:
            segments.append([t, t+30, label])
    return segments
