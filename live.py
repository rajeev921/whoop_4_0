"""Small, bounded preview shared by the recorder and authenticated HTTP readers."""
from collections import deque
from threading import Condition
import time


class Feed:
    def __init__(self):
        self.changed = Condition()
        self.rows = deque(maxlen=128)
        self.seq = 0

    def publish(self, stamp, kind, values, wave):
        row = dict(t=stamp, kind=kind, values=values)
        if kind == 'motion' and wave and 'ax' in wave:
            row['wave'] = {key: wave[key] for key in ('ax', 'ay', 'az', 'wx', 'wy', 'wz')}
        elif kind == 'optical' and wave:
            row['wave'] = {key: wave[key] for key in ('ppg','A','B','C','D') if key in wave}
        with self.changed:
            self.seq += 1
            row['seq'] = self.seq
            self.rows.append(row)
            self.changed.notify_all()

    def read(self, after, timeout=8):
        if after < -1:
            raise ValueError('Invalid preview cursor')
        with self.changed:
            self.changed.wait_for(lambda: self.seq != after, timeout)
            reset = after < 0 or after > self.seq
            first = self.seq - len(self.rows)
            missed = 0 if reset else max(0, first - after)
            rows = [r for r in self.rows if reset or r['seq'] > after]
            return dict(seq=self.seq, rows=rows, missed=missed, now=time.time())
