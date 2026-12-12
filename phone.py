"""Import local foreground Heart Rate Service sessions, transactionally and idempotently."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import time
from protocol import HR, metrics
import ownership


def merge(path, file):
    file=Path(file)
    if file.stat().st_size>8_000_000:
        raise ValueError('Session exceeds 8 MB')
    data=json.loads(file.read_text(encoding='utf8'))
    if not isinstance(data,dict) or data.get('format')!='strap-phone-1':
        raise ValueError('Choose a Pocket JSON export')
    rows=data.get('rows')
    start=data.get('start')
    if not isinstance(rows,list) or not 1<=len(rows)<=50000 or type(start)!=int:
        raise ValueError('Invalid session header')
    if not 1577836800000<=start<=int(time.time()*1000)+300000:
        raise ValueError('Check phone clock')
    previous=start
    inserted=0
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+'?mode=rw',uri=True)) as db:
        with db:
            identity=db.execute("SELECT v FROM meta WHERE k='device'").fetchone()
            if not identity or identity[0]=='demo':
                raise ValueError('Choose an existing personal archive')
            since = ownership.cutoff(db)
            if since and start / 1000 < since:
                raise ValueError('Phone session predates this archive')
            for row in rows:
                if not isinstance(row,list) or len(row)!=2:
                    raise ValueError('Invalid row')
                ms,hexdata=row
                if type(ms)!=int or not previous<=ms<=start+7260000 or ms>time.time()*1000+300000:
                    raise ValueError('Invalid timestamp')
                previous=ms
                if not isinstance(hexdata,str) or len(hexdata)>1024:
                    raise ValueError('Invalid measurement')
                raw=bytes.fromhex(hexdata)
                _,_,values,_=metrics(HR,raw)
                uid=hashlib.sha256(b'phone:' + ms.to_bytes(8,'big') + raw).digest()
                cur=db.execute("""INSERT OR IGNORE INTO packets
                    (received,t,kind,channel,raw,vals,wave,fingerprint)
                    VALUES(?,?,'phone',?,?,?,'{}',?)""",
                    (ms/1000,ms/1000,HR,raw,json.dumps(values),uid))
                inserted+=cur.rowcount
    return inserted
