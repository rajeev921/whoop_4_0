"""Private background archive job. The recorder never waits for a network operation."""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import subprocess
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


def _phone(base, drive, key, after_checks=None, *, early_reserve=None):
    try:
        import pixel_drive
        if early_reserve is None:
            return pixel_drive.refresh(base, drive, key, after_checks=after_checks)
        return pixel_drive.refresh(base, drive, key, after_checks=after_checks,
                                   early_reserve=early_reserve)
    except Exception as exc:
        return type(exc).__name__


def _phone_first(root, depleted=False):
    """Give an interrupted phone inventory the first requests next window.

    The status file only affects ordering. It cannot grant a receipt.
    """
    try:
        last = json.loads((root/'status.json').read_bytes())
        phone = last.get('phone')
        if last.get('phoneFirst') and not last.get('ok'):
            return False  # Alternate under persistent quota pressure.
        return bool(depleted or last.get('phase') == 'phone' or
                    isinstance(phone, dict) and
                    (phone.get('unavailable') or phone.get('deferred')))
    except (OSError, ValueError, AttributeError):
        return depleted


@contextlib.contextmanager
def _awake():
    """Hold off system sleep for this process. -s applies on mains power only."""
    try:
        holder = subprocess.Popen(['/usr/bin/caffeinate', '-s', '-w', str(os.getpid())],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
    except OSError:
        holder = None
    try:
        yield
    finally:
        if holder is not None:
            holder.terminate()
            holder.wait()


def run(base, action='sync', destination=None):
    root = base/'Vault'
    vault.check(not root.is_symlink() and (root.stat().st_mode & 0o077) == 0)
    with (root/'job.lock').open('a') as lock, contextlib.ExitStack() as held, \
            drive_api.background_session(root, scheduled=action == 'sync') as drive:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        key = vault.recovery_key(root)
        if action in ('verify','restore'):
            drive.check()
            if action == 'verify':
                return vault.verify(base, drive, key)
            return vault.restore(base, drive, key, destination)
        vault.check(action == 'sync')
        held.enter_context(_awake())

        def heavy():
            # A few short waits are normal on a shared client quota.
            return getattr(drive, 'quota_seconds', 0) > 180

        def publish(**values):
            status(root, phoneFirst=first, quotaWaits=getattr(drive, 'quota_waits', 0),
                   quotaSeconds=round(getattr(drive, 'quota_seconds', 0)), **values)

        import pixel_drive
        depleted = pixel_drive.needs_reserve(base)
        first = _phone_first(root, depleted)
        # Leave capacity for both inventories and restore checks when Drive
        # is limiting requests. This bounds work, never the verification.
        try:
            prior = json.loads((root/'status.json').read_text())
            pressure = bool(prior.get('quotaSeconds', 0) > 180
                            or prior.get('error') == 'DriveRateLimit'
                            or (isinstance(prior.get('phone'), dict)
                                and prior['phone'].get('refillThrottled')))
        except (OSError, ValueError, TypeError, AttributeError):
            pressure = False
        publish(ok=False, pending=True, phase='binding')
        try:
            drive.check()
        except Exception as exc:
            publish(ok=False, error=type(exc).__name__)
            raise
        after_checks = []

        def reconcile():
            publish(ok=False, pending=True, phase='phone')
            # A grant POST can spend the entire wait budget even when both
            # archives can be read. Under pressure reserve one link only on
            # the phone's turn. The rest always follow the restore checks.
            limited = pressure or heavy()
            return _phone(base, drive, key, after_checks,
                          early_reserve=int(first) if limited else None)

        # A quota-exhausted transport cannot do more work. On the next
        # independent run import first so the Mac snapshot covers those rows.
        phone = reconcile() if first else None
        publish(ok=False, pending=True, phase='mac')
        # A second PUT can exhaust the entire job budget after a successful
        # first readback. Finish both inventories before attempting more on
        # the next pass. Normal capacity returns after a clean window.
        pressure = pressure or heavy()
        max_new = 1 if pressure else 2 if depleted else 8
        try:
            stats = vault.cycle(base, drive, key, reclaim=False, max_new=max_new)
        except Exception as exc:
            # Preserve the phone result even if the Mac readback failed.
            # Never repeat an inventory or publish a cleanup receipt here.
            failed = dict(ok=False, error=type(exc).__name__, cleanup=dict(paused=True))
            if first:
                failed['phone'] = phone
            elif isinstance(exc, drive_api.DriveError):
                failed['phone'] = _phone(base, drive, key)
            publish(**failed)
            raise
        # Mac uploads and local sync can proceed independently. Publish
        # permission to prune only after the phone archive is reconciled too.
        checked = int(time.time())
        stats['phone'] = phone if first else reconcile()
        stats['checked'] = checked
        phone = stats['phone']
        ready = isinstance(phone, dict) and not any(
            phone.get(field) for field in ('invalid', 'deferred', 'unavailable'))
        if ready:
            publish(ok=False, pending=True, phase='cleanup')
            limited = max_new < 8 or heavy()
            try:
                # When both clients have their own upload queue, leave the
                # throttled pass capacity for newly arriving phone readbacks.
                segments = 1 if phone.get('independent') else 2
                result = (vault.cleanup(base, drive, key, max_segments=segments) if limited
                          else vault.cleanup(base, drive, key))
            except Exception as exc:
                publish(ok=False, error=type(exc).__name__, **stats)
                raise
            for name in ('raw', 'summarized', 'auxiliary'):
                stats[name] = result[name]
            stats['cleanup'] = result
        else:
            stats['cleanup'] = dict(paused=True)
        # No provisioning burst before the last required archive read.
        # Defer optional rate-limited grants to the next scheduled pass.
        if after_checks:
            drive.finish_checks()
            for refill in after_checks:
                refill()
        stats['ok'] = ready and not phone.get('unavailable')
        publish(**stats)
        return stats


def after_move(base):
    """Phone files that still reached a Drive folder the backup has left."""
    try:
        import drive_move
        return drive_move.follow_up(base)
    except Exception as exc:
        return type(exc).__name__  # The backup itself is complete.


if __name__ == '__main__':
    os.umask(0o077)
    args = sys.argv[1:] or ['sync']
    if args not in (['sync'], ['verify']) and not (len(args) == 2 and args[0] == 'restore'):
        raise SystemExit('Use sync, verify or restore NEW_PATH')
    try:
        print(json.dumps(run(BASE, *args)))
        if args == ['sync'] and (moved := after_move(BASE)):
            print(json.dumps(dict(late=moved)))
    except BlockingIOError:
        raise SystemExit('Backup already running')
    except Exception as error:
        raise SystemExit('Backup incomplete · '+type(error).__name__)
