"""Inspect the actual serialized private-flow layout using only fake values."""
from io import BytesIO
from struct import unpack
import unittest

from mobile import automate


def decode(data):
    buf = BytesIO(data)
    blocks, refs = {}, []

    def uint():
        n = 0
        for shift in range(0, 35, 7):
            b = buf.read(1)[0]
            n |= (b & 127) << shift
            if b < 128:
                return n
        raise ValueError("Invalid varint")

    def signed():
        n = uint()
        return (n >> 1) ^ -(n & 1)

    def string():
        return buf.read(uint()).decode('ascii')

    def read():
        code = signed()
        if code == 0:
            return None
        if code < 0:
            return refs[-1-code]
        index = len(refs)
        refs.append(None)
        if code > 1000:
            num = signed()
            if num in blocks:
                raise ValueError("Duplicate block")
            refs[index] = num
            signed(), signed()
            edges = tuple(read() for _ in range(2 if code in (1058, 1263) else 1))
            if code == 1072:
                args = (string(), buf.read(4))
            else:
                size = {1022: 12, 1023: 8, 1039: 5, 1058: 1, 1080: 5, 1082: 5, 1263: 5}
                args = tuple(read() for _ in range(size[code]))
            blocks[num] = (code, edges, args)
            return num
        if code == 102:
            item = '{' + string() + '}'
        elif code == 104:
            item, = unpack('>d', buf.read(8))
        elif code == 105:
            parts = [string() for _ in range(uint())]
            item = parts[0] + ''.join(read() + sep for sep in parts[1:])
        elif code == 106:
            item = string()
        elif code in (122, 392):
            item = (code, read(), read())
        elif code == 133:
            item = {read(): read() for _ in range(uint())}
        else:
            raise ValueError("Unexpected expression")
        refs[index] = item
        return item

    if buf.read(6) != b"LAFl\x00\x72":
        raise ValueError("Unknown format")
    high, n = signed(), uint()
    ids = [read() for _ in range(n)]
    if buf.read() or sorted(ids) != list(range(1, high+1)) or len(blocks) != n:
        raise ValueError("Malformed references")
    return blocks


class AutomateTests(unittest.TestCase):
    def setUp(self):
        self.email = 'example+pixel@example.org'
        self.base = automate.ROOT + 'e'*64 + '/'
        self.data = automate.profile(self.email, 'e'*64)
        self.flow = decode(self.data)

    def test_limit_and_closed_graph(self):
        self.assertLessEqual(len(self.flow), 30)
        graph = {b: v[:2] for b, v in self.flow.items()}
        self.assertEqual(graph, {
            1: (1072, (2,)), 2: (1022, (3,)), 3: (1263, (4, 10)),
            4: (1039, (5,)), 5: (1039, (6,)), 6: (1058, (11, 12)),
            11: (1039, (7,)), 12: (1039, (8,)), 7: (1082, (8,)),
            8: (1080, (9,)), 9: (1023, (2,)), 10: (1023, (2,)),
        })
        self.assertEqual(self.flow[2][2], (automate.ACTION,)+(None,)*11)
        self.assertEqual(self.flow[3][2], (1, None, None, None, '{problem}'))

    def test_read_only_recheck_and_explicit_return(self):
        args = {k: v[2] for k, v in self.flow.items()}
        self.assertEqual(args[4], (self.base+'claim', automate.RETURN, None, '{ticket}', None))
        for k, path in [(5, 'mode'), (11, 'put'), (12, 'get')]:
            self.assertEqual(args[k], (self.base+'{ticket}/'+path, automate.OUT, None,
                                      '{operation}' if k == 5 else '{remoteName}', None))
        self.assertEqual(args[6], ((122, '{operation}', 'upload'),))
        # Never skip a download on the basis of a timestamp.
        remote = 'Strap Lab Pixel Backups/{remoteName}'
        self.assertNotEqual(automate.OUT, automate.RETURN)
        for k, local in [(7, automate.OUT), (8, automate.RETURN)]:
            self.assertEqual(args[k], (self.email, local, remote, 0, 0))
        target = (automate.APP, automate.APP+'.AutomateResult')
        self.assertEqual(args[9], target+(automate.ACTION+'.DONE', (392, automate.RETURN, None),
                                          None, None, {'ticket': '{ticket}'}, 1))
        self.assertEqual(args[10], target+(automate.ACTION+'.FAILED', None, None, None,
                                           {'ticket': '{ticket}', 'failure': '{problem}'}, None))

    def test_invalid_inputs(self):
        for name, owner in [('bad\n@example.org', 'e'*64), (self.email, 'A'*64), (self.email, 'e'*63)]:
            with self.assertRaises(ValueError):
                automate.profile(name, owner)
        with self.assertRaises(ValueError):
            decode(self.data+b'\0')
