"""The time zone that decides where a day starts in reports made on this Mac."""
import os
from zoneinfo import ZoneInfo


def local_name():
    """IANA name of the system's zone, or UTC when the system names none."""
    name = os.environ.get('TZ', '').removeprefix(':')
    if not name:
        name = os.path.realpath('/etc/localtime').partition('/zoneinfo/')[2]
    try:
        ZoneInfo(name)
        return name
    except (ValueError, OSError, KeyError):  # a missing zone is a KeyError
        return 'UTC'


ZONE = ZoneInfo(local_name())
