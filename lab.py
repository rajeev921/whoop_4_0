#!/usr/bin/env python3
"""Strap Lab. A local collector, personal API and journal."""
import argparse
import asyncio
import csv
import json
import math
import os
import secrets
import sqlite3
import struct
import sys
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

import archive
import coach
import patterns
import logbook
import exchange
import phone
import collector
import ownership
import protocol as p
from ble_recorder import scan, inspect_device, positive

PAGE = Path(__file__).with_name('dashboard.html')
ROOT = Path.home()/'.local'/'share'/'strap-lab'


def make_demo(store, n=7200):
    """Generate packets, then run them through the production decoders."""
    start = int(time.time()) - n
    for i in range(n):
        t = start+i
        if n*.59 < i < n*.612:
            continue
        pulse = math.exp(-((i/n-.33)/.1)**2)
        bpm = round(65 + 68*pulse + 4*math.sin(i/82)+2*math.cos(i/17)+math.sin(i/5))
        body = bytearray(96)
        body[:3] = bytes([47,24,0])
        struct.pack_into('<II',body,3,i,t)
        struct.pack_into('<BBH',body,17,bpm,1,round(60000/bpm + 12*math.sin(i/11)))
        struct.pack_into('<HH',body,29,round(4800+120*math.sin(i/35)),round(3000+80*math.cos(i/80)))
        for pos in (36,52):
            struct.pack_into('<fff',body,pos,.2*math.sin(i/57),.3*math.cos(i/81),.9+.08*math.sin(i/45))
        body[51] = 1
        struct.pack_into('<8H',body,64,round(2000+70*math.sin(i/78)),round(2500+40*math.cos(i/34)),
                         round(1450+22*math.sin(i/630)+30*pulse),100+i%7,45,54,round(240+50*pulse+8*math.sin(i/47)),95+i%4)
        store.add(p.DATA, p.frame(body),t)
        if i%60 == 0:
            store.add(p.BATTERY,bytes([91-i//900]),t)
        if i % 12 == 0:
            imu = bytearray(1920)
            imu[0] = 43
            for j,pos in enumerate((89,289,489,692,892,1092)):
                vals=[round((4096 if j==2 else 0)+(250+1000*pulse)*math.sin((i+k)/19+j)) for k in range(100)]
                struct.pack_into('<100h',imu,pos-4,*vals)
            store.add(p.DATA,p.frame(imu),t)
    store.db.commit()


def unpack_wave(saved,channel,raw):
    return json.loads(saved) or (p.metrics(channel,raw)[3] if channel==p.DATA and len(raw)>1900 and raw[4]==43 else {})


def packets(db, after=0, limit=100, raw=False):
    for row in db.execute('SELECT id,t,received,kind,channel,vals,raw,wave FROM packets WHERE id>? ORDER BY id LIMIT ?', (after,limit)):
        item=dict(id=row[0],t=row[1],received=row[2],kind=row[3],channel=row[4],values=json.loads(row[5]))
        if raw and (row[4]!=p.RESPONSE or row[3]=='vendor-battery'):
            item.update(hex=row[6].hex(),wave=unpack_wave(row[7],row[4],row[6]))
        yield item


def optical_wave(db,start,end):
    row=db.execute("SELECT id,t,wave,channel,raw FROM packets WHERE kind='optical' AND t BETWEEN ? AND ? ORDER BY t DESC,id DESC LIMIT 1",(start,end)).fetchone()
    return dict(id=row[0],t=row[1],wave=unpack_wave(row[2],row[3],row[4])) if row else None


def last_wave(db, start, end):
    row=db.execute("SELECT t,wave,channel,raw FROM packets WHERE kind='motion' AND t BETWEEN ? AND ? ORDER BY t DESC,id DESC LIMIT 1",(start,end)).fetchone()
    return dict(t=row[0],wave=unpack_wave(row[1],row[2],row[3])) if row else None


def check_standalone_archive(db):
    """Keep earlier or unbounded history out of standalone reports and exports."""
    since = ownership.cutoff(db)
    if since is None:
        if db.execute("SELECT v FROM meta WHERE k='device'").fetchone() == ('demo',):
            # Only the source checkout ships the offline simulator.
            import sensorlab
            if sensorlab.verified_demo(db):
                return
        raise ValueError('No verified collection start. Use a new --db or examine a '
                         'trusted legacy file with sensorlab.py examine --owned-since.')
    ownership.authorized_start(since)
    if db.execute("""SELECT 1 FROM packets
                     WHERE t IS NULL OR received IS NULL OR t < ? OR received < ?
                     LIMIT 1""", (since, since)).fetchone():
        raise ValueError('Archive contains missing dates or readings before the collection start.')


def report(path, output, hours):
    with closing(archive.readonly(path)) as db:
        check_standalone_archive(db)
        info=archive.info(db)
        end=info['last'] or time.time()
        start=end-hours*3600
        data=dict(info=info,check=patterns.check(db,end),chart=archive.query(db,start,end,limit=2400),
                  motion=last_wave(db,start,end), optical=optical_wave(db,start,end))
    with output.open('x',encoding='utf8') as file:
        file.write(PAGE.read_text().replace('/*SNAPSHOT*/null',json.dumps(data,allow_nan=False).replace('<',r'\u003c')))
    print('Saved unencrypted HTML snapshot',output)


def paired_comparison(db, path):
    return coach._comparison_view(coach._paired_nights(db, path), time.time())


def api(db, route, params, status, *, prefetch_coach=False):
    if route == '/api/coach':
        return coach.summary(db, dashboard=True)
    if route=='/api/monitor':
        import monitor
        data = monitor.overview(db, status, int(params.get('span', 3600)),
                                prefetch_coach=prefetch_coach)
        # Live monitor requests are independent of the slower coaching page.
        settings = logbook.read(db, 'settings', 'settings').get('settings', {})
        data['thresholds'] = coach.zone_thresholds(settings.get('value', {}))
        data['check'] = patterns.check(db, data['now'])
        data['motion'] = last_wave(db, data['start'], data['end'])
        data['optical'] = optical_wave(db, data['start'], data['end'])
        return data
    if route=='/api/check':
        return patterns.check(db,float(params['end']) if 'end' in params else None)
    if route=='/api/logbook':
        return logbook.read(db)
    if route=='/api/patterns':
        if status.get('state')=='Simulation':
            return {**patterns.example(42), 'notes':patterns.entries(db,'0000','9999'), 'book':logbook.read(db)}
        return patterns.build(db,days=int(params.get('days',28)),
                              source=params.get('source','auto'),until=params.get('until'))
    if route=='/api/status':
        return {**archive.info(db),**status}
    if route=='/api/packets':
        after=int(params.get('after',0))
        limit=int(params.get('limit',100))
        if not (0<=after<2**63 and 1<=limit<=500):
            raise ValueError('bad pagination')
        return list(packets(db,after,limit,params.get('raw')=='1'))
    end=float(params.get('end', time.time()))
    start=float(params.get('start',end-3600))
    if not (0 <= start < end <= 1e11 and end-start <= 7*86400):
        raise ValueError('select a window of up to seven days')
    if route=='/api/series':
        return archive.query(db,start,end,params.get('source','all'))
    if route=='/api/optical':
        return optical_wave(db,start,end)
    if route=='/api/motion':
        return last_wave(db,start,end)
    raise KeyError(route)



def sample_rows(db, start, end):
    """Packets retain their device time and sample order. Never fill gaps."""
    yield ['packet','received','sensor_sec','subticks','record_index','kind',
           'channel','count',*(f'sample_{i}' for i in range(100))]
    for packet,received,kind,raw in db.execute(
            """SELECT id,received,kind,raw FROM packets WHERE kind IN ('motion','optical')
               AND t BETWEEN ? AND ? ORDER BY t,id""",(start,end)):
        if p.Stream().feed(raw) != [raw]:
            continue
        _,_,values,wave = p.metrics(p.DATA,raw)
        if 'record_index' not in values:
            continue
        keys = (('ax_counts','ay_counts','az_counts','wx_counts','wy_counts','wz_counts',
                 'aux_1','aux_2') if kind == 'motion' else ('A','B','C','D'))
        for key in keys:
            if not wave.get(key):
                continue
            samples = wave[key]
            yield [packet,received,values['sensor_sec'],values['subticks'],
                   values['record_index'],kind,key,len(samples),*samples,
                   *(['']*(100-len(samples)))]


def monitor_page():
    template = PAGE.with_name('monitor.html').read_text(encoding='utf8')
    return template.replace('<!--DAILY-->', PAGE.with_name('coach.html').read_text()).replace(
        '<!--DAILY_SCRIPT-->', '<script>'+PAGE.with_name('coach.js').read_text()+'</script>')


def watched(path):
    """Someone looks at live charts. The phone then sends as often as it can."""
    try:
        (Path(path).parent/'watching').touch(mode=0o600)
    except OSError:
        pass


def server(path, status, port, token, *, feed=None, alarm=None):
    class Server(ThreadingHTTPServer):
        daemon_threads = True

    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def do_POST(self):
            if self.path not in ('/api/journal','/api/logbook','/api/alarm'):
                return self.send_error(404)
            if not secrets.compare_digest(self.headers.get('Authorization','').encode(),('Bearer '+token).encode()):
                return self.send_error(401)
            try:
                size=int(self.headers.get('Content-Length',0))
                if not 0<size<=512000 or self.headers.get_content_type()!='application/json':
                    return self.send_error(400)
                data=json.loads(self.rfile.read(size))
                if self.path == '/api/alarm':
                    if (alarm is None or status.get('state') != 'Connected'
                            or status.get('firmware') != '41.17.4.0'):
                        return self.send_error(409)
                    alarm.request(data)
                else:
                    with closing(sqlite3.connect(path)) as writable:
                        if self.path=='/api/logbook':
                            logbook.edit(writable,data)
                        else:
                            patterns.journal(writable,data)
            except logbook.Conflict:
                return self.send_error(409)
            except (TypeError,ValueError,RecursionError):
                return self.send_error(400)
            except sqlite3.Error:
                return self.send_error(503)
            self.send_response(200)
            self.send_header('Content-Type','application/json')
            self.send_header('Cache-Control','no-store')
            self.end_headers()
            self.wfile.write(b'{"saved":true}')

        def do_GET(self):
            url=urlsplit(self.path)
            def respond(code,body,typ='application/json'):
                self.send_response(code)
                self.send_header('Content-Type',typ+'; charset=utf-8')
                self.send_header('Cache-Control','no-store')
                self.send_header('Referrer-Policy','no-referrer')
                self.send_header('X-Content-Type-Options','nosniff')
                self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            if url.path=='/pocket':
                return respond(200,PAGE.with_name('pocket.html').read_bytes(),'text/html')
            if url.path=='/patterns':
                return respond(200,patterns.page().encode(),'text/html')
            if url.path=='/monitor':
                return respond(200,monitor_page().encode(),'text/html')
            if url.path=='/':
                return respond(200,PAGE.read_bytes(),'text/html')
            if not secrets.compare_digest(self.headers.get('Authorization','').encode(),('Bearer '+token).encode()):
                return respond(401,b'{"error":"token required"}')
            if status.get('station') and url.path in ('/api/live', '/api/monitor', '/api/series'):
                watched(path)
            try:
                params={k:v[0] for k,v in parse_qs(url.query,max_num_fields=10).items()}
                if url.path == '/api/pixel-power':
                    # Keep opt-in phone diagnostics off portable snapshots, the
                    # ordinary monitor response and all recording exports.
                    if not status.get('station'):
                        return respond(404, b'{}')
                    try:
                        from mobile import power_report
                        summary = power_report.view(Path(path).parent/'Phone', time.time())
                        return respond(200, json.dumps(summary, allow_nan=False).encode())
                    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
                        return respond(200, b'{}')
                if url.path == '/api/alarm':
                    return respond(200, json.dumps(alarm.view() if alarm else {}).encode())
                if url.path == '/api/live':
                    if feed is None:
                        return respond(404, b'{}')
                    update = feed.read(int(params.get('after', -1)))
                    update['state'] = status.get('state')
                    try:
                        return respond(200, json.dumps(update, allow_nan=False).encode())
                    except (BrokenPipeError, ConnectionResetError):
                        # The tab was closed while waiting for the next preview.
                        return
                with closing(archive.readonly(path)) as db:
                    if url.path == '/api/portable':
                        data = api(db, '/api/monitor', params, {})
                        data['state'] = {'state': 'Snapshot', 'model': 'Private recording'}
                        data['coach'] = coach.summary(db)
                        template = monitor_page()
                        content = json.dumps(data, allow_nan=False).replace('<', r'\u003c')
                        body = template.replace('/*PORTABLE*/null', content)
                        return respond(200, body.encode(), 'text/html')
                    if url.path in ('/api/export','/api/waves'):
                        samples = url.path == '/api/waves'
                        start,end=float(params.get('start','nan')),float(params.get('end','nan'))
                        if not (0<=start<end<=1e11 and end-start<=604800.01):
                            raise ValueError
                        if samples and end-start > 3600.01:
                            raise ValueError
                        import io
                        self.send_response(200)
                        self.send_header('Content-Type','text/csv; charset=utf-8')
                        name = 'strap-waveforms.csv' if samples else 'strap-readings.csv'
                        self.send_header('Content-Disposition',f'attachment; filename="{name}"')
                        self.send_header('Cache-Control','no-store')
                        self.end_headers()
                        buf=io.StringIO()
                        writer=csv.writer(buf)
                        if samples:
                            try:
                                for row in sample_rows(db,start,end):
                                    writer.writerow(row)
                                    if buf.tell() >= 65536:
                                        self.wfile.write(buf.getvalue().encode())
                                        buf.seek(0)
                                        buf.truncate()
                                self.wfile.write(buf.getvalue().encode())
                            except (BrokenPipeError,ConnectionResetError):
                                pass
                            return
                        writer.writerow(['unix_seconds','received','kind',*archive.FIELDS])
                        for t,received,kind,vals in db.execute('SELECT t,received,kind,vals FROM packets WHERE t BETWEEN ? AND ? ORDER BY t,id',(start,end)):
                            v=json.loads(vals)
                            writer.writerow([t,received,kind,*(v.get(k,'') for k in archive.FIELDS)])
                            if buf.tell()>=65536:
                                self.wfile.write(buf.getvalue().encode())
                                buf.seek(0)
                                buf.truncate()
                        self.wfile.write(buf.getvalue().encode())
                        return
                    result=api(db,url.path,params,status)
                respond(200,json.dumps(result,allow_nan=False).encode())
            except KeyError:
                respond(404,b'{}')
            except (ValueError,OverflowError):
                respond(400,b'{"error":"invalid query"}')
            except sqlite3.Error:
                respond(503,b'{"error":"database unavailable"}')
    return Server(('127.0.0.1',port),Handler)


def export(path, output):
    with closing(archive.readonly(path)) as db:
        check_standalone_archive(db)
        with output.open('x',newline='') as file:
            writer=csv.writer(file)
            writer.writerow(['id','unix_seconds','received','kind',*archive.FIELDS])
            for item in packets(db,limit=-1):
                writer.writerow([item['id'],item['t'],item['received'],item['kind'],
                                 *(item['values'].get(k,'') for k in archive.FIELDS)])


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    subs=parser.add_subparsers(dest='action',required=True)
    for act in ('scan','inspect','sync','live','serve','demo','report','export','atlas','journal','watch','check','import-health','import-phone'):
        a=subs.add_parser(act, allow_abbrev=False)
        a.set_defaults(standard=False,raw=False,vendor=False)
        if act=='scan':
            a.add_argument('--all',action='store_true')
        if act in ('scan','inspect','sync','live','watch'):
            a.add_argument('--scan-seconds',type=positive,default=12)
        if act in ('inspect','sync','live','watch'):
            a.add_argument('--device',required=True)
        if act in ('serve','sync','live','report','export','atlas','journal','watch','check','import-health','import-phone'):
            a.add_argument('--db',type=Path,default=ROOT/'strap.sqlite')
        if act in ('demo','serve','live','watch'):
            a.add_argument('--port',type=int,default=8765)
        if act in ('report','export','atlas'):
            a.add_argument('--output',type=Path,required=True)
        if act=='report':
            a.add_argument('--hours',type=positive,default=24)
        if act in ('live', 'sync', 'watch'):
            a.add_argument('--owned-since', type=float, required=act != 'live',
                           help='authorized collection start in Unix seconds, fixed on first use')
        if act=='live':
            modes = a.add_mutually_exclusive_group()
            modes.add_argument('--standard', action='store_true', help='standard HR and battery (default)')
            modes.add_argument('--vendor', action='store_true', help='allow vendor live stream controls')
            modes.add_argument('--raw', action='store_true',
                               help='allow high-rate vendor controls, up to 300 seconds, uses more battery')
            a.add_argument('--seconds',type=positive,default=0,help='default: continuous')
        if act=='atlas':
            a.add_argument('--example',action='store_true')
            a.add_argument('--days',type=int,default=42)
            a.add_argument('--tz',default=patterns.TZ)
            a.add_argument('--source',default='auto',choices=['auto','history','standard','realtime','phone','motion'])
            a.add_argument('--until')
        if act=='import-health':
            a.add_argument('--fields',required=True,help='Comma separated. weight,breaths,vo2,systolic,diastolic,workout')
            a.add_argument('--apply',action='store_true',help='Store recognized metrics after preview')
        if act in ('journal','import-phone','import-health'):
            a.add_argument('--input',required=True,type=Path)
        if act=='watch':
            a.add_argument('--interval',type=positive,default=900,help='seconds after each transfer')
        if act in ('sync','watch'):
            a.add_argument('--vendor', action='store_true', required=True,
                           help='request a stored batch for preview only, without releasing data')
            a.add_argument('--seconds',type=positive,default=1200)
    args=parser.parse_args()
    action=args.action
    if action in ('live', 'sync', 'watch') and args.owned_since is not None:
        ownership.authorized_start(args.owned_since)
    if action=='scan':
        return asyncio.run(scan(args.scan_seconds,args.all))
    if action=='inspect':
        return asyncio.run(inspect_device(args))
    if action=='check':
        with closing(archive.readonly(args.db)) as db:
            check_standalone_archive(db)
            print(json.dumps(patterns.check(db),indent=2))
        return
    if action=='report':
        if not 0.25 <= args.hours <= 168:
            raise ValueError('Choose between 0.25 and 168 hours')
        return report(args.db,args.output,args.hours)
    if action=='atlas':
        if args.example:
            data=patterns.example(42)
        else:
            with closing(archive.readonly(args.db)) as db:
                check_standalone_archive(db)
                data=patterns.build(db,args.days,args.tz,args.source,args.until)
        patterns.snapshot(data,args.output)
        print('Saved',args.output)
        return
    if action=='import-health':
        with closing(sqlite3.connect(args.db.resolve().as_uri()+'?mode=rw',uri=True)) as db:
            if args.apply:
                ownership.authorized_start(ownership.cutoff(db))
            print(json.dumps(exchange.import_file(db,args.input,args.fields.split(','),args.apply),indent=2))
        return
    if action=='import-phone':
        with closing(archive.readonly(args.db)) as db:
            ownership.authorized_start(ownership.cutoff(db))
        print('New phone measurements:',phone.merge(args.db,args.input))
        return
    if action=='journal':
        saved=json.loads(args.input.read_text())
        if not isinstance(saved,dict) or saved.get('demo') is not False or 'notes' not in saved:
            raise ValueError('Only real journal exports can be imported')
        with closing(sqlite3.connect(args.db.resolve().as_uri()+'?mode=rw',uri=True)) as db:
            if archive.info(db)['demo']:
                raise ValueError('Use a personal archive')
            if saved.get('identity') != patterns.archive_key(db):
                raise ValueError('This journal belongs to another archive')
            patterns.journal(db,saved['notes'])
        print('Merged',len(saved['notes']),'notes')
        return
    if action=='export':
        return export(args.db,args.output)
    status={'state':'Archive'}
    store=None
    http=None
    temp=None
    try:
        if action=='demo':
            import tempfile
            temp=tempfile.TemporaryDirectory()
            args.db=Path(temp.name)/'synthetic.sqlite'
            store=archive.Archive(args.db,'demo')
            make_demo(store)
            sample=patterns.example(42)
            patterns.journal(store.db,sample['notes'])
            for k,v in sample['book'].items():
                logbook.edit(store.db,dict(key=k,rev=0,value=v['value']))
            status['state']='Simulation'
        elif action in ('live','sync','watch'):
            if args.device.casefold()=='demo':
                raise ValueError('Use a Bluetooth identifier.')
            if args.raw and not 0 < args.seconds <= 300:
                raise ValueError('For raw mode select a bounded window with --seconds, up to 300.')
            store=archive.Archive(args.db,args.device)
            store.since = ownership.begin(store.db, args.owned_since)
            print('Collection started at Unix time', store.since, flush=True)
            if action=='sync':
                asyncio.run(collector.run(args,store,status))
                print('Archive totals:',archive.info(store.db)['counts'])
                return
        else:
            with closing(archive.readonly(args.db)) as db:
                check_standalone_archive(db)
                archive.info(db)
        token=secrets.token_urlsafe(24)
        http=server(args.db,status,args.port,token)
        print(f'Open http://127.0.0.1:{http.server_port}/#{token}',flush=True)
        print(f'Patterns http://127.0.0.1:{http.server_port}/patterns#{token}',flush=True)
        if action in ('live','watch'):
            threading.Thread(target=http.serve_forever,daemon=True).start()
            if action=='watch':
                asyncio.run(collector.watch(args,store,status))
            else:
                asyncio.run(collector.run(args,store,status))
        else:
            http.serve_forever()
    finally:
        if http:
            if action in ('live','watch'):
                http.shutdown()
            http.server_close()
        if store:
            store.close()
        if temp:
            temp.cleanup()


if __name__=='__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        sys.exit(f'{type(exc).__name__}: {exc}')
