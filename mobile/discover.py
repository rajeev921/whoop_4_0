"""Resolve the one per-installation Pixel announcement on macOS Wi-Fi.

Bonjour is only an address hint. The connection must still authenticate the
phone and the Mac before disclosing anything from the archive.
"""
import ctypes as c
from functools import lru_cache
import ipaddress
import math
import re
import select
import socket
import subprocess
import time

if __package__:
    from . import bridge
else:
    import bridge


PORT = 28445
SERVICE = b'_straplab._tcp'
DOMAIN = b'local.'
ADD = 0x02  # kDNSServiceFlagsAdd
TYPE_A = CLASS_IN = 1

# Public ABI from dns_sd.h. Each operation owns a separate DNSServiceRef.
_ref = c.c_void_p
_word = c.c_uint16
_uint = c.c_uint32
_err = c.c_int32
_name = c.c_char_p
_resolve_cb = c.CFUNCTYPE(None, _ref, _uint, _uint, _err, _name, _name,
                          _word, _word, c.c_void_p, c.c_void_p)
_address_cb = c.CFUNCTYPE(None, _ref, _uint, _uint, _err, _name,
                          _word, _word, _word, c.c_void_p, _uint, c.c_void_p)


@lru_cache(maxsize=1)
def _library():
    lib = c.CDLL('/usr/lib/libSystem.B.dylib')
    prefix = [c.POINTER(_ref), _uint, _uint, _name]
    lib.DNSServiceResolve.argtypes = prefix + [_name, _name, _resolve_cb, c.c_void_p]
    lib.DNSServiceResolve.restype = _err
    lib.DNSServiceQueryRecord.argtypes = prefix + [_word, _word, _address_cb, c.c_void_p]
    lib.DNSServiceQueryRecord.restype = _err
    lib.DNSServiceRefSockFD.argtypes = [_ref]
    lib.DNSServiceRefSockFD.restype = c.c_int
    lib.DNSServiceProcessResult.argtypes = [_ref]
    lib.DNSServiceProcessResult.restype = _err
    lib.DNSServiceRefDeallocate.argtypes = [_ref]
    lib.DNSServiceRefDeallocate.restype = None
    return lib


def _wait(lib, deadline, answers, operation, *args):
    # Keep the callback in args alive until its operation is deallocated.
    ref = _ref()
    if time.monotonic() >= deadline or operation(c.byref(ref), 0, *args, None):
        return None
    try:
        fd = lib.DNSServiceRefSockFD(ref)
        while fd >= 0 and not answers:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                return None
            if lib.DNSServiceProcessResult(ref):
                return None
        return answers[0] if answers else None
    finally:
        lib.DNSServiceRefDeallocate(ref)


def _lookup(lib, name, index, config, deadline):
    instance = name.encode('ascii')
    expected = b'.'.join((instance, SERVICE, DOMAIN)).lower()
    me, subnet = config
    hosts = []
    addresses = []

    @_resolve_cb
    def resolved(ref, flags, interface, error, full, target, port, size, txt, ctx):
        if (error or interface != index or not full or full.lower() != expected
                or socket.ntohs(port) != PORT or not target
                or not re.fullmatch(rb'[A-Za-z0-9_-]{1,63}[.]local[.]', target, re.I)):
            hosts.append(None)
        else:
            hosts.append(target)

    target = _wait(lib, deadline, hosts, lib.DNSServiceResolve,
                   index, instance, SERVICE, DOMAIN, resolved)
    if not target:
        return None

    @_address_cb
    def address(ref, flags, interface, error, host, kind, cls, size, data, ttl, ctx):
        if error:
            addresses.append(None)
            return
        if (interface != index or not flags & ADD or not host
                or host.lower() != target.lower() or kind != TYPE_A or cls != CLASS_IN
                or size != 4 or not data or not ttl):
            return
        ip = ipaddress.IPv4Address(c.string_at(data, 4))
        if (ip in subnet and str(ip) != me
                and ip not in (subnet.network_address, subnet.broadcast_address)):
            addresses.append(str(ip))

    return _wait(lib, deadline, addresses, lib.DNSServiceQueryRecord,
                 index, target, TYPE_A, CLASS_IN, address)


def discover(name: str, timeout: float = 6.0, *, config=None) -> str | None:
    """Return a same-subnet IPv4 address or None, sharing one lookup deadline."""
    if (not isinstance(name, str) or not re.fullmatch(r'StrapLab-[0-9a-f]{16}', name)
            or not math.isfinite(timeout) or timeout <= 0):
        return None
    deadline = time.monotonic() + timeout
    try:
        index = socket.if_nametoindex('en0')
        if config is None:
            config = bridge.interface()
        if not index or not config:
            return None
        return _lookup(_library(), name, index, config, deadline)
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        # No mDNS service, interface, permission or usable record.
        return None
