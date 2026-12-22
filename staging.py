"""Experimental four-class sleep staging from a wrist pulse sequence.

Derived from Walch (2019), PhysioNet sleep-accel 1.0.0, ODC-By.
See COACH.md for the training population and limitations.
"""
import json
import math
import statistics as stats
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

LABELS = ('Awake', 'Light', 'Deep', 'REM')

# Literature-grounded 30-second AASM sleep-stage transition probabilities
# (Awake, Light, Deep, REM), tempered in log-space for 64-tree RF emissions.
_TRANSITION = (
    (0.86, 0.13, 0.002, 0.008),
    (0.015, 0.915, 0.04, 0.03),
    (0.004, 0.055, 0.94, 0.001),
    (0.012, 0.057, 0.001, 0.93),
)
_INIT_LOG = tuple(math.log(p) for p in (0.45, 0.45, 0.08, 0.02))
_GAMMA = 0.55


# Feature windows and Viterbi state must use the same observation boundary.
# Each step is 30 s. Adjacent scored epochs over five minutes apart start a run.
_MAX_GAP = 10


def _build_log_transitions(max_gap=_MAX_GAP):
    def matmul(a, b):
        return tuple(
            tuple(sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4))
            for i in range(4)
        )

    powers = [None]
    cur = _TRANSITION
    for _ in range(max_gap):
        powers.append(tuple(
            tuple(_GAMMA * math.log(max(1e-12, p)) for p in row)
            for row in cur
        ))
        cur = matmul(cur, _TRANSITION)
    return tuple(powers)


_LOG_T_POW = _build_log_transitions(_MAX_GAP)


def _median(sorted_vals):
    n = len(sorted_vals)
    mid = n >> 1
    if n & 1:
        return sorted_vals[mid]
    return (sorted_vals[mid - 1] + sorted_vals[mid]) * 0.5


def features(start, end, rows):
    """Keep the original whole-night coverage gate and 30 s epoch grid."""
    grouped = defaultdict(list)
    for t, hr in rows:
        if start <= t < end and 30 <= hr <= 220:
            grouped[int((t - start) // 5)].append(hr)
    if len(grouped) < 360:
        return
    total_bins = int((end - start) // 5) + 1
    arr = [None] * total_bins
    for k, v in grouped.items():
        arr[k] = v[0] if len(v) == 1 else _median(sorted(v))

    # Determine eligible epochs *before* estimating any pulse statistics.
    # Retain the original minimum of four 5 s samples and 25 in the local
    # seven-epoch window. Sparse samples cannot tie separate runs together.
    counts = [sum(x is not None for x in arr[i:i + 6]) for i in range(0, total_bins, 6)]
    run = []
    for epoch in range(int((end - start) // 30)):
        if counts[epoch] < 4 or sum(counts[max(0, epoch - 3):epoch + 4]) < 25:
            continue
        if run and epoch - run[-1] > _MAX_GAP:
            yield from _run_features(arr, run)
            run = []
        run.append(epoch)
    if run:
        yield from _run_features(arr, run)


def _run_features(bins, epochs):
    """Normalize each run locally. Keep only the context used for eligibility."""
    first = max(0, epochs[0] - 3) * 6
    arr = bins[first:(epochs[-1] + 4) * 6]
    total_bins = len(arr)
    all_vals = sorted(x for x in arr if x is not None)
    baseline = _median(all_vals)
    devs = sorted(abs(x - baseline) for x in all_vals)
    spread = max(3, _median(devs))
    adj = [None] * total_bins
    for i in range(1, total_bins):
        a, b = arr[i - 1], arr[i]
        if a is not None and b is not None:
            adj[i] = abs(b - a)
    for epoch in epochs:
        center = epoch * 6 - first
        vector = [baseline, spread, epoch / 120]
        for radius in (0, 3, 10, 20):
            lo = max(0, center - radius * 6)
            hi = min(total_bins, center + radius * 6 + 6)
            a = [arr[i] for i in range(lo, hi) if arr[i] is not None]
            sa = sorted(a)
            mid = _median(sa)
            mad_vals = sorted(abs(x - mid) for x in sa)
            diff_sum = 0.0
            diff_cnt = 0
            diff_max = 0.0
            for i in range(lo, hi):
                d = adj[i]
                if d is not None:
                    diff_sum += d
                    diff_cnt += 1
                    if d > diff_max:
                        diff_max = d
            vector.extend([(mid - baseline) / spread, sa[-1] - sa[0],
                           _median(mad_vals),
                           diff_sum / (diff_cnt or 1), diff_max,
                           (a[-1] - a[0]) / spread])
        yield epoch, vector


@lru_cache(maxsize=1)
def forest():
    return json.loads(Path(__file__).with_name('stages.json').read_text())['trees']


def predict_proba(trees, vector):
    scores = [0.0]*4
    for tree in trees:
        node = tree[0]
        while node[0] >= 0:
            feature, threshold, left, right = node
            node = tree[left if vector[feature] <= threshold else right]
        for k, value in enumerate(node[1:]):
            scores[k] += value
    inv = 1.0 / len(trees)
    return [v * inv for v in scores]


def predict(trees, vector):
    probs = predict_proba(trees, vector)
    best = max(range(4), key=probs.__getitem__)
    return best, probs[best]


def _motion_index(start, motion):
    """Map 30-second motion observations onto 30-second staging epoch indices."""
    if not motion:
        return {}
    by_epoch = {}
    for item in motion:
        t30, mv30, mf30, n_mv = item[0], item[1], item[2], item[3]
        wp90 = item[4] if len(item) > 4 else None
        wfrac = item[5] if len(item) > 5 else None
        if mv30 is None or mf30 is None or n_mv < 12:
            # coach.block supplies rotation statistics only after 12 readings.
            # They remain valid even if no two acceleration samples are adjacent.
            if wp90 is None or wfrac is None:
                continue
            mv30, mf30, n_mv = None, None, 0
        # Match exact epoch when aligned on 30 s grid, or nearest overlapping epoch.
        ep = int(math.floor((t30 - start + 15) / 30))
        if ep < 0:
            continue
        prev = by_epoch.get(ep)
        if prev is None or n_mv > prev[2]:
            by_epoch[ep] = (mv30, mf30, n_mv, wp90, wfrac)
    return by_epoch


def _heavy(mot):
    if mot is None:
        return False
    mv, mf, count = mot[:3]
    rotation, active = mot[3:5] if len(mot) >= 5 else (None, None)
    return ((count >= 12 and mv is not None and mf is not None and (mv > 35 or mf > .50))
            or (rotation is not None and active is not None and rotation > 15 and active > .30))


def has_heavy_motion(motion):
    """Keep conflicted 30-second epochs out of five-minute vital estimates."""
    return any(_heavy(item[1:]) for item in motion or ())


def _emission_log(probs, mot):
    emit = [math.log(max(1e-6, p)) for p in probs]
    if mot is None:
        return emit
    mv30, mf30, _, wp90, wfrac = mot
    # Bayesian actigraphy weighting: leaves Light/Deep/REM odds untouched when still,
    # reduces marginal motionless Awake false positives without erasing strong HR wake,
    # and elevates Awake during genuine wrist movement.
    accel = mv30 is not None and mf30 is not None
    gyro = wp90 is not None and wfrac is not None
    if _heavy(mot):
        emit[0] += math.log(28.0)
        emit[2] += math.log(0.35)
        emit[3] += math.log(0.50)
    elif ((accel and (mv30 > 20.0 or mf30 > 0.30))
          or (gyro and wp90 > 10.0 and wfrac > 0.20)):
        emit[0] += math.log(12.0)
        emit[2] += math.log(0.50)
    elif accel and mv30 <= 5.0 and mf30 <= 0.05 and (wp90 is None or wp90 <= 3.5):
        # Gentle motionless weighting suppresses marginal RF noise (~0.40-0.48)
        # while preserving clear motionless wakefulness (e.g. P(Awake) >= 0.55-0.68).
        emit[0] += math.log(0.65)
    return emit


def _viterbi_chunk(epochs, emissions):
    dp = [[_INIT_LOG[k] + emissions[0][k] for k in range(4)]]
    back = []
    for idx in range(1, len(epochs)):
        gap = max(1, epochs[idx] - epochs[idx - 1])
        trans = _LOG_T_POW[gap]
        prev_dp = dp[-1]
        cur_dp = [0.0] * 4
        cur_bp = [0] * 4
        em = emissions[idx]
        for j in range(4):
            best_val = prev_dp[0] + trans[0][j]
            best_i = 0
            for i_st in range(1, 4):
                val = prev_dp[i_st] + trans[i_st][j]
                if val > best_val:
                    best_val = val
                    best_i = i_st
            cur_dp[j] = best_val + em[j]
            cur_bp[j] = best_i
        dp.append(cur_dp)
        back.append(cur_bp)
    states = [0] * len(epochs)
    states[-1] = max(range(4), key=dp[-1].__getitem__)
    for idx in range(len(epochs) - 2, -1, -1):
        states[idx] = back[idx][states[idx + 1]]
    return states


def classify(start, end, rows, motion=None):
    trees = forest()
    epochs = []
    emissions = []
    mot_map = _motion_index(start, motion)
    for i, vector in features(start, end, rows):
        probs = predict_proba(trees, vector)
        epochs.append(i)
        emissions.append(_emission_log(probs, mot_map.get(i)))
    if not epochs:
        return []
    # Decode each segment separated by a >5-minute HR outage independently so
    # pre-outage stages have zero influence on post-outage classifications.
    states = []
    seg_start = 0
    for idx in range(1, len(epochs)):
        if epochs[idx] - epochs[idx - 1] > _MAX_GAP:
            states.extend(_viterbi_chunk(epochs[seg_start:idx], emissions[seg_start:idx]))
            seg_start = idx
    states.extend(_viterbi_chunk(epochs[seg_start:], emissions[seg_start:]))
    # Resolve contradictions locally. Changing transition weights would
    # relabel quiet neighbours too. A single wrist turn does not prove a
    # wake-up, so leave a gap rather than assigning sleep or a wake spike.
    active = {i for i in epochs if _heavy(mot_map.get(i))}
    awake = {i for i, stage in zip(epochs, states) if stage == 0}
    segments = []
    for i, stage in zip(epochs, states):
        if stage != 0 and i in active:
            if not (i-1 in awake or i+1 in awake or i-1 in active or i+1 in active):
                continue
            stage = 0
        t = start + i*30
        label = LABELS[stage]
        if segments and segments[-1][2] == label and segments[-1][1] == t:
            segments[-1][1] += 30
        else:
            segments.append([t, t+30, label])
    return segments
