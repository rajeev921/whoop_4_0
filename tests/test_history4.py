import json
from pathlib import Path
import struct
import tempfile
import time
import unittest
from unittest.mock import patch

import archive
import history4
import ownership
import protocol as p


class Guard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = archive.Archive(Path(tmp.name)/'db', 'test')
        self.addCleanup(self.store.close)
        self.db = self.store.db
        self.t = int(time.time())
        self.store.since = self.t - 60
        ownership.initialize(self.db, self.store.since)
        self.assertFalse(history4.Recovery(self.store, {}).active)
        plan = dict(since=self.store.since, cursor=100, limit=200, wrap=3, cleared=0)
        self.db.execute("INSERT INTO meta VALUES ('history4',?)", (json.dumps(plan),))
        self.db.commit()
        self.r = history4.Recovery(self.store, {})

    def start(self):
        r = self.r
        for seq, (code, body) in enumerate([
            (7,b'\x01'+struct.pack('<4I',41,17,4,0)+bytes(54)),
            (11,struct.pack('<I',self.t)+bytes(7)),
            (34,b'\x01'+struct.pack('<8I',0,0,222,100,3,131072,0,0)+bytes(34)),
            (22,b'')]):
            self.assertEqual(r.poll(seq,1+seq*.2,True)[6], code)
            r.receive(p.RESPONSE,p.frame(bytes([36,0,code,seq,1])+body),self.t)
        r.receive(p.DATA,p.frame(bytes([49,0,1])+bytes(37)),self.t)

    def batch(self,n=50,cursor=105,wrap=3,recent=False):
        for i in range(n):
            stamp = self.t-100 if not recent or i<49 else self.t-1
            b = bytes([47,24,0])+struct.pack('<II',i,stamp)+bytes(85)
            self.r.receive(p.DATA,p.frame(b),self.t)
        end=bytes([49,1,2])+bytes(10)+struct.pack('<II',cursor,wrap)+bytes(3)
        self.r.receive(p.DATA,p.frame(end),self.t)

    def test_receipt(self):
        self.start()
        self.batch()
        self.assertEqual(self.r.poll(4,2,True),p.command(23,4,b'\x01'+struct.pack('<II',105,3)))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0],0)
        recovery = history4.Recovery(self.store,{})
        self.assertEqual(recovery.plan['pending'],105)
        recovery.check_range((0,0,222,105,3,131072,0,0))
        self.assertEqual(recovery.plan['cleared'],50)
        self.assertIsNone(recovery.plan['pending'])

    def test_partial(self):
        self.start()
        self.batch(n=49)
        self.assertIsNone(self.r.poll(4,2,True))

    def test_unknown(self):
        self.start()
        self.r.receive(p.DATA,p.frame(bytes([47,88,0])+bytes(93)),self.t)
        self.assertFalse(self.r.active)

    def test_loss(self):
        self.start()
        self.batch()
        self.assertIsNone(self.r.poll(4,2,False))

    def test_repeated(self):
        self.start()
        self.batch(cursor=100)
        self.assertIsNone(self.r.poll(4,2,True))

    def test_wrap(self):
        self.start()
        self.batch(wrap=4)
        self.assertIsNone(self.r.poll(4,2,True))

    def test_boundary(self):
        self.start()
        self.r.plan['limit']=102
        self.batch(recent=True)
        self.assertIsNone(self.r.poll(4,2,True))
        self.assertFalse(history4.Recovery(self.store,{}).active)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0],1)

    def test_commit_failure(self):
        self.start()
        self.batch()
        with patch.object(self.r,'save',side_effect=OSError):
            with self.assertRaises(OSError):
                self.r.poll(4,2,True)

    def test_invalid_clock(self):
        self.r.reply(11,1,bytes(11),self.t)
        self.assertFalse(self.r.active)

    def test_next_start_and_confirmation(self):
        self.start()
        self.batch()
        self.r.poll(4,2,True)
        self.r.receive(p.RESPONSE,p.frame(bytes([36,0,23,0,1])),self.t)
        self.r.receive(p.DATA,p.frame(bytes([49,0,1])+bytes(37)),self.t)
        self.batch(cursor=110)
        self.assertEqual(self.r.poll(5,3,True)[6],23)
        self.assertEqual(self.r.plan['cleared'],50)
        self.assertEqual(self.r.plan['pending'],110)

    def test_unconfirmed(self):
        self.start()
        self.batch()
        self.r.poll(4,2,True)
        self.r.receive(p.DATA,p.frame(bytes([49,0,1])+bytes(37)),self.t)
        self.batch(cursor=110)
        self.assertIsNone(self.r.poll(5,3,True))
        self.assertEqual(self.r.plan['pending'],105)

    def test_end_marker_preserves_final_batch_until_next_position_check(self):
        self.start()
        self.r.plan.update(archive_after=True,limit=102)
        self.batch(recent=True)
        self.assertEqual(self.r.poll(4,2,True)[6],23)
        self.r.receive(p.RESPONSE,p.frame(bytes([36,0,23,0,1])),self.t)
        with patch.object(time,'monotonic',return_value=60):
            self.r.receive(p.DATA,p.frame(bytes([49,0,3])+bytes(37)),self.t)
        self.assertEqual(self.r.state['historyStatus'],'Waiting for next backfill')
        self.assertEqual(self.r.retry_at,360)
        self.assertEqual(self.r.plan['pending'],105)
        self.assertEqual(self.r.plan.get('backedUp',0),0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0],1)
        self.assertIsNone(self.r.poll(5,360,True))
        fresh = history4.Recovery(self.store,{})
        fresh.check_range((0,0,105,105,3,131072,0,0))
        self.assertIsNone(fresh.plan['pending'])
        self.assertEqual(fresh.plan['backedUp'],1)
        self.assertEqual(fresh.state['historyStatus'],'Waiting for next backfill')
        self.assertEqual(history4.Recovery(self.store,{}).plan['backedUp'],1)

    def test_shorter_complete_chunk(self):
        self.start()
        self.batch(n=40, cursor=104)
        self.assertEqual(self.r.poll(4,2,True)[6],23)
        resume = history4.Recovery(self.store, {})
        resume.check_range((0,0,222,104,3,131072,0,0))
        self.assertEqual(resume.plan['cleared'],40)

    def test_new_requires_readback(self):
        self.start()
        self.r.plan.update(archive_after=True,limit=102)
        self.batch(recent=True)
        with patch.object(self.r,'verify_saved',return_value=False) as read:
            self.assertIsNone(self.r.poll(4,2,True))
            read.assert_called_once()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0],1)
        self.assertFalse(self.r.active)

    def test_new_is_durable_and_replay_safe(self):
        self.start()
        self.r.plan.update(archive_after=True,limit=102)
        self.batch(recent=True)
        self.assertEqual(self.r.poll(4,2,True)[6],23)
        resume = history4.Recovery(self.store,{})
        resume.check_range((0,0,222,100,3,131072,0,0))
        self.assertIsNone(resume.plan['pending'])
        self.r=resume
        self.r.requested=self.r.started=True
        self.r.command=None
        self.batch(recent=True)
        self.assertEqual(self.r.poll(7,3,True)[6],23)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0],1)
        resume=history4.Recovery(self.store,{})
        resume.check_range((0,0,222,105,3,131072,0,0))
        self.assertEqual((resume.plan['backedUp'],resume.plan['cleared']),(1,49))

    def test_missing_transition(self):
        self.start()
        self.r.plan.update(archive_after=True,limit=102)
        self.batch()
        self.assertIsNone(self.r.poll(4,2,True))
        self.assertFalse(self.r.active)

    def test_unexpected_old_after_cutoff(self):
        self.start()
        self.r.plan.update(archive_after=True,limit=100,backedUp=50)
        self.batch()
        self.assertIsNone(self.r.poll(4,2,True))

    def test_timeout_never_resends_receipt(self):
        self.start()
        self.batch()
        self.assertEqual(self.r.poll(4,2,True)[6],23)
        self.assertIsNone(self.r.poll(5,20,True))
        self.assertFalse(self.r.active)
        self.assertTrue(self.r.retry_at)

    def test_confirm_short_v24_page_count(self):
        self.start()
        self.batch(n=9,cursor=101)
        self.assertEqual(self.r.poll(4,2,True)[6],23)
        resume=history4.Recovery(self.store,{})
        resume.check_range((0,0,222,101,3,131072,0,0))
        self.assertEqual(resume.plan['cleared'],9)

    def test_compare_old_event_page(self):
        self.start()
        for i in range(50):
            self.r.receive(p.DATA,p.frame(bytes([48,i,7,0])+struct.pack('<I',self.t-100)+bytes(4)),self.t)
        self.batch(n=0,cursor=113)
        self.assertEqual(self.r.poll(4,2,True)[6],23)
        resume=history4.Recovery(self.store,{})
        resume.check_range((0,0,222,113,3,131072,0,0))
        self.assertEqual(resume.plan['cleared'],0)

    def test_event_page_must_be_old(self):
        self.start()
        self.r.receive(p.DATA,p.frame(bytes([48,3,7,0])+struct.pack('<I',self.t)+bytes(4)),self.t)
        self.batch(n=0,cursor=113)
        self.assertIsNone(self.r.poll(4,2,True))

    def test_mixed_older_block(self):
        self.start()
        self.r.receive(p.DATA,p.frame(bytes([48,3,7,0])+struct.pack('<I',self.t-100)+bytes(4)),self.t)
        self.batch(n=31,cursor=106)
        self.assertEqual(self.r.poll(4,2,True)[6],23)
        resume=history4.Recovery(self.store,{})
        resume.check_range((0,0,222,106,3,131072,0,0))
        self.assertEqual(resume.plan['cleared'],31)

    def test_event_block_larger_than_payload(self):
        self.start()
        self.r.receive(p.DATA,p.frame(bytes([48,3,7,0])+struct.pack('<I',self.t-100)+bytes(4)),self.t)
        self.batch(n=0,cursor=114)
        self.assertIsNone(self.r.poll(4,2,True))

    def test_new_events_match_separate_archive(self):
        self.start()
        self.r.plan.update(archive_after=True,limit=102)
        event=p.frame(bytes([48,3,7,0])+struct.pack('<I',self.t-1)+bytes(4))
        self.r.receive(p.DATA,event,self.t)
        self.batch(recent=True)
        self.assertEqual(self.r.poll(4,2,True)[6],23)
        self.assertEqual(self.db.execute("SELECT raw FROM history_aux").fetchone()[0],event)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0],1)

    def test_replay_different_end_does_not_confirm(self):
        self.start()
        self.batch(n=31,cursor=104)
        self.assertIsNone(self.r.poll(4,2,True))
        self.assertIsNotNone(self.r.retry_at)
        retry=history4.Recovery(self.store,{},self.r.replay)
        self.r=retry
        self.start()
        self.batch(n=31,cursor=105)
        self.assertIsNone(self.r.poll(4,2,True))

    def test_identical_replay_from_checked_range(self):
        self.start()
        self.batch(n=31,cursor=104)
        self.assertIsNone(self.r.poll(4,2,True))
        self.r=history4.Recovery(self.store,{},self.r.replay)
        self.start()
        self.batch(n=31,cursor=104)
        self.assertEqual(self.r.poll(4,2,True)[6],23)

    def test_post_start_recheck_and_backoff(self):
        self.start()
        self.r.plan.update(archive_after=True,limit=99,backedUp=10)
        self.batch(n=31,cursor=104)
        with patch.object(time,'monotonic',return_value=50):
            self.assertIsNone(self.r.poll(4,2,True))
        self.assertEqual(self.r.retry_at,53)
        self.assertIsNone(self.r.plan.get('pending'))
        self.r=history4.Recovery(self.store,{},self.r.replay)
        self.start()
        self.r.plan.update(archive_after=True,limit=99,backedUp=10)
        self.batch(n=30,cursor=104)
        with patch.object(time,'monotonic',return_value=53):
            self.assertIsNone(self.r.poll(4,2,True))
        self.assertEqual(self.r.retry_at,83)
        self.assertIsNone(self.r.plan.get('pending'))

    def test_large_verified_current_page(self):
        for i in range(2):
            self.start()
            self.r.plan.update(archive_after=True,limit=99,backedUp=10)
            for n in range(17):
                event = p.frame(bytes([48,n,3,0])+struct.pack('<I',self.t-1)+bytes(4))
                self.r.receive(p.DATA,event,self.t)
            for n in range(54):
                b = bytes([47,24,0])+struct.pack('<II',n,self.t-1)+bytes(85)
                self.r.receive(p.DATA,p.frame(b),self.t)
            self.batch(n=0,cursor=106)
            result = self.r.poll(4,2,True)
            if not i:
                self.assertIsNone(result)
                self.assertEqual(self.db.execute('select count(*) from packets').fetchone()[0],0)
                self.r=history4.Recovery(self.store,{},self.r.replay)
        self.assertEqual(result[6],23)
        self.assertEqual(self.db.execute('select count(*) from packets').fetchone()[0],54)
        self.assertEqual(self.db.execute('select count(*) from history_aux').fetchone()[0],17)

    def test_large_unknown_count(self):
        self.start()
        self.r.plan.update(archive_after=True,limit=99,backedUp=10)
        self.batch(n=51,cursor=105)
        self.assertIsNone(self.r.poll(4,2,True))
        self.assertFalse(self.r.active)

    def large_batch(self, count=63, pages=7, skip=False):
        self.start()
        self.r.plan.update(archive_after=True,limit=99,backedUp=10)
        for n in range(count):
            number = n + int(skip and n >= 53)
            b = bytes([47,24,0])+struct.pack('<II',number,self.t-1)+bytes(85)
            self.r.receive(p.DATA,p.frame(b),self.t)
        self.batch(n=0,cursor=100+pages)
        return self.r.poll(4,2,True)

    def test_large_replay_and_commit(self):
        self.assertIsNone(self.large_batch())
        self.assertIsNone(self.r.plan.get('pending'))
        self.assertIsNotNone(self.r.replay)
        self.r=history4.Recovery(self.store,{},self.r.replay)
        self.assertEqual(self.large_batch()[6],23)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0],63)

    def test_large_counter_gap(self):
        self.assertIsNone(self.large_batch(skip=True))
        self.assertIsNone(self.r.replay)
        self.assertIn('nonconsecutive',self.r.state['historyStatus'])

    def test_large_limits(self):
        for count,pages in [(61,6),(90,15),(129,14)]:
            with self.subTest(count=count,pages=pages):
                self.r=history4.Recovery(self.store,{})
                self.assertIsNone(self.large_batch(count,pages))
                self.assertIsNone(self.r.replay)
                self.assertFalse(self.r.active)
