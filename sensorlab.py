"""Local WHOOP 4.0 sensor workbench. Use --help for the available commands."""
import argparse
import asyncio
from collections import Counter, defaultdict
from contextlib import closing, contextmanager, redirect_stdout
import csv
import hashlib
import io
from itertools import zip_longest
import tempfile
import json
import math
import os
from pathlib import Path
import statistics
import sqlite3
import sys
import time
from types import SimpleNamespace
import archive
import collector
import ownership
import protocol as p
import strap_sim

DATA_CHANNELS=(p.HR,p.BATTERY,p.DATA,p.EVENT,p.RESPONSE)
EVENTS={3:'Battery event',7:'Charging on',8:'Charging off',9:'Wrist on',10:'Wrist off',
        13:'Clock lost',14:'Double tap',21:'Pack connected',22:'Pack removed',23:'Bond event'}
METRICS={
 'hr':('Pulse','bpm'),'rr':('Beat intervals','ms'),'battery':('Battery · standard','%'),
 'vendor_battery':('Battery · vendor estimate','%'),'contact':('Contact flag','0/1'),
 'contact_raw':('Contact field','counts'),'green':('Green candidate','counts'),
 'red_ir':('Combined optical','counts'),'red':('Red candidate','counts'),
 'ir':('Infrared candidate','counts'),'temp':('Thermal signal','counts'),
 'ambient':('Ambient field','counts'),'drive1':('LED drive A','word'),
 'drive2':('LED drive B','word'),'word80':('Unresolved word 80','word'),
 'word82':('Unresolved word 82','word'),'ppg':('Optical waveform','signed counts'),
 'aux':('Optical stride byte','byte'),'event':('Device event','ID')}
for axis in 'xyz':
    for k,title,unit in [('a','Acceleration','g*'),('w','Rotation','°/s*'),('g','Gravity','g*'),('g2','Second vector','g*')]:
        METRICS[k+axis]=(title+' '+axis.upper(),unit)


class Trace:
    """Real traces retain only accepted complete live measurements."""
    def __init__(self,out,demo,*,since=None,fixture=None):
        self.out=Path(out)
        self.demo = demo
        self.since = since
        self.file=(self.out/'capture.ndjson').open('x',encoding='utf8')
        self.rows=0
        self.sha=hashlib.sha256()
        self.warnings=[]
        self.services={}
        self.subscribed=set()
        self.response=p.Stream()
        self.line(dict(format='strap-trace-1',simulation=demo,fixture=fixture,owned_since=since))

    def line(self,obj):
        raw=json.dumps(obj,allow_nan=False,separators=(',',':'))+'\n'
        self.sha.update(raw.encode())
        self.file.write(raw)

    def inventory(self,services):
        for service in services:
            self.services[service.uuid]={c.uuid:list(c.properties) for c in service.characteristics}

    def channels(self,items):
        self.subscribed.update(items)

    def issue(self,phase,channel,msg):
        self.warnings.append([phase,channel,msg])

    def record(self,c,chunk,when):
        if not self.demo:
            # The collector delivers complete frames after filtering. Recheck
            # here as well. History is excluded even if accepted into SQLite.
            if archive.standalone_measurement(c, chunk, when, self.since):
                self.append(c, chunk, when)
        elif c==p.RESPONSE:
            # Response fragments can contain identity data. Record only complete short battery replies.
            for f in self.response.feed(chunk):
                if f[4]==36 and f[6]==26 and 15<=len(f)<=20:
                    self.append(c,f,when)
        elif c in DATA_CHANNELS:
            self.append(c,chunk,when)

    def append(self,c,chunk,when):
        self.rows+=1
        self.line([self.rows,when,c,chunk.hex()])

    def close(self):
        self.file.write(json.dumps(dict(rows=self.rows,sha256=self.sha.hexdigest(),
             warnings=self.warnings,services=self.services,subscribed=sorted(self.subscribed)))+'\n')
        self.file.close()


@contextmanager
def _regenerate(fixture):
    """Recreate a bounded, known simulator profile without any BLE access."""
    if not isinstance(fixture, list) or len(fixture) != 3:
        raise ValueError('Recreate the synthetic trace with this simulator')
    profile, seconds, chunk = fixture
    if (profile not in strap_sim.PROFILES or type(seconds) != int or not 1 <= seconds <= 300
            or type(chunk) != int or not 2 <= chunk <= 512):
        raise ValueError('Invalid simulator settings')
    with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
        asyncio.run(acquire(Path(tmp), None, profile, seconds, 'raw', chunk))
        yield Path(tmp)


def verify_fixture(header, data):
    """A user-editable simulation flag cannot turn real data into a demo."""
    with _regenerate(header.get('fixture')) as folder:
        if (folder/'capture.ndjson').read_bytes() != data:
            raise ValueError('Trace does not match the synthetic fixture')


def verified_demo(db):
    """Recognize only an exact, offline-reproducible Sensor Lab database."""
    try:
        config = db.execute("SELECT v FROM meta WHERE k='sensorlab_fixture'").fetchone()
        if not config or db.execute("SELECT v FROM meta WHERE k='device'").fetchone() != ('demo',):
            return False
        queries = ('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name',
                   'SELECT * FROM meta ORDER BY k', 'SELECT * FROM packets ORDER BY id')
        with _regenerate(json.loads(config[0])) as folder, \
                closing(archive.readonly(folder/'recording.sqlite')) as expected:
            for query in queries:
                if any(a != b for a, b in zip_longest(db.execute(query), expected.execute(query))):
                    return False
        return True
    except (ValueError, TypeError, OSError, sqlite3.Error):
        return False


def _save_fixture(db, fixture):
    db.execute("INSERT INTO meta VALUES('sensorlab_fixture', ?)", (json.dumps(fixture),))


def read_trace(path, store, *, owned_since=None):
    # Check the immutable input before ingesting it. Never copy a real
    # trace's untrusted trailer fields into a new report.
    limit = 64 * 1024**2
    with path.open('rb') as fp:
        data = fp.read(limit+1)
    if not data.endswith(b'\n') or len(data) > limit:
        raise ValueError('Trace incomplete or too large')
    body, _, last = data[:-1].rpartition(b'\n')
    trailer = json.loads(last)
    if trailer.get('sha256') != hashlib.sha256(body+b'\n').hexdigest():
        raise ValueError('Trace incomplete or changed')
    fp = io.BytesIO(body)
    header = json.loads(fp.readline(1000))
    if header.get('format') != 'strap-trace-1' or header.get('simulation') is not store.demo:
        raise ValueError('Invalid trace identity')
    if store.demo:
        verify_fixture(header, data)
    else:
        start = ownership.authorized_start(owned_since)
        saved = header.get('owned_since')
        if saved is not None and start < ownership.authorized_start(saved):
            raise ValueError('Cannot move the recorded boundary earlier')
        store.since = ownership.begin(store.db, start)
    transfer = collector.Transfer(store, history=True)
    count = 0
    with store.db:
        for line in fp:
            if len(line) > 200000:
                raise ValueError('Unexpected trace data')
            number, when, channel, raw = json.loads(line)
            if (channel not in DATA_CHANNELS or number != count+1 or type(when) not in (int, float)
                    or not 0 < when < 1e11):
                raise ValueError('Bad notification order or channel')
            count += 1
            transfer.ingest(channel, bytes.fromhex(raw), when)
        if trailer.get('rows') != count or any(s.buf for s in transfer.streams.values()):
            raise ValueError('Trace incomplete or changed')
        if store.demo:
            _save_fixture(store.db, header['fixture'])
    return trailer if store.demo else dict(rows=count)


def source_start(db, requested):
    saved = ownership.cutoff(db)
    if requested is not None:
        ownership.authorized_start(requested)
    if saved is not None:
        return max(ownership.authorized_start(saved), requested or 0), False
    demo = verified_demo(db)
    if not demo and requested is None:
        raise ValueError('Missing collection start. Supply an authorized --owned-since.')
    return requested, demo


def _eligible(demo, since, channel, raw, received):
    if not demo:
        return archive.standalone_measurement(channel, raw, received, since, history=True)
    # The deterministic simulator dates live bursts by its own receipt clock.
    # Stored history carries a separate earlier measurement time.
    if since is None:
        return True
    if received < since:
        return False
    return channel != p.DATA or raw[4] != 47 or p.metrics(channel, raw)[1] >= since


def observe(db,limit=12000,*,owned_since=None):
    """Re-decode a bounded tail, applying the boundary to legacy archives too."""
    return _observe(db, limit, *source_start(db, owned_since))


def _observe(db, limit, since, demo):
    kinds=Counter()
    variants=Counter()
    stats=defaultdict(list)
    streams=defaultdict(set)
    samples=defaultdict(list)
    errors=Counter()
    layout=Counter()
    events=Counter()
    tests={'rr_error':[],'gravity':[],'mirror':[]}
    rough_bytes=0
    seen=0
    sql="""SELECT id,received,channel,raw,kind FROM
           (SELECT id,received,channel,raw,kind FROM packets ORDER BY id DESC LIMIT ?) ORDER BY id"""
    for pid,at,c,b,stored in db.execute(sql,(limit,)):
        if not _eligible(demo, since, c, b, at):
            continue
        seen+=1
        rough_bytes+=len(b)
        if c not in DATA_CHANNELS:
            continue
        if c in p.NOTIFY:
            decoder=p.Stream()
            if decoder.feed(b)!=[b] or decoder.errors or decoder.buf:
                errors['Invalid frame']+=1
                continue
            typ=b[4]
            if typ==36 and b[6]!=26:
                continue
            layout[str(typ)+(' v'+str(b[5]) if typ==47 else '')+' · '+str(len(b))+' B']+=1
        else:
            layout['Standard HR' if c==p.HR else 'Standard battery']+=1
        try:
            kind,stamp,v,w=p.metrics(c,b)
        except (ValueError,IndexError,p.struct.error):
            errors['Unsupported field layout']+=1
            continue
        if stored=='phone':
            kind='phone'
        kinds[kind]+=1
        if kind.startswith('raw-'):
            variants['Type '+str(b[4])+' · '+str(len(b))+' bytes']+=1
            continue
        if stamp is not None and not 1577836800<=stamp<=at+300:
            errors['Unknown sensor clock']+=1
            continue
        if v.get('invalid_pulse_header'):
            errors['IMU pulse header rejected']+=1
        if kind=='event':
            events[EVENTS.get(v['event'],'Event '+str(v['event']))]+=1
        if v.get('hr') and v.get('rr'):
            tests['rr_error'].append(abs(v['hr']-60000/statistics.mean(v['rr'])))
        if all('g'+k in v for k in 'xyz'):
            tests['gravity'].append(math.sqrt(sum(v['g'+k]**2 for k in 'xyz')))
            if all('g2'+k in v for k in 'xyz'):
                tests['mirror'].append(int(all(v['g'+k]==v['g2'+k] for k in 'xyz')))
        for k,raw in {**v,**w}.items():
            if k not in METRICS or raw is None:
                continue
            a=raw if isinstance(raw,list) else [raw]
            if not a:
                continue
            streams[k].add(kind)
            stats[k].extend(a)
            if k in w:
                samples[k].append(dict(id=pid,t=at,device=v.get('sensor_sec'),a=a))
                samples[k]=samples[k][-12:]
    fields=[]
    for k,(name,unit) in METRICS.items():
        vals=stats[k]
        row=dict(key=k,name=name,unit=unit,count=len(vals),sources=sorted(streams[k]))
        if vals:
            row.update(lo=min(vals),hi=max(vals),flat=min(vals)==max(vals),median=round(statistics.median(vals),4))
        fields.append(row)
    checks={k:dict(n=len(a),value=round(statistics.mean(a) if k=='mirror' else statistics.median(a),5) if a else None)
            for k,a in tests.items()}
    return dict(simulation=demo,limit=limit,packets=seen,bytes=rough_bytes,kinds=dict(kinds),
                fields=fields,samples=dict(samples),events=dict(events),unknown=dict(variants),
                errors=dict(errors),layout=dict(layout),checks=checks)


def report(db,out,meta,problem=None,*,owned_since=None):
    return _write_report(observe(db,owned_since=owned_since), out, meta, problem)


def _write_report(data, out, meta, problem=None):
    data['issues']=meta.get('warnings',[])
    if problem:
        data['issues'].append(['session','capture',problem])
    data['services']=meta.get('services',{})
    data['subscribed']=meta.get('subscribed',[])
    data['mode']=meta.get('mode','archive')
    data['records']=meta.get('rows')
    content=json.dumps(data,allow_nan=False,separators=(',',':'),ensure_ascii=True)
    (out/'channels.json').write_text(content,encoding='utf8')
    template=Path(__file__).with_name('channels.html').read_text(encoding='utf8')
    (out/'channels.html').write_text(template.replace('/*DATA*/null',content.replace('<',r'\u003c')),encoding='utf8')
    print(out/'channels.html')
    print('Frames by kind',data['kinds'])
    print('Populated fields',sum(bool(f['count']) for f in data['fields']),'of',len(data['fields']))
    return data


async def acquire(out,device,profile,seconds,mode,chunk=97,*,owned_since=None):
    demo=profile is not None
    if not demo and (not device or device.casefold()=='demo'):
        raise ValueError('Select the identifier of your own device')
    if not demo and (mode=='history' or owned_since is not None):
        ownership.authorized_start(owned_since)
    if os.path.lexists(out/'recording.sqlite'):
        raise FileExistsError('Use a new capture directory')
    store=archive.Archive(out/'recording.sqlite','demo' if demo else device)
    try:
        if not demo:
            store.since = ownership.begin(store.db, owned_since)
        trace=Trace(out,demo,since=store.since,fixture=[profile,seconds,chunk] if demo else None)
        try:
            modes=['listen'] if profile=='standard' else ['raw','history'] if demo and profile in ('full','v25') else [mode]
            for part in modes:
                fake=strap_sim.Strap(profile,seconds,chunk) if demo else None
                args=SimpleNamespace(device=device,scan_seconds=12,seconds=seconds if not demo else 120,
                    standard=part=='listen',raw=part=='raw',listen=part=='listen',
                    vendor=part in ('raw','stream','history'),owned_since=owned_since,
                    action='sync' if part=='history' else 'live')
                status={}
                await collector.collect(args,store,status,emulator=fake,trace=trace)
                if fake and any(op==23 for op,_ in fake.commands):
                    raise AssertionError('No history receipt permitted')
            if mode=='raw' and profile!='standard':
                for kind in ('motion','optical'):
                    if not store.db.execute("SELECT 1 FROM packets WHERE kind=?",(kind,)).fetchone():
                        trace.issue('measurement',kind,'No supported bursts received')
            if not store.db.execute("""SELECT 1 FROM packets WHERE kind IN
                    ('motion','optical','history','standard','realtime') LIMIT 1""").fetchone():
                trace.issue('measurement','all','No supported sensor frames')
            if demo:
                _save_fixture(store.db, [profile, seconds, chunk])
        except BaseException as exc:
            trace.issue('capture',mode,type(exc).__name__)
            raise
        finally:
            trace.close()
            store.db.commit()
            # This is the new file just populated by the selected simulator or
            # collector. No external database can opt into this initial report.
            data = _observe(store.db, 12000, store.since, demo)
            _write_report(data,out,dict(mode=profile or mode,services=trace.services,rows=trace.rows,
                          warnings=trace.warnings,subscribed=sorted(trace.subscribed)))
    finally:
        store.close()


def replay(path,out,*,owned_since=None):
    with path.open(encoding='utf8') as fp:
        head=json.loads(fp.readline(1000))
    if head.get('format')!='strap-trace-1':
        raise ValueError('Expected capture.ndjson')
    if head.get('simulation') is not True:
        ownership.authorized_start(owned_since)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        target=Path(tmp)/'replay.sqlite'
        store=archive.Archive(target,'demo' if head.get('simulation') else 'offline-replay')
        try:
            meta=read_trace(path,store,owned_since=owned_since)
            meta['mode']='offline replay'
            report(store.db,out,meta)
        finally:
            store.close()
        target.rename(out/'replay.sqlite')


def export_waves(db,out,*,owned_since=None):
    since, demo = source_start(db, owned_since)
    # Re-run the decoder to cover 0.4 captures kept as raw frames.
    with (out/'optical.csv').open('x',newline='') as light,(out/'motion.csv').open('x',newline='') as imu:
        o,m=csv.writer(light),csv.writer(imu)
        base=['packet_id','pc_received','device_seconds','subticks','sample_index']
        o.writerow(base+['ppg_signed','stride_byte','A','B','C','D'])
        m.writerow(base+[k+'_counts' for k in strap_sim.AXES])
        for pid,t,b in db.execute("SELECT id,received,raw FROM packets WHERE channel=? ORDER BY id",(p.DATA,)):
            if not _eligible(demo, since, p.DATA, b, t):
                continue
            if len(b) not in (1928,1932) or b[4]!=43:
                continue
            if p.Stream().feed(b)!=[b]:
                raise ValueError('Invalid archived waveform')
            kind,_,v,w=p.metrics(p.DATA,b)
            head=[pid,t,v['sensor_sec'],v['subticks']]
            if kind=='optical':
                if 'A' in w:
                    for i in range(max(len(w[k]) for k in 'ABCD')):
                        lanes = [w[k][i] if i < len(w[k]) else '' for k in 'ABCD']
                        o.writerow(head+[i,'','']+lanes)
                else:
                    o.writerows(head+[i,x,w['aux'][i],'','','',''] for i,x in enumerate(w['ppg']))
            elif kind=='motion':
                m.writerows(head+[i]+[w[k+'_counts'][i] for k in strap_sim.AXES] for i in range(100))


def main():
    os.umask(0o077)
    cli=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    subs=cli.add_subparsers(dest='action',required=True)
    for act in ('simulate','probe','replay','examine','waves'):
        cmd=subs.add_parser(act,allow_abbrev=False)
        cmd.add_argument('--out',type=Path,required=True,help='New directory, never overwritten')
        if act != 'simulate':
            cmd.add_argument('--owned-since', type=float,
                             help='authorized Unix start time, required for history and real replays')
        if act in ('simulate','probe'):
            cmd.add_argument('--seconds',type=int,default=12 if act=='simulate' else 30)
        if act=='simulate':
            cmd.add_argument('--profile',choices=strap_sim.PROFILES,default='full')
            cmd.add_argument('--chunk',type=int,default=97,help='Vendor notification payload bytes, 2–512')
        if act=='probe':
            cmd.add_argument('--device',required=True)
            cmd.add_argument('--mode',choices=('listen','stream','raw','history'),default='listen',
                             help='listen uses standard HR/battery only. Other modes send vendor commands.')
        if act in ('replay','examine','waves'):
            cmd.add_argument('--input',required=True,type=Path)
    args=cli.parse_args()
    if hasattr(args,'seconds') and not 1<=args.seconds<=300:
        cli.error('Choose 1 to 300 seconds')
    if hasattr(args,'chunk') and not 2<=args.chunk<=512:
        cli.error('Choose 2 to 512 bytes')
    if getattr(args, 'owned_since', None) is not None or getattr(args, 'mode', None) == 'history':
        ownership.authorized_start(args.owned_since)
    out=args.out.resolve()
    out.mkdir(mode=0o700,parents=True,exist_ok=False)
    if args.action=='simulate':
        asyncio.run(acquire(out,None,args.profile,args.seconds,'raw',args.chunk))
    elif args.action=='probe':
        asyncio.run(acquire(out,args.device,None,args.seconds,args.mode,owned_since=args.owned_since))
    elif args.action=='replay':
        replay(args.input,out,owned_since=args.owned_since)
    else:
        with closing(archive.readonly(args.input)) as db:
            if args.action=='waves':
                export_waves(db,out,owned_since=args.owned_since)
            else:
                report(db,out,{},owned_since=args.owned_since)


if __name__=='__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit('Interrupted. Review any partial capture.')
    except Exception as exc:
        sys.exit(f'{type(exc).__name__}: {exc}')
