from contextlib import closing, redirect_stderr
import io
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import asyncio
import json
import struct
import unittest
from unittest.mock import patch
from urllib.request import urlopen, Request
from urllib.error import HTTPError

import archive
import collector
import lab
import ownership
import protocol as p


def marker(kind):
    return p.frame(bytes([49,0,kind])+bytes(10)+struct.pack('<II',123,0))


def history(version=24):
    data=bytearray(96)
    data[:3]=bytes([47,version,0])
    struct.pack_into('<I',data,7,1700000000)
    struct.pack_into('<BBHH',data,17,75,2,810,790)
    struct.pack_into('<H',data,68,1555)
    return p.frame(data)


class Framing(unittest.TestCase):
    def test_known_crc(self):
        self.assertEqual(p.crc8(b'123456789'),0xf4)
        self.assertEqual(p.command(22)[:8].hex(),'aa0800a823001600')

    def test_split_join(self):
        raw=p.frame(b'\x2b\x01\0'+b'\xaa'*1917)
        for step in (1,17,65,208):
            s=p.Stream()
            frames=[]
            for pos in range(0,len(raw),step):
                frames.extend(s.feed(raw[pos:pos+step]))
            self.assertEqual(frames,[raw])
            self.assertEqual(s.feed(raw+raw),[raw,raw])

    def test_checksum(self):
        for i in [3,20,-1]:
            s=p.Stream()
            f=bytearray(history())
            f[i]^=1
            self.assertEqual(s.feed(f),[])
            self.assertGreater(s.errors,0)

    def test_commands(self):
        for code in (10,25,100,255):
            with self.assertRaises(ValueError):
                p.command(code)

    def test_v25_motion_only(self):
        b=bytearray(76)
        b[0:2]=bytes([47,25])
        struct.pack_into('<I',b,7,1700000000)
        struct.pack_into('<3h',b,69,0,-8192,16384)
        kind,t,v,w=p.metrics(p.DATA,p.frame(b))
        self.assertEqual(v,{'gx':0,'gy':-.5,'gz':1})
        self.assertEqual(t,1700000000)

    def test_decoders(self):
        kind,t,v,w=p.metrics(p.DATA,history())
        self.assertEqual((kind,t,v['hr'],v['rr'],v['temp']),('history',1700000000,75,[810,790],1555))
        self.assertEqual(p.metrics(p.DATA,history(8))[2],{})
        self.assertEqual(p.metrics(p.HR,bytes.fromhex('10450004'))[2]['rr'],[1000])
        self.assertEqual(p.metrics(p.DATA,p.frame(bytes([40,2])+bytes(6)+bytes([70,0])+bytes(10)))[2]['hr'],70)


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'test.sqlite'
        self.s=archive.Archive(self.path,'example')
        self.s.since = ownership.begin(self.s.db, 1699999999)
        self.x=collector.Transfer(self.s,history=True)
        self.send=lambda b:self.x.ingest(p.DATA,b,1700001000)

    def tearDown(self):
        self.s.close()
        self.temp.cleanup()

    def test_preview(self):
        self.assertEqual(self.send(marker(1)+history()+marker(2)),[])
        self.assertIn('Preview',self.x.finished)

    def test_no_receipt_even_after_commit(self):
        self.send(marker(1))
        self.send(history())
        self.send(history())
        self.assertEqual(self.send(marker(2)),[])
        self.s.db.commit()
        with closing(archive.readonly(self.path)) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM meta WHERE k='last_saved_cursor'").fetchone())
            self.assertEqual(archive.info(db)['counts']['history'],1)
            self.assertEqual(archive.query(db,1699999999,1700000001)['series']['hr'][0][1],75)
            self.assertIn('hex',next(lab.packets(db,raw=True)))
        self.send(marker(3))
        self.assertTrue(self.x.finished)

    def test_abort_corrupt(self):
        self.send(marker(1))
        with self.assertRaises(ValueError):
            self.send(history()[:-2]+b'xx'+marker(2))

    def test_no_unknown_ack(self):
        self.send(marker(1)+history(77))
        self.assertEqual(self.send(marker(2)), [])
        self.assertEqual(archive.info(self.s.db)['counts'], {})

    def test_no_start_ack(self):
        self.assertEqual(self.send(history()+marker(2)), [])

    def test_commit_failure(self):
        with patch.object(self.s,'add',side_effect=OSError('disk error')), \
                patch.object(self.s, 'receipt') as receipt:
            with self.assertRaises(OSError):
                self.send(marker(1)+history()+marker(2))
            receipt.assert_not_called()

    def test_programmatic_advance_and_missing_permissions_refused_before_ble(self):
        with self.assertRaises(ValueError):
            collector.Transfer(self.s, advance=True)
        args = SimpleNamespace(action='sync', advance=True, standard=False, raw=False,
                               vendor=True, owned_since=self.s.since)
        with patch.object(collector, 'bleak_api') as radio:
            for advance, vendor, since in [(True, True, self.s.since), (False, False, self.s.since),
                                            (False, True, None), (False, True, self.s.since-1)]:
                args.advance, args.vendor, args.owned_since = advance, vendor, since
                with self.assertRaises(ValueError):
                    asyncio.run(collector.collect(args, self.s, {}))
            radio.assert_not_called()

    def test_cli_cannot_advance_or_open_unowned_previews(self):
        target = self.path.with_name('unused.sqlite')
        with patch.object(collector, 'bleak_api') as radio, redirect_stderr(io.StringIO()):
            for mode in ('sync', 'watch'):
                for flags in (['--vendor'], ['--owned-since', '1700000000'],
                              ['--vendor', '--owned-since', '1700000000', '--advance']):
                    argv = ['lab.py', mode, '--db', str(target), '--device', 'example', *flags]
                    with patch('sys.argv', argv), self.assertRaises(SystemExit) as failure:
                        lab.main()
                    self.assertEqual(failure.exception.code, 2)
            radio.assert_not_called()
        self.assertFalse(target.exists())

    def test_control_flags_cannot_be_abbreviated(self):
        examples = (('live', ['--v']), ('live', ['--r', '--seconds', '10']),
                    ('sync', ['--v']), ('watch', ['--v']))
        with patch.object(archive, 'Archive') as open_db, redirect_stderr(io.StringIO()):
            for mode, flags in examples:
                argv = ['lab.py', mode, '--device', 'example', '--owned-since', '1700000000', *flags]
                with self.subTest(argv=argv), patch('sys.argv', argv), self.assertRaises(SystemExit) as error:
                    lab.main()
                self.assertEqual(error.exception.code, 2)
            open_db.assert_not_called()

    def test_legacy_or_out_of_window_packets_are_not_exported(self):
        self.send(history())
        self.s.db.commit()
        out = self.path.with_suffix('.csv')
        for boundary in (1700000001, None):
            with self.s.db:
                if boundary:
                    self.s.db.execute("UPDATE meta SET v=? WHERE k='collect_since'", (boundary,))
                else:
                    self.s.db.execute("DELETE FROM meta WHERE k='collect_since'")
            for action in ('serve', 'report', 'export', 'check', 'atlas'):
                argv = ['lab.py', action, '--db', str(self.path)]
                if action in ('report', 'export', 'atlas'):
                    argv.extend(['--output', str(out)])
                with self.subTest(action=action, boundary=boundary), patch('sys.argv', argv), \
                        patch.object(lab, 'server') as server, self.assertRaises(ValueError):
                    lab.main()
                server.assert_not_called()
                self.assertFalse(out.exists())

    def test_standalone_imports_require_saved_collection_start(self):
        target = self.path.with_name('legacy.sqlite')
        with closing(archive.Archive(target, 'legacy')):
            pass
        with patch.object(lab.phone, 'merge') as merge, patch.object(lab.exchange, 'import_file') as apply:
            for mode, flags in [('import-phone', []), ('import-health', ['--fields','weight','--apply'])]:
                argv = ['lab.py', mode, '--db', str(target), '--input', 'unread', *flags]
                with patch('sys.argv', argv), self.assertRaises(ValueError):
                    lab.main()
            merge.assert_not_called()
            apply.assert_not_called()

    def test_motion_export(self):
        lab.make_demo(self.s,120)
        wave=lab.last_wave(self.s.db,0,2**32)
        self.assertEqual(len(wave['wave']['ax']),100)
        self.assertTrue(.8<max(wave['wave']['az'])<1.6)
        out=self.path.with_suffix('.html')
        lab.report(self.path,out,1)
        self.assertNotIn('/*SNAPSHOT*/null',out.read_text())
        lab.export(self.path,self.path.with_suffix('.csv'))

    def test_open_charts_ask_the_phone_for_live_data(self):
        mark = Path(self.path).parent/'watching'
        for station in (False, True):
            http = lab.server(self.path, {'station': station}, 0, 'key')
            threading.Thread(target=http.serve_forever, daemon=True).start()
            base = f'http://127.0.0.1:{http.server_port}'
            try:
                with self.assertRaises(HTTPError) as err:
                    urlopen(base+'/api/monitor', timeout=4)
                err.exception.close()
                urlopen(Request(base+'/api/status', headers={'Authorization': 'Bearer key'}),
                        timeout=4).close()
                self.assertFalse(mark.exists())
                urlopen(Request(base+'/api/series?start=1699999999&end=1700000100',
                                headers={'Authorization': 'Bearer key'}), timeout=4).close()
                self.assertEqual(mark.exists(), station)
            finally:
                http.shutdown()
                http.server_close()

    def test_http(self):
        self.send(history())
        self.s.db.commit()
        http=lab.server(self.path,{},0,'key')
        threading.Thread(target=http.serve_forever,daemon=True).start()
        base=f'http://127.0.0.1:{http.server_port}'
        def request(url):
            with urlopen(Request(base+url,headers={'Authorization':'Bearer key'}),timeout=4) as res:
                return json.load(res)
        try:
            with self.assertRaises(HTTPError) as err:
                urlopen(base+'/api/status')
            self.assertEqual(err.exception.code,401)
            err.exception.close()
            self.assertEqual(request('/api/status')['counts'],{'history':1})
            self.assertEqual(request('/api/packets?raw=1')[0]['hex'],history().hex())
            self.assertIn('rr',request('/api/series?start=1699999999&end=1700000100')['series'])
            with self.assertRaises(HTTPError) as exc:
                request('/api/series?start=0')
            self.assertEqual(exc.exception.code,400)
            exc.exception.close()
        finally:
            http.shutdown()
            http.server_close()

    def test_ble_transfer(self):
        writes=[]
        class Client:
            is_connected=True
            def __init__(self,*a,**kw):
                self.services=SimpleNamespace(get_characteristic=lambda c:
                     SimpleNamespace(uuid=c,properties=['notify','write']) if c in (*p.NOTIFY,p.WRITE) else None)
            async def __aenter__(self):
                return self
            async def __aexit__(self,*a):
                pass
            async def start_notify(self,c,cb):
                if c.uuid==p.DATA:
                    self.push=lambda b:cb(c,b)
            async def write_gatt_char(self,c,data,response):
                writes.append(data[6])
                if data[6]==22:
                    self.push(marker(1)+history()[:4])
                    self.push(history()[4:]+marker(2))
                if data[6]==23:
                    self.push(marker(3))
        args=SimpleNamespace(action='sync',vendor=True,owned_since=self.s.since,
                             standard=False,raw=False,device='example',scan_seconds=1,seconds=4)
        with patch.object(collector,'bleak_api',return_value=(Client,None)), patch.object(collector,'select_device',return_value='band'):
            asyncio.run(collector.collect(args,self.s,{}))
        self.assertEqual(writes,[26,35,22])
        self.assertEqual(archive.info(self.s.db)['counts'], {'history':1})
