"""Private background archive job. The recorder never waits for a network operation."""
import fcntl
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import drive_api
import vault

BASE = Path.home()/'Library/Application Support/Strap Lab'
LABEL = 'local.straplab.vault'


def status(root, **values):
    staging = root/'status.new'
    values.setdefault('checked', int(time.time()))
    staging.write_text(json.dumps(values))
    staging.replace(root/'status.json')


def run(base, action='sync', destination=None):
    root = base/'Vault'
    vault.check(not root.is_symlink() and (root.stat().st_mode & 0o077) == 0)
    with (root/'job.lock').open('a') as lock, drive_api.background_session(root) as drive:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        key = vault.recovery_key(root)
        if action in ('verify','restore'):
            drive.check()
            if action == 'verify':
                return vault.verify(base, drive, key)
            return vault.restore(base, drive, key, destination)
        vault.check(action == 'sync')
        status(root, ok=False, pending=True)
        try:
            drive.check()
            stats = vault.cycle(base, drive, key, reclaim=False)
        except Exception as exc:
            status(root, ok=False, error=type(exc).__name__)
            raise
        # Mac uploads and local sync can proceed independently. Publish
        # permission to prune only after the phone archive is reconciled too.
        checked = int(time.time())
        try:
            import pixel_drive
            stats['phone'] = pixel_drive.refresh(base, drive, key)
        except Exception as exc:
            stats['phone'] = type(exc).__name__
        stats['checked'] = checked
        phone = stats['phone']
        ready = isinstance(phone, dict) and not any(
            phone.get(field) for field in ('invalid', 'deferred', 'unavailable'))
        if ready:
            try:
                result = vault.cleanup(base, drive, key)
            except Exception as exc:
                status(root, ok=False, error=type(exc).__name__, **stats)
                raise
            for name in ('raw', 'summarized', 'auxiliary'):
                stats[name] = result[name]
            stats['cleanup'] = result
        else:
            stats['cleanup'] = dict(paused=True)
        stats['ok'] = ready
        status(root, **stats)
        return stats


if __name__ == '__main__':
    os.umask(0o077)
    args = sys.argv[1:] or ['sync']
    if args not in (['sync'], ['verify']) and not (len(args) == 2 and args[0] == 'restore'):
        raise SystemExit('Use sync, verify or restore NEW_PATH')
    try:
        print(json.dumps(run(BASE, *args)))
    except BlockingIOError:
        raise SystemExit('Backup already running')
    except Exception as error:
        raise SystemExit('Backup incomplete · '+type(error).__name__)
