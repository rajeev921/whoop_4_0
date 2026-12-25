package local.straplab.phone;

import java.util.Arrays;
import java.util.zip.CRC32;

/** Synthetic wire protocol, no Android, radio, database, or personal readings. */
public final class HistoryReaderTest {
    private static final long MS = 1_798_000_000_000L;
    private static final HistoryReader.Grant ACCESS =
            new HistoryReader.Grant(MS-3600_000,80,100,105,3,0,0);
    private static final int N = HistoryReader.CAPACITY;
    private static final PulseDecoder parser = new PulseDecoder();

    private static void check(boolean pass) {
        if (!pass) throw new AssertionError();
    }

    private static void put(byte[] b, int offset, long value) {
        for (int i=0; i<4; i++) b[offset+i]=(byte)(value >>> (8*i));
    }

    private static byte[] frame(byte[] b) {
        b[0]=(byte)0xaa;
        b[1]=(byte)(b.length-4);
        b[2]=(byte)((b.length-4) >>> 8);
        b[3]=(byte)PulseDecoder.headerCrc(b[1]&255,b[2]&255);
        CRC32 crc=new CRC32();
        crc.update(b,4,b.length-8);
        put(b,b.length-4,crc.getValue());
        return b;
    }

    private static byte[] reply(int code, int seq, int length) {
        byte[] b=new byte[length];
        b[4]=36; b[6]=(byte)code; b[7]=(byte)seq; b[8]=1;
        return b;
    }

    private static void expect(HistoryReader h,int seq,int op,long now) {
        byte[] raw=h.poll(seq,now);
        check(raw != null && raw[6]==op && (raw[5]&255)==seq && parser.frames(raw).size()==1);
    }

    private static void begin(HistoryReader h,int position,long now) {
        begin(h,position,200,now);
    }

    private static void begin(HistoryReader h,int position,int head,long now) {
        begin(h,position,head,3,now);
    }

    private static void begin(HistoryReader h,int position,int head,int wrap,long now) {
        expect(h,254,11,now);
        byte[] clock=reply(11,254,24);
        put(clock,9,MS/1000);
        h.response(frame(clock),MS,now);
        expect(h,255,34,now+200);
        byte[] range=reply(34,255,80);
        put(range,18,head); put(range,22,position); put(range,26,wrap); put(range,30,131072);
        h.response(frame(range),MS,now+250);
        if (h.paused()) return;
        expect(h,0,22,now+400);
        h.response(frame(reply(22,0,13)),MS,now+410);
        start(h,now+430);
    }

    private static void start(HistoryReader h,long now) {
        byte[] b=new byte[48]; b[4]=49; b[6]=1;
        h.data(frame(b),MS,now);
    }

    private static byte[] sample(int n) {
        byte[] b=new byte[104]; b[4]=47; b[5]=24;
        put(b,7,n); put(b,11,MS/1000-1800+n);
        b[21]=75; b[22]=1; b[23]=32; b[24]=3; b[55]=1;
        return frame(b);
    }

    private static void end(HistoryReader h,int position,long now) { end(h,position,3,now); }

    private static void end(HistoryReader h,int position,int wrap,long now) {
        byte[] b=new byte[32]; b[4]=49; b[6]=2;
        put(b,17,position); put(b,21,wrap);
        h.data(frame(b),MS,now);
    }

    private static void batch(HistoryReader h,int n,int stop,long now) {
        for (int i=0;i<n;i++) h.data(sample(i),MS,now);
        end(h,stop,now);
    }

    private static HistoryReader normal() {
        HistoryReader h=new HistoryReader(ACCESS);
        begin(h,100,0);
        batch(h,50,105,600);
        return h;
    }

    private static byte[] commit(HistoryReader h,long now) {
        HistoryReader.Batch b=h.takeBatch();
        check(b != null && h.takeBatch()==null && h.poll(2,now)==null);
        check(b.items.get(b.items.size()-1).channel.equals("history-end"));
        h.verified(b,true,now);
        byte[] receipt=h.poll(2,now);
        check(receipt != null && receipt[6]==23 && receipt[7]==1);
        check(PulseDecoder.u32(receipt,8)==b.stop%N && PulseDecoder.u32(receipt,12)==b.stop/N);
        check(parser.frames(receipt).size()==1 && h.poll(3,now+1000)==null);
        return receipt;
    }

    private static void verifiedOnly() {
        HistoryReader h=normal();
        HistoryReader.Batch b=h.takeBatch();
        check(b.items.size()==51 && b.items.get(0).sensorMs==MS-1800_000
                && b.items.get(0).bpm==75 && b.items.get(0).rr[0]==800);
        h.verified(b,false,700);
        h.verified(b,true,900);
        check(h.paused() && h.poll(3,1000)==null);
        h=normal();
        b=h.takeBatch();
        h.verified(b,true,20_000);
        check(h.paused() && h.poll(3,20_001)==null);
        h=normal();
        b=h.takeBatch();
        h.failed();
        h.verified(b,true,700);
        check(h.poll(3,750)==null);
        h=normal();
        commit(h,700);
        start(h,1800);
        check(h.paused()); // START before confirmed receipt
        h=normal();
        commit(h,700);
        byte[] nack=reply(23,0,13); nack[8]=0;
        h.response(frame(nack),MS,1800);
        check(h.paused());
    }

    private static void phaseBudgets() {
        // A slow but valid transfer leaves the full disk verification budget.
        HistoryReader h = new HistoryReader(ACCESS);
        begin(h,100,0);
        batch(h,50,105,15_000);
        HistoryReader.Batch b = h.takeBatch();
        check(b != null && !b.hasRecentPulse(MS));
        check(h.poll(2,29_000) == null);
        check(h.verified(b,true,29_990));
        check(!h.verified(b,true,30_000)); // duplicate callback cannot extend time
        expect(h,2,23,30_100);
        check(h.poll(3,30_101) == null);
        h.response(frame(reply(23,0,13)),MS,44_900);
        start(h,59_000);
        batch(h,50,110,73_000);
        check(h.waitingForSave());

        h = normal();
        b = h.takeBatch();
        check(!h.verified(b,true,15_601)); // 15 s after end marker
        check(h.paused() && h.poll(2,15_602) == null);

        h = normal();
        b = h.takeBatch();
        check(!h.verified(normal().takeBatch(),true,700)); // wrong session
        check(h.verified(b,true,800));
        check(h.poll(2,15_801) == null && h.paused());

        h = new HistoryReader(ACCESS);
        begin(h,100,0);
        h.data(sample(0),MS,15_400);
        h.data(sample(1),MS,15_431); // records never renew the body deadline
        check(h.paused() && h.takeBatch() == null && h.poll(2,15_432) == null);
    }

    private static void pulseEvidence() {
        for (int valid : new int[]{0,1,2,3}) {
            HistoryReader h = new HistoryReader(ACCESS);
            begin(h,100,0);
            for (int i=0; i<10; i++) {
                byte[] raw = sample(i);
                put(raw,11,MS/1000 - 9 + i);
                if (i >= valid) raw[55] = 0;
                h.data(frame(raw),MS,500);
            }
            end(h,101,550);
            HistoryReader.Batch b = h.takeBatch();
            check(b.hasRecentPulse(MS) == (valid >= 3));
            check(!b.hasRecentPulse(MS + 60_000));
            check(!b.hasRecentPulse(MS - 60_000));
        }
    }

    private static void interruptedAndIrregular() {
        HistoryReader h=normal();
        commit(h,700);
        h.response(frame(reply(23,0,13)),MS,2000);
        start(h,2010);
        batch(h,50,110,2100);
        commit(h,2200);
        h.response(frame(reply(23,0,13)),MS,3400);
        start(h,3500);
        batch(h,27,114,3600);
        check(h.takeBatch()==null && h.poll(3,5500)==null);
        begin(h,110,6700);
        batch(h,27,114,7300);
        commit(h,7400);
        HistoryReader.Grant newer=new HistoryReader.Grant(ACCESS.since,80,100,105,3,110,114);
        for (int cursor : new int[]{110,114}) {
            h=new HistoryReader(newer);
            begin(h,cursor,0);
            batch(h,10,cursor+1,600);
            commit(h,650);
        }
        h=new HistoryReader(newer);
        begin(h,113,0);
        check(h.paused());
        h=new HistoryReader(ACCESS);
        begin(h,105,0);
        batch(h,100,115,600);
        check(h.takeBatch()==null);
        begin(h,105,3700);
        batch(h,100,115,4300);
        commit(h,4500);
    }

    private static void invalid() {
        HistoryReader h=new HistoryReader(ACCESS);
        begin(h,101,0);
        check(h.paused());
        h=new HistoryReader(ACCESS);
        begin(h,100,101,0);
        batch(h,50,105,600);
        check(h.paused() && h.takeBatch()==null);
        h=new HistoryReader(ACCESS);
        expect(h,0,11,0);
        byte[] clock=reply(11,0,24);
        put(clock,9,MS/1000+6);
        h.response(frame(clock),MS,10);
        check(h.paused());
        for (int n=0;n<6;n++) {
            h=new HistoryReader(ACCESS);
            begin(h,100,0);
            byte[] b=sample(0);
            if (n==0) put(b,11,ACCESS.since/1000-1);
            if (n==1) put(b,11,MS/1000+6);
            if (n==2) b[22]=5;
            if (n==3) b[5]=21;
            if (n==4) h.data(b,MS,500);
            h.data(frame(b),MS,510);
            if (n==5) end(h,115,600);
            check(h.paused() && h.poll(5,800)==null && h.takeBatch()==null);
        }
        h=new HistoryReader(ACCESS);
        begin(h,100,0);
        for (int i=0;i<10;i++) if (i!=4) h.data(sample(i),MS,500);
        end(h,101,600);
        check(h.paused() && h.takeBatch()==null);
        h=new HistoryReader(ACCESS);
        begin(h,100,0);
        batch(h,9,101,600);
        check(h.takeBatch()==null);
        begin(h,100,3800);
        batch(h,10,101,4400);
        check(h.takeBatch()==null && h.poll(3,4700)==null);
        begin(h,100,35000);
        batch(h,10,101,35600);
        commit(h,35700);
        h=new HistoryReader(ACCESS);
        begin(h,100,0);
        h.data(sample(0),MS,550);
        for (int i=2;i<=60;i++) h.data(sample(i),MS,550);
        end(h,106,600);
        check(h.paused());
    }

    private static void mixedAndContact() {
        HistoryReader h=new HistoryReader(ACCESS);
        for (int i=0;i<2;i++) {
            long t=i*4000;
            begin(h,100,t);
            byte[] aux=new byte[72]; aux[4]=50; aux[5]=(byte)i;
            put(aux,8,MS/1000-1000);
            h.data(frame(aux),MS,t+450);
            byte[] v25=new byte[84]; v25[4]=47; v25[5]=25;
            put(v25,11,MS/1000-1000);
            h.data(frame(v25),MS,t+460);
            byte[] off=sample(0); off[55]=0;
            h.data(frame(off),MS,t+470);
            end(h,102,t+520);
        }
        HistoryReader.Batch b=h.takeBatch();
        check(b.items.size()==4 && b.items.get(0).sensorMs==0);
        for (HistoryReader.Item item:b.items) check(item.bpm==null && item.rr==null);
    }

    private static HistoryReader.Grant edge(long previous,long next,boolean across) {
        return new HistoryReader.Grant(MS-3600_000,80,N-30,0,3,previous,next,across);
    }

    private static void counterRestart() {
        // Page form from older versions and absolute form are one position.
        HistoryReader.Grant old = new HistoryReader.Grant(MS-3600_000,80,100,105,3,110,114);
        check(old.cursor==3L*N+100 && old.next==3L*N+114 && old.accepts(3L*N+110) && !old.accepts(110));
        check(old.sameArchive(new HistoryReader.Grant(MS-3600_000,3L*N+80,4L*N+5,0,3,0,0,true)));
        for (long[] bad : new long[][]{{80,80,0},{80,100,99},{80,100,115},{4L*N,4L*N+5,0},{80,N-5,4L*N+10}}) {
            try {
                new HistoryReader.Grant(MS-3600_000,bad[0],bad[1],bad[2],3,0,0,true);
                throw new AssertionError("Invalid grant accepted");
            } catch (IllegalArgumentException expected) { }
        }
        // Counters seen on the strap: every wrap number is the newest page's,
        // also on the end of a batch still waiting before the restart.
        {
            HistoryReader h = new HistoryReader(edge(N-13,N-8,true));
            begin(h,N-8,1122,4,0);
            for (int i=0;i<50;i++) h.data(sample(i),MS,550);
            end(h,N-3,4,600);
            HistoryReader.Batch b = h.takeBatch();
            check(b.start==4L*N-8 && b.stop==4L*N-3);
            check(h.verified(b,true,650) && h.poll(2,700)[6]==23);
            h.response(frame(reply(23,0,13)),MS,800);
            start(h,900);
            for (int i=50;i<100;i++) h.data(sample(i),MS,950);
            end(h,2,4,1000);
            b = h.takeBatch();
            byte[] marker = b.items.get(50).raw;
            check(b.start==4L*N-3 && b.stop==4L*N+2 && PulseDecoder.u32(marker,0)==N-3);
            h.verified(b,true,1050);
            byte[] receipt = h.poll(3,1100);
            check(PulseDecoder.u32(receipt,8)==2 && PulseDecoder.u32(receipt,12)==4);
            h.response(frame(reply(23,0,13)),MS,1200);
            start(h,1300);
            for (int i=100;i<150;i++) h.data(sample(i),MS,1350);
            end(h,7,4,1400);
            b = h.takeBatch();
            check(b.stop==4L*N+7);
            marker = b.items.get(50).raw;
            check(PulseDecoder.u32(marker,0)==4L*N+2
                    && Arrays.equals(HistoryReader.span(marker,3),new long[]{4L*N+2,4L*N+7}));
            // The proof stays exact however far the newest page has moved.
            put(marker,29,5);
            check(HistoryReader.span(marker,3)[1]==4L*N+7);
            for (int wrong : new int[]{3,6}) {
                put(marker,29,wrong);
                check(HistoryReader.span(marker,3)==null);
            }
        }
        // Exact edge, then a fresh session from page 0. A lost receipt replays.
        HistoryReader h = new HistoryReader(edge(4L*N-5,4L*N,true));
        begin(h,0,40,4,0);
        for (int i=0;i<50;i++) h.data(sample(i),MS,500);
        end(h,5,4,600);
        check(h.takeBatch().start==4L*N);
        h = new HistoryReader(edge(4L*N-5,4L*N,true));
        begin(h,N-5,40,4,0);
        for (int i=0;i<50;i++) h.data(sample(i),MS,500);
        end(h,0,4,600);
        check(h.takeBatch().stop==4L*N);
        // Skipped wrap, backward, unknown page, and a page outside the buffer.
        for (int[] range : new int[][]{{N-8,200,5},{N-8,200,3},{N-8,200,2},{N-9,200,4},{7,200,4},{N-8,N,3},{N,200,4}}) {
            h = new HistoryReader(edge(N-15,N-8,true));
            begin(h,range[0],range[1],range[2],0);
            check(h.paused() && h.poll(2,500)==null);
        }
        for (int[] stop : new int[][]{{2,3},{2,5},{N,3},{N-3,3},{N-3,5},{N-1,4},{N-8,3},{20,4}}) {
            h = new HistoryReader(edge(N-15,N-8,true));
            begin(h,N-8,200,4,0);
            for (int i=0;i<100;i++) h.data(sample(i),MS,500);
            end(h,stop[0],stop[1],600);
            check(h.paused() && h.takeBatch()==null && h.poll(2,900)==null);
        }
        // An older Mac rejects any end with the next wrap. Keep it on the strap.
        h = new HistoryReader(edge(N-15,N-8,false));
        begin(h,N-8,N-2,3,0);
        batch(h,50,N-3,600);
        check(h.takeBatch().stop==4L*N-3);
        for (int[] stop : new int[][]{{N-8,N-3},{N-3,2}}) {
            h = new HistoryReader(edge(N-15,stop[0],false));
            begin(h,stop[0],200,4,0);
            for (int i=0;i<50;i++) h.data(sample(i),MS,500);
            end(h,stop[1],4,600);
            check(h.paused() && h.takeBatch()==null && h.retryDelay()>300_000);
        }
    }

    private static void framing() {
        PulseDecoder d=new PulseDecoder();
        byte[] raw=new byte[1928]; raw[4]=43; raw[5]=10;
        byte[] padded=Arrays.copyOf(frame(raw),1936);
        for (int i=0;i<7;i++) check(d.frames(Arrays.copyOfRange(padded,i*244,(i+1)*244)).isEmpty());
        check(d.frames(Arrays.copyOfRange(padded,1708,1936)).size()==1);
        check(d.complete() && d.faults()==0);
        byte[] corrupt=sample(0); corrupt[41]++;
        check(d.frames(corrupt).isEmpty() && d.faults()>0);
    }

    // How the last session of a history check ended.
    private static HistoryReader failing() { // the same batch fails its check
        HistoryReader h=new HistoryReader(ACCESS);
        begin(h,100,101,0);
        batch(h,20,102,600);
        check(h.paused() && h.retryDelay()==60_000 && !h.advanced());
        return h;
    }

    private static HistoryReader interrupted() {
        HistoryReader h=new HistoryReader(ACCESS);
        h.failed();
        return h;
    }

    private static HistoryReader confirmed(boolean thenFails) {
        HistoryReader h=normal();
        commit(h,700);
        h.response(frame(reply(23,0,13)),MS,1800);
        check(h.advanced() && !h.paused());
        if (thenFails) {
            start(h,1810);
            batch(h,50,99,1820);
            check(h.paused() && h.reason()==RecorderStats.Count.HEAD_EXCEEDED);
        } else h.failed();
        return h;
    }

    private static HistoryReader newerPages() {
        HistoryReader h=new HistoryReader(ACCESS);
        begin(h,100,107,0);
        batch(h,50,105,600);
        commit(h,700);
        h.response(frame(reply(23,0,13)),MS,1800);
        start(h,1810);
        batch(h,50,110,1900);
        return h;
    }

    private static void hold() {
        final long minute=60_000;
        HistoryHold hold=new HistoryHold();
        check(hold.stopped().isEmpty());
        // A short retry never counts as stopped, nor do single failures far apart.
        hold.ended(failing(),0);
        hold.ended(failing(),minute);
        hold.ended(failing(),2*minute);
        check(hold.stopped().isEmpty());
        hold.ended(confirmed(false),3*minute);
        hold.ended(failing(),60*minute);
        hold.ended(failing(),65*minute);
        check(hold.stopped().isEmpty());
        // The third failure without progress, ten minutes after the first.
        hold.ended(failing(),70*minute);
        check(hold.stopped().equals("check"));
        hold.clear();
        check(hold.stopped().isEmpty());
        // A normal end before newer pages is not the first of three failures.
        hold.ended(newerPages(),0);
        hold.ended(failing(),5*minute);
        hold.ended(failing(),11*minute);
        check(hold.stopped().isEmpty());
        hold.ended(failing(),15*minute);
        check(hold.stopped().equals("check"));
        hold.clear();
        // Two failures are too few, however far apart.
        hold.ended(failing(),71*minute);
        hold.ended(interrupted(),76*minute);
        hold.ended(failing(),82*minute);
        check(hold.stopped().isEmpty());
        // Interrupted tries keep the count going, as the phone never stopped trying.
        hold.ended(failing(),83*minute);
        check(hold.stopped().equals("check"));
        // Failures before a long break say nothing about the tries after it.
        hold.ended(failing(),383*minute);
        hold.ended(failing(),384*minute);
        hold.ended(failing(),385*minute);
        check(hold.stopped().isEmpty());
        for (int i=386;i<=393;i++) hold.ended(failing(),i*minute);
        check(hold.stopped().equals("check"));
        // An interruption is no progress. A confirmed batch is.
        hold.ended(interrupted(),394*minute);
        check(hold.stopped().equals("check"));
        // A session that confirms a batch and then fails starts a new count.
        hold.ended(confirmed(true),395*minute);
        check(hold.stopped().isEmpty());
        hold.ended(failing(),399*minute);
        hold.ended(failing(),405*minute-1);
        check(hold.stopped().isEmpty());
        hold.ended(failing(),405*minute);
        check(hold.stopped().equals("check"));
        HistoryReader done=new HistoryReader(ACCESS);
        begin(done,100,100,0);
        hold.ended(done,406*minute);
        check(done.reason()==RecorderStats.Count.CAUGHT_UP && hold.stopped().isEmpty());
        // A copy the phone could not verify, and an unknown position.
        for (int i=0;i<=10;i++) {
            HistoryReader h=normal();
            h.verified(h.takeBatch(),false,700);
            hold.ended(h,(500+i)*minute);
            check(hold.stopped().equals(i<10 ? "" : "check"));
        }
        hold=new HistoryHold();
        for (int i=0;i<=20;i++) {
            HistoryReader h=new HistoryReader(ACCESS);
            begin(h,150,160,0);
            check(h.reason()==RecorderStats.Count.RANGE_CHANGED && !h.needsNewerMac());
            hold.ended(h,i*30_000);
            check(hold.stopped().equals(i<20 ? "" : "position"));
        }
        // An older Mac cannot take this batch at all, so waiting is pointless.
        HistoryReader old=new HistoryReader(edge(N-15,N-8,false));
        begin(old,N-8,200,4,0);
        for (int i=0;i<50;i++) old.data(sample(i),MS,500);
        end(old,N-3,4,600);
        old.failed(); // a later interrupt must not hide the cause
        check(old.needsNewerMac());
        hold=new HistoryHold();
        hold.ended(old,0);
        check(hold.stopped().equals("mac"));
        hold.ended(confirmed(false),minute);
        check(hold.stopped().isEmpty());
    }

    // The strap falls silent after its last batch. That used to count as a
    // failed transfer and started another one 30 seconds later, all day long.
    private static byte[] burst(int index, long second) {
        byte[] b=new byte[84]; b[4]=47; b[5]=25;
        put(b,7,index); put(b,11,MS/1000-1800+second);
        return frame(b);
    }

    /** 38 counted records and 12 of layout 25, whose burst restarts after six. */
    private static void bursts(HistoryReader h,int second,int wait,long now) {
        for (int i=0;i<38;i++) h.data(sample(i),MS,now);
        for (int i=0;i<12;i++) h.data(burst(i < 6 ? 19413+i : second+i-6,i < 6 ? i : i+wait-1),MS,now);
        end(h,105,now);
    }

    private static void brokenBurst() {
        // A burst that starts early is stored after two equal reads.
        HistoryReader h=new HistoryReader(ACCESS);
        begin(h,100,0);
        bursts(h,19425,7,600);
        check(!h.paused() && h.takeBatch() == null && h.poll(2,3_599) == null);
        begin(h,100,3_700);
        bursts(h,19426,7,4_300); // another body
        check(!h.paused() && h.takeBatch() == null && h.poll(2,34_299) == null);
        begin(h,100,34_400);
        bursts(h,19426,7,35_000);
        check(h.takeBatch().items.size() == 51);
        for (int second : new int[]{19418,19378,19480,0x10000}) {
            h=new HistoryReader(ACCESS);
            begin(h,100,0);
            bursts(h,second,1,600);
            check(h.paused() && h.reason() == RecorderStats.Count.OTHER_INVALID);
        }
        check(HistoryReader.step(sample(5),sample(6)) == 1 && HistoryReader.step(sample(5),sample(7)) == 0);
        check(HistoryReader.step(burst(18252,0),burst(19413,1116)) == 1161);
        check(HistoryReader.step(burst(65060,0),burst(725,1154)) == 1201);
        check(HistoryReader.step(burst(0xffff,0),burst(0,1)) == 1);
        check(HistoryReader.step(burst(100,0),burst(2301,3014)) == 2201); // the strap logged nothing in between
        check(HistoryReader.step(burst(100,0),burst(1300,1100)) == 0);
        check(HistoryReader.step(burst(100,0),burst(100,0)) == 0);
        check(HistoryReader.step(burst(100,0),burst(102,0)) == 0 && HistoryReader.step(burst(100,0),burst(102,1)) == 2);
        check(HistoryReader.step(burst(19452,39),burst(19413,1)) == -39 && HistoryReader.step(burst(14,39),burst(0xffe7,2)) == -39);
        check(HistoryReader.step(burst(19452,39),burst(19412,1)) == 0 && HistoryReader.step(burst(19452,39),burst(19413,9)) == 0);
        // The real case: the end of a burst, then the whole burst once more.
        h=new HistoryReader(ACCESS);
        for (int read=0;read<2;read++) {
            begin(h,100,read*3_700);
            for (int i=28;i<78;i++) h.data(burst(19413+i%40,i%40*31504/32768),MS,read*3_700+600);
            end(h,105,read*3_700+600);
            HistoryReader.Batch b=h.takeBatch();
            check(!h.paused() && (b != null) == (read == 1) && (b == null || b.items.size() == 51));
        }
        // A lost record looks like a small break. The next read has it again.
        h=new HistoryReader(ACCESS);
        long[] at={0,3_700,34_400};
        for (int read=0;read<3;read++) {
            begin(h,100,at[read]);
            for (int i=0;i<38;i++) h.data(sample(i),MS,at[read]+600);
            for (int i=0;i<12;i++) if (read != 0 || i != 3) h.data(burst(19413+i,i),MS,at[read]+600);
            end(h,105,at[read]+600);
            HistoryReader.Batch b=h.takeBatch();
            check(!h.paused() && (b != null) == (read == 2) && (b == null || b.items.size() == 51));
        }
    }

    private static void silentEnd() {
        for (int left : new int[]{0,1,14,15}) {
            HistoryReader h=new HistoryReader(ACCESS);
            begin(h,100,105+left,0);
            batch(h,50,105,600);
            commit(h,700);
            h.response(frame(reply(23,0,13)),MS,1800);
            check(h.advanced() && h.paused() == (left == 0));
            h.checkTimeout(16_800);
            check(h.paused() == (left == 0));
            h.checkTimeout(16_801);
            check(h.paused() && h.retryDelay() == (left <= 14 ? 300_000 : 30_000));
            check(h.reason() == (left <= 14 ? RecorderStats.Count.CAUGHT_UP
                    : RecorderStats.Count.PHASE_TIMEOUT));
        }
        // The strap goes on with pages newer than the checked head. After a saved
        // batch that is the normal end, and nothing of it is taken or confirmed.
        HistoryReader h=newerPages();
        check(h.paused() && h.advanced() && h.retryDelay()==300_000 && h.takeBatch()==null && h.poll(3,2000)==null);
        check(h.reason()==RecorderStats.Count.HEAD_EXCEEDED);
        // As the first batch, or far beyond, it is still not trusted.
        h=new HistoryReader(ACCESS);
        begin(h,100,103,0);
        batch(h,50,105,600);
        check(h.paused() && !h.advanced() && h.retryDelay()==60_000);
        h=new HistoryReader(ACCESS);
        begin(h,100,107,0);
        batch(h,50,105,600);
        commit(h,700);
        h.response(frame(reply(23,0,13)),MS,1800);
        start(h,1810);
        batch(h,50,120,1900);
        check(h.paused() && h.retryDelay()==60_000);
        // Silence before the first saved batch stays a failure, however little is left.
        h=new HistoryReader(ACCESS);
        begin(h,100,101,0);
        h.checkTimeout(20_000);
        check(h.paused() && h.retryDelay()==30_000 && !h.advanced());
        // So does silence in the middle of a batch.
        h=new HistoryReader(ACCESS);
        begin(h,100,110,0);
        batch(h,50,105,600);
        commit(h,700);
        h.response(frame(reply(23,0,13)),MS,1800);
        start(h,1810);
        h.checkTimeout(30_000);
        check(h.paused() && h.retryDelay()==30_000 && h.advanced());
    }

    private static void counters() {
        RecorderStats stats = new RecorderStats(0);
        HistoryReader h = new HistoryReader(ACCESS, stats);
        begin(h,100,100,0);
        check(h.paused() && h.retryDelay()==300_000);
        h = new HistoryReader(ACCESS, stats);
        begin(h,100,101,0);
        batch(h,20,102,600);
        check(h.paused() && h.retryDelay()==60_000 && h.takeBatch()==null && h.poll(2,700)==null);
        h = new HistoryReader(ACCESS, stats);
        begin(h,100,0);
        batch(h,9,101,600);
        check(!h.paused() && h.takeBatch()==null && h.poll(2,700)==null);
        h.failed(RecorderStats.Count.SESSION_TIMEOUT);
        h = new HistoryReader(ACCESS, stats);
        begin(h,100,0);
        h.checkTimeout(20_000);
        h.failed(); // a later interrupt must not double count a timed-out attempt
        h = new HistoryReader(ACCESS, stats);
        begin(h,100,0);
        batch(h,10,101,600);
        check(!h.verified(h.takeBatch(),false,700) && h.poll(2,900)==null);
        RecorderStats.Sample result = stats.sample(21_000);
        check(result.get(RecorderStats.Count.HISTORY)==5);
        check(result.get(RecorderStats.Count.CAUGHT_UP)==1);
        check(result.get(RecorderStats.Count.HEAD_EXCEEDED)==1);
        check(result.get(RecorderStats.Count.REPLAY)==1);
        check(result.get(RecorderStats.Count.SESSION_TIMEOUT)==1);
        check(result.get(RecorderStats.Count.PHASE_TIMEOUT)==1);
        check(result.get(RecorderStats.Count.INTERRUPTED)==0);
        check(result.get(RecorderStats.Count.UNVERIFIED)==1);
    }

    public static void main(String[] args) {
        counters();
        silentEnd();
        brokenBurst();
        verifiedOnly();
        phaseBudgets();
        pulseEvidence();
        interruptedAndIrregular();
        invalid();
        mixedAndContact();
        counterRestart();
        framing();
        hold();
        System.out.println("HistoryReader tests passed");
    }
}
