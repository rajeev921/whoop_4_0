"""Synthetic DNS-SD events. Do not query or announce anything on the LAN."""
import ctypes
import ipaddress
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mobile import discover


NAME = 'StrapLab-0123456789abcdef'
CONFIG = ('192.168.10.2', ipaddress.ip_network('192.168.10.0/24'))


class Fixture:
    """Deliver resolve and A record replies via the real C callback types."""
    host = b'Pixel-10.local.'
    port = 28445
    address = '192.168.10.5'
    flags = 2
    index = 7
    ttl = 120
    releases = 0

    def DNSServiceResolve(self, ref, flags, index, instance, service, domain, cb, ctx):
        self.request = (index, instance, service, domain)
        name = b'.'.join((instance, service, domain))
        self.emit = lambda: cb(None, 0, self.index, 0, name, self.host,
                               socket.htons(self.port), 0, None, None)
        return 0

    def DNSServiceQueryRecord(self, ref, flags, index, host, kind, cls, cb, ctx):
        self.query = (index, host, kind, cls)
        data = ctypes.create_string_buffer(socket.inet_aton(self.address))
        self.emit = lambda: cb(None, self.flags, self.index, 0, host, kind, cls,
                               4, data, self.ttl, None)
        return 0

    def DNSServiceRefSockFD(self, ref):
        return 5

    def DNSServiceProcessResult(self, ref):
        self.emit()
        return 0

    def DNSServiceRefDeallocate(self, ref):
        self.releases += 1


class TestDiscovery(unittest.TestCase):
    def lookup(self, fixture):
        # A third select is a timeout after an irrelevant A-record event.
        with patch.object(discover, '_library', return_value=fixture), \
                patch.object(discover.bridge, 'interface', return_value=CONFIG), \
                patch.object(socket, 'if_nametoindex', return_value=7) as interface, \
                patch.object(discover.select, 'select',
                             side_effect=[([5], [], []), ([5], [], []), ([], [], [])]):
            result = discover.discover(NAME)
            interface.assert_called_once_with('en0')
            return result

    def test_only_requested_service(self):
        fixture = Fixture()
        self.assertEqual(self.lookup(fixture), fixture.address)
        self.assertEqual(fixture.request, (7, NAME.encode(), b'_straplab._tcp', b'local.'))
        self.assertEqual(fixture.query, (7, fixture.host, 1, 1))
        self.assertEqual(fixture.releases, 2)

    def test_reject_other_interface_port_or_host(self):
        for field, value in [('index', 3), ('port', 443), ('host', b'external.example.'),
                             ('host', b'notlocal.'), ('host', b'a.b.local.')]:
            with self.subTest(field=field, value=value):
                fixture = Fixture()
                setattr(fixture, field, value)
                self.assertIsNone(self.lookup(fixture))
                self.assertEqual(fixture.releases, 1)

    def test_reject_bad_endpoints_and_removals(self):
        for field, value in [('address', '127.0.0.1'), ('address', '192.168.11.5'),
                             ('address', '192.168.10.255'), ('address', '192.168.10.0'),
                             ('address', CONFIG[0]), ('flags', 0), ('ttl', 0)]:
            with self.subTest(field=field, value=value):
                fixture = Fixture()
                setattr(fixture, field, value)
                self.assertIsNone(self.lookup(fixture))
                self.assertEqual(fixture.releases, 2)

    def test_no_query_for_invalid_name_or_timeout(self):
        with patch.object(socket, 'if_nametoindex') as interface:
            for name in ('', 'StrapLab-123', NAME + '.', NAME.upper(), 'other'):
                self.assertIsNone(discover.discover(name))
            for value in (0, -1, float('nan'), float('inf')):
                self.assertIsNone(discover.discover(NAME, timeout=value))
            interface.assert_not_called()

    def test_shared_time_budget_and_cleanup(self):
        fixture = Fixture()
        with patch.object(discover.time, 'monotonic', side_effect=[1.0, 1.1, 1.9, 2.0]), \
                patch.object(discover.select, 'select',
                             side_effect=[([5], [], []), ([], [], [])]) as wait:
            self.assertIsNone(discover._lookup(fixture, NAME, 7, CONFIG, 2.1))
            self.assertAlmostEqual(wait.call_args_list[0].args[3], 1.0)
            self.assertAlmostEqual(wait.call_args_list[1].args[3], 0.1)
        self.assertEqual(fixture.releases, 2)

    def test_error_releases_service_ref(self):
        fixture = Fixture()
        fixture.DNSServiceProcessResult = lambda ref: -1
        self.assertIsNone(self.lookup(fixture))
        self.assertEqual(fixture.releases, 1)


if __name__ == '__main__':
    unittest.main()
