"""Read the paired Pixel's private aggregate. No device or network operations."""
import json
import math
from pathlib import Path
import time


def view(root, now):
    """Local dashboard projection. Never return pairing metadata or raw counters."""
    def private(name):
        path = root / name
        if path.is_symlink() or path.stat().st_mode & 0o077 or path.stat().st_size > 65536:
            raise ValueError('Unsafe summary file')
        return json.loads(path.read_bytes())

    grant = private('power-consent.json')
    data = private('pixel-power.json')
    current = private('night-comparison.json')
    since = math.ceil(float((root.parent / 'collection-start').read_text()) * 1000)
    if (grant != data['scope'] or grant['paired'] != (root / 'paired.sha256').stat().st_mtime_ns
            or grant['since'] != since or any(current.get(k) != grant[k]
                                             for k in ('paired', 'since', 'sourceKey'))
            or current.get('build') != data['build']):
        raise ValueError('Different pairing, build or collection')
    age = int(now - data['received'])
    if age < -120:
        raise ValueError('Clock mismatch')
    names = ('end', 'durationMs', 'points', 'percentPerHour', 'mahPerHour',
             'group', 'state', 'reason', 'sync')
    intervals = [{k: row[k] for k in names} for row in data.get('intervals', [])[:7]]
    clean = {k: {field: data[k][field] for field in (
        'locks', 'durationMs', 'chargeLocks', 'percentPerHour', 'mahPerHour')}
             for k in ('regularSync', 'noSync')}
    return dict(intervals=intervals, age=max(0, age), **clean,
                **{k: data[k] for k in ('build', 'received', 'excluded', 'elapsedMs',
                   'disconnects', 'timeouts', 'armed', 'trials', 'recovered', 'failed')})


def report(root, now):
    data = view(root, now)
    age = data['age']
    text = [f"Pixel build {data['build']} · {'last saved' if age > 150 else 'recent'} · "
            f"{max(age, 0)} s ago"]
    reasons = ('', 'under 1 h', 'recording restarted or stopped', 'low sensor coverage',
               'sensor gap or write error', 'sync interrupted', 'earlier version',
               'mixed sync', 'in progress or interrupted')
    for row in data['intervals']:
        start = row['end'] - row['durationMs']/1000
        parts = [time.strftime('%b %d %H:%M', time.localtime(start)) + '–' +
                 time.strftime('%b %d %H:%M', time.localtime(row['end'])),
                 f"{row['durationMs']/3600000:.2f} h", f"{row['points']} pp lost"]
        parts.append(f"{row['percentPerHour']:.2f}%/h" if row['points'] else 'unchanged % gauge')
        rate = row['mahPerHour']
        if rate is not None:
            parts.append(f'{rate:.1f} mAh/h' if rate else 'unchanged charge counter')
        if row['sync']:
            parts.append(('', 'regular Mac sync', 'no Mac sync', 'mixed Mac sync')[row['sync']])
        if row['group'] not in (1, 2):
            parts.append('measurement only · ' + (reasons[row['reason']] or 'legacy summary'))
        text.append(' · '.join(parts))
    text.append('Controlled comparison · completed locks of at least one hour')
    for key, name in (('regularSync', 'Regular Mac sync'), ('noSync', 'No Mac sync')):
        group = data[key]
        if not group['locks']:
            text.append(name + ' · no qualifying locks')
            continue
        parts = [name, f"{group['locks']} locks", f"{group['durationMs']/3600000:.2f} h"]
        for field, unit in (('percentPerHour', '%/h'), ('mahPerHour', ' mAh/h')):
            rate = group[field]
            if rate is not None:
                parts.append(f'{rate:.2f}{unit}' if rate else 'unchanged ' + unit.strip() + ' gauge')
        if group['chargeLocks'] != group['locks']:
            parts.append(f"charge counter available in {group['chargeLocks']} locks")
        text.append(' · '.join(parts))
    text.append(f"Excluded intervals {data['excluded']} · no sync does not establish Mac power state")
    text.append(f"Since app start ({data['elapsedMs']/3600000:.2f} h) · "
                f"disconnects {data['disconnects']} · timeouts {data['timeouts']} · "
                f"eligible {data['armed']} · attempted {data['trials']} · "
                f"restored {data['recovered']} · failed {data['failed']}")
    return '\n'.join(text)


if __name__ == '__main__':
    try:
        print(report(Path.home()/'Library/Application Support/Strap Lab/Phone', time.time()))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise SystemExit('Waiting for a valid power summary from the opted-in, paired Pixel.')
