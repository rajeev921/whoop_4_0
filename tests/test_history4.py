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
import pixel_sync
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

    def test_refuse_new_end_beyond_checked_head(self):
        self.start()
        self.r.checked_head = 101
        self.batch(n=50, cursor=105)
        self.assertIsNone(self.r.poll(4, 2, True))
        self.assertIsNone(self.r.plan.get('pending'))

    def test_post_boundary_short_page_replay_and_missing_frame(self):
        self.start()
        self.r.plan.update(archive_after=True, limit=99, backedUp=10)
        for i in range(9):
            body = bytes([47,24,0])+struct.pack('<II',i,self.t-1)+bytes(85)
            self.r.receive(p.DATA, p.frame(body), self.t)
        self.batch(n=0, cursor=101)
        self.assertIsNone(self.r.poll(4, 2, True))
        self.assertIsNotNone(self.r.replay)
        self.r = history4.Recovery(self.store, {}, self.r.replay)
        self.start()
        self.r.plan.update(archive_after=True, limit=99, backedUp=10)
        for i in range(10):
            body = bytes([47,24,0])+struct.pack('<II',i,self.t-1)+bytes(85)
            self.r.receive(p.DATA, p.frame(body), self.t)
        self.batch(n=0, cursor=101)
        self.assertIsNone(self.r.poll(4, 2, True))
        self.assertIsNone(self.r.plan.get('pending'))
        self.r = history4.Recovery(self.store, {})
        self.start()
        self.r.plan.update(archive_after=True, limit=99, backedUp=10)
        for i in range(10):
            if i != 4:
                body = bytes([47,24,0])+struct.pack('<II',i,self.t-1)+bytes(85)
                self.r.receive(p.DATA, p.frame(body), self.t)
        self.batch(n=0, cursor=101)
        self.assertIsNone(self.r.poll(4, 2, True))
        self.assertEqual(self.r.state['historyStatus'], 'Paused · nonconsecutive history records')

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

    def test_partial_new_page_rolls_back_events_and_preserves_live_rows(self):
        self.start()
        self.r.plan.update(archive_after=True, limit=99, backedUp=10)
        self.r.save()
        self.db.execute("INSERT INTO meta VALUES('pending-live','keep')")
        event = p.frame(bytes([48,3,7,0])+struct.pack('<I',self.t-1)+bytes(4))
        self.r.receive(p.DATA, event, self.t)
        for i in range(10):
            body = bytes([47,24,0])+struct.pack('<II',i,self.t-10+i)+bytes(85)
            self.r.receive(p.DATA, p.frame(body), self.t)
        self.batch(n=0, cursor=101)
        add = self.store.add
        attempted = []

        def fail_fourth(*args):
            attempted.append(1)
            return 'unsupported' if len(attempted) == 4 else add(*args)

        with patch.object(self.store, 'add', side_effect=fail_fourth):
            self.assertIsNone(self.r.poll(4,2,True))
        self.assertEqual(len(attempted), 4)
        self.assertFalse(self.db.in_transaction)
        self.assertFalse(self.r.active)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0], 0)
        self.assertFalse(self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='history_aux'").fetchone())
        self.assertIsNone(history4.Recovery(self.store, {}).plan.get('pending'))
        self.assertEqual(self.db.execute(
            "SELECT v FROM meta WHERE k='pending-live'").fetchone()[0], 'keep')

    def test_new_page_and_pending_cursor_commit_together(self):
        self.start()
        self.r.plan.update(archive_after=True, limit=102)
        self.batch(recent=True)
        with patch.object(self.r, '_write_plan', side_effect=OSError):
            with self.assertRaises(OSError):
                self.r.poll(4,2,True)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0], 0)
        self.assertIsNone(self.r.plan.get('pending'))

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

    def burst_batch(self, second, wait=7, lost=None):
        """38 counted records and 12 of layout 25, whose burst restarts after six."""
        self.start()
        self.r.plan.update(archive_after=True, limit=99, backedUp=10)
        for n in range(38):
            self.r.receive(p.DATA, p.frame(bytes([47,24,0])+struct.pack('<II',n,self.t-50+n)+bytes(85)), self.t)
        for n in range(12):
            if n == lost:
                continue
            index = 19413 + n if n < 6 else second + n - 6
            stamp = self.t - 40 + n + (wait - 1) * (n > 5)
            self.r.receive(p.DATA, p.frame(bytes([47,25,0])+struct.pack('<II',index,stamp)+bytes(65)), self.t)
        self.batch(n=0, cursor=105)
        return self.r.poll(4, 2, True)

    def test_early_burst_needs_two_equal_reads(self):
        self.assertIsNone(self.burst_batch(19425))
        self.assertIsNone(self.r.plan.get('pending'))
        self.assertIsNotNone(self.r.replay)
        self.r = history4.Recovery(self.store, {}, self.r.replay)
        self.assertIsNone(self.burst_batch(19426))  # another body
        self.r = history4.Recovery(self.store, {}, self.r.replay)
        self.assertEqual(self.burst_batch(19426)[6], 23)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0], 50)
        self.assertIsNone(self.db.execute("SELECT 1 FROM meta WHERE k='history_hold'").fetchone())

    def repeated_burst(self):
        """The real case: the end of a burst, then the same burst once more.

        A regular 50 records, so only the break asks for the second read.
        """
        self.start()
        self.r.plan.update(archive_after=True, limit=99, backedUp=10)
        for n in [*range(28, 40), *range(38)]:
            self.r.receive(p.DATA, p.frame(bytes([47,25,0])+struct.pack('<II',19413+n,self.t-50+n*31504//32768) + bytes(65)), self.t)
        self.batch(n=0)
        return self.r.poll(4, 2, True)

    def test_repeated_burst_is_saved_once(self):
        self.assertIsNone(self.repeated_burst())
        self.r = history4.Recovery(self.store, {}, self.r.replay)
        self.assertEqual(self.repeated_burst()[6], 23)
        self.assertEqual(self.r.plan['pendingNew'], 50)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0], 40)

    def test_lost_burst_record_is_never_confirmed_from_one_read(self):
        # A lost record looks like a small break. The next read has it again.
        for lost, end in ((3, False), (None, False), (None, True)):
            command = self.burst_batch(19419, 1, lost)
            self.assertEqual(command is not None and command[6] == 23, end)
            if not end:
                self.assertIsNone(self.r.plan.get('pending'))
                self.r = history4.Recovery(self.store, {}, self.r.replay)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0], 50)

    def first_start(self, positions=(0, 0, 222, 100, 3, 131072, 0, 0)):
        """A new owner without any saved position."""
        with self.db:
            self.db.execute("DELETE FROM meta WHERE k='history4'")
            self.db.execute("INSERT OR REPLACE INTO meta VALUES('history_enroll',?)", (str(self.store.since),))
        self.r = history4.Recovery(self.store, {})
        for seq, (code, body) in enumerate([
                (7, b'\x01'+struct.pack('<4I', 41, 17, 4, 0)+bytes(54)), (11, struct.pack('<I', self.t)+bytes(7)),
                (34, b'\x01'+struct.pack('<8I', *positions)+bytes(34)), (22, b'')]):
            command = self.r.poll(seq, 1+seq*.2, True)
            if command is None:
                return
            self.assertEqual(command[6], code)
            self.r.receive(p.RESPONSE, p.frame(bytes([36, 0, code, seq, 1])+body), self.t)
        self.r.receive(p.DATA, p.frame(bytes([49, 0, 1])+bytes(37)), self.t)

    def saved(self, key):
        return self.db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()

    def fill(self, first, count=50):
        for n in range(count):
            self.r.receive(p.DATA, p.frame(bytes([47, 24, 0])+struct.pack('<II', n, first+n)+bytes(85)), self.t)
        self.batch(n=0)

    def test_first_start_saves_from_the_oldest_unread_page(self):
        self.first_start()
        self.assertIsNone(self.saved('history_enroll'))
        plan = json.loads(self.saved('history4')[0])
        self.assertEqual([plan[k] for k in ('limit', 'cursor', 'wrap', 'pending', 'backedUp', 'archive_after')],
                         [99, 100, 3, None, 0, True])
        self.fill(self.t-55)
        self.assertEqual(self.r.poll(4, 2, True), p.command(23, 4, b'\x01'+struct.pack('<II', 105, 3)))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM packets WHERE kind='history'").fetchone(), (50,))
        self.assertEqual(self.r.plan['pending'], 105)

    def ended(self):
        self.assertIsNone(self.r.poll(4, 2, True))
        self.assertFalse(self.r.active)
        plan = json.loads(self.saved('history4')[0])
        self.assertEqual([plan.get(k) for k in ('finished', 'older', 'pending', 'backedUp', 'cleared')],
                         [True, True, None, 0, 0])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM packets').fetchone(), (0,))
        # The phone link must not take the strap for it again, now or after a hold.
        for later in (0, 7*3600, 30*86400):
            self.assertFalse(pixel_sync._history_available(self.db, self.t+later))
        state = {}
        again = history4.Recovery(self.store, state)
        self.assertFalse(again.active or again.retry_due(1e9))
        with self.db:  # as first_run.py does when the owner asks once more
            self.db.execute("DELETE FROM meta WHERE k='history4'")
            self.db.execute("INSERT INTO meta VALUES('history_enroll',?)", (str(self.store.since),))
        self.assertTrue(again.retry_due(1e9+9))
        self.assertIn('before the start date', state['historyStatus'])

    def test_first_start_ends_at_older_readings(self):
        self.first_start()
        self.fill(self.t-70)  # the first ten are from before the collection start
        self.ended()

    def test_first_start_ends_at_older_events(self):
        self.first_start()
        self.r.receive(p.DATA, p.frame(bytes([48, 0, 1, 0])+struct.pack('<I', self.t-70)+bytes(20)), self.t)
        self.fill(self.t-55)
        self.ended()

    def test_later_clock_break_does_not_end_history(self):
        self.first_start()
        self.r.plan['backedUp'] = 9
        self.r.save()
        self.fill(self.t-70)
        self.assertIsNone(self.r.poll(4, 2, True))
        self.assertNotIn('finished', json.loads(self.saved('history4')[0]))
        self.assertTrue(self.saved('history_hold'))

    def test_request_is_seen_during_a_running_connection(self):
        with self.db:
            self.db.execute("DELETE FROM meta WHERE k='history4'")
        idle = history4.Recovery(self.store, {})
        self.assertFalse(idle.active or idle.retry_due(10))
        with self.db:
            self.db.execute("INSERT INTO meta VALUES('history_enroll',?)", (str(self.store.since),))
        self.assertFalse(idle.retry_due(12))
        self.assertTrue(idle.retry_due(16))
        self.assertTrue(history4.Recovery(self.store, {}).active)

    def test_first_start_accepts_an_event_page(self):
        self.first_start((0, 0, 222, 100, 3, 131072, 0, 0))
        for n in range(3):
            self.r.receive(p.DATA, p.frame(bytes([48, n, 1, 0])+struct.pack('<I', self.t-50+n)+bytes(20)), self.t)
        self.batch(n=0, cursor=101)
        for _ in range(2):
            command = self.r.poll(4, 2, True)
            if command:
                break
            replay = self.r.replay
            self.r = history4.Recovery(self.store, {}, replay)
            self.start()
            for n in range(3):
                self.r.receive(p.DATA, p.frame(bytes([48, n, 1, 0])+struct.pack('<I', self.t-50+n)+bytes(20)), self.t)
            self.batch(n=0, cursor=101)
        self.assertEqual(command[6], 23)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM history_aux').fetchone(), (3,))

    def test_first_start_waits_for_a_usable_position(self):
        for positions in ((0, 0, 222, 1, 3, 131072, 0, 0), (0, 0, 5, 9, 0, 131072, 0, 0), (0, 0, 222, 100, 3, 4096, 0, 0)):
            with self.subTest(positions=positions):
                self.first_start(positions)
                self.assertFalse(self.r.active)
                self.assertIsNone(self.saved('history4'))
                self.assertTrue(self.saved('history_enroll'))

    def test_first_start_needs_the_matching_request(self):
        with self.db:
            self.db.execute("DELETE FROM meta WHERE k='history4'")
            self.db.execute("INSERT INTO meta VALUES('history_enroll','1.0')")
        self.assertFalse(history4.Recovery(self.store, {}).active)

    def test_unproven_break_leaves_the_strap_to_the_phone(self):
        for second in (19418, 19378, 19480, 0x10000):  # same, too far back, ahead of its clock, too wide
            with self.subTest(second=second):
                self.r = history4.Recovery(self.store, {})
                self.assertIsNone(self.burst_batch(second, 1))
                self.assertIsNone(self.r.replay)
                self.assertIn('nonconsecutive', self.r.state['historyStatus'])
                self.assertEqual(self.r.state['historyProgress']['rejected'],
                                 dict(layout=25, step=second-19418, seconds=1))
                held = json.loads(self.db.execute("SELECT v FROM meta WHERE k='history_hold'").fetchone()[0])
                self.assertEqual(held['cursor'], self.r.plan['cursor'])

    def test_record_steps(self):
        def step(layout, first, second, seconds):
            return p.record_step(*(p.frame(bytes([47,layout,0])+struct.pack('<II',i,s)+bytes(65))
                                   for i, s in ((first, 1000), (second, 1000 + seconds))))
        for expected, *case in [
                (1, 24, 5, 6, 1), (1, 24, 5, 6, 900), (0, 24, 5, 7, 2), (0, 24, 5, 5, 0),
                (1, 25, 5, 6, 0), (1201, 25, 18252, 19453, 1154), (1161, 25, 18252, 19413, 1116),
                (1201, 25, 65060, 725, 1154), (1, 25, 0xffff, 0, 1), (2201, 25, 100, 2301, 3014),
                (0, 25, 100, 1300, 1100), (0, 25, 100, 102, 0), (2, 25, 100, 102, 1),
                (-39, 25, 19452, 19413, -38), (-39, 25, 14, 0xffe7, -37), (0, 25, 19452, 19412, -38),
                (0, 25, 19452, 19413, -30), (0, 24, 52, 13, -38), (0, 25, 100, 100, -1), (0, 25, 100, 101 + 40, -1), (0, 25, 100, 100, 0), (0, 25, 100, 99, 1), (0, 25, 0xffff, 0x10001, 2)]:
            with self.subTest(case=case):
                self.assertEqual(step(*case), expected)

    def test_new_small_and_event_batches_must_fit_phone_handoff(self):
        for samples, events, pages in [(11, 0, 1), (0, 15, 15), (9, 6, 15)]:
            with self.subTest(samples=samples, events=events, pages=pages):
                self.r = history4.Recovery(self.store, {})
                self.start()
                self.r.plan.update(archive_after=True, limit=99, backedUp=10)
                for n in range(events):
                    body = bytes([48, n, 3, 0]) + struct.pack('<I', self.t-1) + bytes(4)
                    self.r.receive(p.DATA, p.frame(body), self.t)
                for n in range(samples):
                    body = bytes([47, 24, 0]) + struct.pack('<II', n, self.t-1) + bytes(85)
                    self.r.receive(p.DATA, p.frame(body), self.t)
                self.batch(n=0, cursor=100+pages)
                self.assertIsNone(self.r.poll(4, 2, True))
                self.assertEqual(self.r.state['historyProgress']['rejected'],
                                 dict(pages=pages, samples=samples, events=events,
                                      v24=samples, v25=0, repeated=0,
                                      discontinuities=0, wrapChanged=False))
                self.assertEqual(self.r.plan['cursor'], 100)
                self.assertIsNone(self.r.replay)
                self.assertIsNone(self.r.plan.get('pending'))
                self.assertFalse(self.r.active)

    def event_position(self):
        self.r.plan.update(archive_after=True, limit=99, backedUp=10, pending=None)
        self.r.save()
        self.db.execute("""CREATE TABLE history_aux(
            fingerprint BLOB PRIMARY KEY, t INTEGER, received REAL, raw BLOB)""")
        known = p.frame(bytes([50, 0, 2, 0]) + struct.pack('<I', self.t-30) + bytes(56))
        self.db.execute("INSERT INTO history_aux VALUES (?,?,?,?)", (b'old', self.t-30, self.t, known))
        self.db.commit()
        anchor = self.store.path.with_name('reviewed-event-position.json')
        anchor.write_text(json.dumps(self.r.plan))
        anchor.chmod(0o600)
        return anchor

    def event_read(self, seq, fault=None):
        self.r = history4.Recovery(self.store, {}, self.r.replay)
        self.start()
        for i in range(49 if fault == 'short' else 50):
            sn = (i + seq + int(fault == 'skip' and i > 24)) % 256
            stamp = self.t-2
            if i == 25 and fault == 'clock':
                stamp -= 1
            if fault == 'before':
                stamp -= 100
            val = i - 1 if fault == 'duplicate' and i == 25 else i
            if fault == 'changed' and i == 25:
                val = 200
            body = bytes([50, sn, 3 if fault == 'unknown' else 2, int(fault == 'subtype')])
            raw = p.frame(body + struct.pack('<II', stamp, val) + bytes(52))
            if fault == 'crc' and i == 25:
                raw = raw[:-1] + bytes([raw[-1] ^ 1])
            self.r.receive(p.DATA, raw, self.t)
        self.batch(n=int(fault == 'mixed'), cursor=116 if fault == 'end' else 117,
                   wrap=4 if fault == 'wrap' else 3)
        if fault == 'race':
            stale = dict(self.r.plan, backedUp=99)
            self.r.save(stale)
        return self.r.poll(4, 2, fault != 'loss')

    def test_reviewed_mac_event_position_needs_three_matches_and_range_confirmation(self):
        self.event_position()
        for seq in (240, 1):
            self.assertIsNone(self.event_read(seq))
            self.assertIsNotNone(self.r.retry_at)
            self.assertIsNone(self.r.plan['pending'])
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM history_aux").fetchone()[0], 1)
        self.assertEqual(self.event_read(123), p.command(23, 4, b'\x01' + struct.pack('<II', 117, 3)))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM history_aux").fetchone()[0], 51)
        self.assertEqual(self.r.plan['pending'], 117)
        self.assertEqual(self.r.plan['cursor'], 100)
        self.r.receive(p.RESPONSE, p.frame(bytes([36, 0, 23, 0, 1])), self.t)
        self.assertFalse(self.r.active)
        self.assertIsNotNone(self.r.retry_at)
        resumed = history4.Recovery(self.store, {})
        resumed.check_range((0, 0, 222, 117, 3, 131072, 0, 0))
        self.assertEqual(resumed.plan['cursor'], 117)
        self.assertEqual(resumed.plan['backedUp'], 10)
        self.assertIsNone(resumed.plan['pending'])
        self.assertNotIn('pendingEventDigest', resumed.plan)

    def test_event_position_rejects_mismatch_and_stale_grants(self):
        anchor = self.event_position()
        for fault in ('clock', 'before', 'duplicate', 'skip', 'unknown', 'crc', 'changed',
                      'short', 'mixed', 'loss', 'wrap', 'end', 'permission', 'subtype', 'race'):
            with self.subTest(fault=fault):
                self.r = history4.Recovery(self.store, {})
                self.assertIsNone(self.event_read(70))
                self.assertIsNone(self.event_read(140))
                if fault == 'permission':
                    anchor.chmod(0o644)
                self.assertIsNone(self.event_read(210, fault))
                anchor.chmod(0o600)
                self.assertIsNone(self.r.plan.get('pending'))
                self.assertEqual(self.db.execute("SELECT COUNT(*) FROM history_aux").fetchone()[0], 1)
        self.r.save()
        anchor.unlink()
        self.r = history4.Recovery(self.store, {})
        self.assertIsNone(self.event_read(90))
        self.assertIsNone(self.r.replay)

    def test_event_position_failed_independent_read_never_yields_receipt(self):
        self.event_position()
        self.assertIsNone(self.event_read(40))
        self.assertIsNone(self.event_read(100))
        with patch.object(history4.Recovery, 'verify_saved', return_value=False) as verify:
            self.assertIsNone(self.event_read(160))
            verify.assert_called_once()
            self.assertEqual(len(verify.call_args.args[0]), 50)
        self.assertFalse(self.r.active)
        self.assertEqual(self.r.plan['cursor'], 100)
        self.r = history4.Recovery(self.store, {})
        self.r.check_range((0, 0, 222, 100, 3, 131072, 0, 0))
        self.assertIsNone(self.event_read(1, 'changed'))
        self.assertIsNone(self.r.replay)
        self.assertIsNone(self.event_read(2))
        self.assertIsNone(self.event_read(3))
        self.assertEqual(self.event_read(4)[6], 23)

    def test_plan_and_ownership_must_match_at_independent_readback(self):
        self.event_position()
        self.assertIsNone(self.event_read(30))
        self.assertIsNone(self.event_read(80))
        verify = self.r.verify_saved.__func__
        def changed(reader, records, cursor):
            reader.save(dict(reader.plan, backedUp=999))
            self.assertFalse(verify(reader, records, cursor))
            reader.save()
            self.db.execute("UPDATE meta SET v=? WHERE k='collect_since'", (str(self.t-20),))
            self.db.commit()
            return verify(reader, records, cursor)
        with patch.object(history4.Recovery, 'verify_saved', changed):
            self.assertIsNone(self.event_read(140))
        self.assertEqual(self.r.state['historyStatus'], 'Paused · archive verification failed')

    def test_large_limits(self):
        for count,pages in [(61,6),(90,15),(129,14)]:
            with self.subTest(count=count,pages=pages):
                self.r=history4.Recovery(self.store,{})
                self.assertIsNone(self.large_batch(count,pages))
                self.assertIsNone(self.r.replay)
                self.assertFalse(self.r.active)

    def test_failed_receipt_preserves_pending_confirmation(self):
        self.start()
        self.r.plan.update(archive_after=True, limit=99, backedUp=10,
                           pending=105, pendingNew=50, pendingCount=50)
        self.r.save()
        before_plan = dict(self.r.plan)
        self.r.accepted = True
        for i in range(50):
            b = bytes([47, 24, 0]) + struct.pack('<II', i, self.t - 1) + bytes(85)
            self.r.receive(p.DATA, p.frame(b), self.t)
        self.batch(n=0, cursor=110)
        with patch.object(self.store, 'add', return_value='unknown'):
            self.assertIsNone(self.r.poll(4, 2, True))
        self.assertEqual(self.r.plan, before_plan)
        self.assertTrue(self.r.accepted)
        saved = json.loads(self.db.execute("SELECT v FROM meta WHERE k='history4'").fetchone()[0])
        self.assertEqual(saved, before_plan)

    def test_check_range_save_failure_preserves_plan(self):
        # Confirming pending == cursor must not mutate memory if SQLite save fails.
        self.r.plan.update(pending=105, pendingNew=10, pendingCount=50)
        self.r.accepted = True
        self.r.save()
        before = dict(self.r.plan)
        with patch.object(self.r, 'save', side_effect=OSError):
            with self.assertRaises(OSError):
                self.r.check_range((0, 0, 222, 105, 3, 131072, 0, 0))
        self.assertEqual(self.r.plan, before)
        self.assertTrue(self.r.accepted)

        # Clearing an unaccepted pending cursor must also preserve memory if save fails.
        with patch.object(self.r, 'save', side_effect=OSError):
            with self.assertRaises(OSError):
                self.r.check_range((0, 0, 222, 100, 3, 131072, 0, 0))
        self.assertEqual(self.r.plan, before)
