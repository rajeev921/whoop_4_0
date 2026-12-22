package local.straplab.phone;

import java.util.ArrayList;
import org.json.JSONObject;
import local.straplab.phone.RecorderStats.Count;

/** No radio, disk, live data or Android service is required. */
public final class RecorderStatsTest {
    private static void check(boolean ok) {
        if (!ok) throw new AssertionError();
    }

    private static void put(byte[] raw, int pos, long value) {
        for (int i=0; i<4; i++) raw[pos+i] = (byte)(value >>> (8*i));
    }

    private static byte[] frame(int revision, long index, long time) {
        int offset = revision == 0 ? 6 : 11;
        byte[] raw = new byte[28];
        if (revision != 0) put(raw, 7, index);
        put(raw, offset, time / 32768);
        raw[offset+4] = (byte)time;
        raw[offset+5] = (byte)((time >>> 8) & 127);
        return raw;
    }

    private static void triplet(RecorderStats stats, long now, int i) {
        long clock = 1_798_000_000L * 32768 + 31500L * i;
        for (int rev : new int[]{0,10,11})
            stats.frame(now,rev,frame(rev,0xfffffff0L + i,clock));
    }

    private static void policy() {
        RecorderStats stats = new RecorderStats(0);
        LiveGuard guard = new LiveGuard(0,0,stats);
        guard.startBursts(0);
        stats.priority(0,true,true);
        int[] requests = new int[2];
        for (int i=0;i<32;i++) {
            long now = i*961L + (i==25 ? 945 : 0);
            guard.expectCompact(now);
            guard.burst(now,10);
            guard.burst(now,11);
            triplet(stats,now,i);
            guard.radio(now,0,false,
                () -> { requests[0]++; stats.priority(now,true,true); return true; },
                () -> { requests[1]++; stats.priority(now,false,true); return true; });
        }
        RecorderStats.Sample s=stats.sample(31*961);
        check(s.get(Count.MATCHED)==32);
        check(s.get(Count.LATE_COMPACT)==1 && s.get(Count.LATE_MOTION)==1 && s.get(Count.LATE_OPTICAL)==1);
        check(s.get(Count.BREAK_MOTION)==0 && s.get(Count.BREAK_OPTICAL)==0);
        check(s.get(Count.LATCH_COMPACT)==1 && s.get(Count.LATCH_MOTION)==0);
        // The shipping guard still pins high. The observer disagrees, but
        // cannot call the suppliers or alter either request.
        check(requests[0]==1 && requests[1]==1 && s.get(Count.WOULD_LOWER_MS)>0);
        check(s.get(Count.HIGH_MS)+s.get(Count.BALANCED_MS)==31*961);
        check(s.get(Count.SHADOW_HIGH_MS)==21*961);
        stats.poll(33*961,false);
        check(stats.sample(34*961).get(Count.SHADOW_HIGH_MS)==21*961);
        check(stats.sample(34*961).get(Count.PROVISIONAL)==1);
        stats.stop(34*961);
        check(stats.sample(80_000).get(Count.RUN_MS)==34*961);
        stats.start(80_000);
        triplet(stats,80_000,210);
        check(stats.sample(81_000).get(Count.BREAK_COMPACT)==0);
        stats.priority(81_000,false,false);
        stats.fault(81_000,2);
        check(stats.sample(82_000).get(Count.DENIED)==1 && stats.sample(82_000).get(Count.FAULTS)==2);
    }

    private static void asynchronousPoll() {
        int observed = 0;
        // Sweep every possible millisecond offset. Poll strictly before the next
        // callback, with delayed frames arriving in a closely spaced pair.
        for (int phase=0; phase<2000; phase++) {
            RecorderStats stats = new RecorderStats(0);
            stats.start(0);
            long next = phase;
            for (int i=0; i<85; i++) {
                long now = i*961L + (i==42 || i==72 ? 945 : 0);
                while (next < now) {
                    stats.poll(next, false);
                    next += 2000;
                }
                triplet(stats,now,i);
            }
            RecorderStats.Sample sample = stats.sample(84*961L);
            check(sample.get(Count.MATCHED)==85 && sample.get(Count.LATE_COMPACT)==2);
            check(sample.get(Count.SHADOW_HIGH_MS)==20000+phase);
            check(sample.get(Count.STALLS)==0 && sample.get(Count.RESOLVED)==sample.get(Count.PROVISIONAL));
            if (sample.get(Count.RESOLVED)>0) observed++;
        }
        check(observed>0);
        RecorderStats s=new RecorderStats(0);
        s.start(0);
        for (int i=0; i<24; i++) triplet(s, i*961L, i);
        long last = 23*961L;
        s.poll(last,false);
        s.poll(last+1800,false);
        check(s.sample(last+1800).get(Count.PROVISIONAL)==0);
        s.poll(last+1801,false);
        s.poll(last+4000,false);
        check(s.sample(last+4000).get(Count.SHADOW_HIGH_MS)==last);
        s.poll(last+4001,false);
        s.poll(last+6001,false);
        check(s.sample(last+6001).get(Count.STALLS)==1);
        check(s.sample(last+6001).get(Count.SHADOW_HIGH_MS)==last+2000);
        triplet(s,last+6200,25); // real gap on all three lanes
        check(s.sample(last+6300).get(Count.BREAK_COMPACT)==1);
        check(s.sample(last+6300).get(Count.RESOLVED)==0);
        s.poll(last+6500,true);
        s.transferEnded(last+7900);
        check(s.sample(last+8200).get(Count.TRANSFER_MS)==1400);
        System.out.println("2,000 async phases passed, provisional delays resolved in "+observed);
    }

    private static void phyAndWrites() throws Exception {
        RecorderStats s = new RecorderStats(0);
        PhoneDrain meter = new PhoneDrain("[]", value -> {}, s);
        s.phy(1,2);
        meter.sample(0,0,90,4000000);
        s.phy(0,0);
        s.phy(2,1);
        s.phy(0,0);
        s.committed(4);
        s.count(Count.HISTORY_DATA);
        s.count(Count.SYNC_WRITES);
        s.count(Count.ROLLUPS);
        s.count(Count.DRIVE_RECEIPTS);
        meter.sample(900000,900000,89,3900000);
        meter.pause("ready");
        JSONObject row=meter.snapshot().getJSONArray("rows").getJSONObject(0).getJSONObject("recorder");
        check(row.getInt("tx")==2 && row.getInt("rx")==1 && row.getBoolean("lastKnown"));
        check(row.getInt("COMMITS")==1 && row.getInt("HISTORY_DATA")==1 && row.getInt("SYNC_WRITES")==1);
        check(row.getInt("DRIVE_RECEIPTS")==1 && row.getInt("ROLLUPS")==1);
        check(!row.has("HISTORY_CURSOR") && s.sample(900000).tx==0);
        meter.sample(1000000,1000000,89,3900000);
        meter.sample(1900000,1900000,88,3800000);
        meter.pause("ready");
        row=meter.snapshot().getJSONArray("rows").getJSONObject(0).getJSONObject("recorder");
        check(row.getInt("tx")==0 && row.getInt("rx")==0 && !row.has("lastKnown"));
        check(!row.has("HISTORY_DATA") && !row.has("DRIVE_RECEIPTS"));
    }

    private static void discontinuities() {
        RecorderStats stats=new RecorderStats(0);
        stats.start(0);
        long base=1_798_000_000L * 32768;
        // Dropping one compact frame can leave a whole-second step of either 1 or 2.
        for (int i=0;i<1872;i++) {
            if (i%2==0) stats.frame(i*961,0,frame(0,0,base+31500L*i));
        }
        check(stats.sample(1_800_000).get(Count.BREAK_COMPACT)==935);
        stats.frame(1_800_000,10,frame(10,31,base));
        stats.frame(1_800_961,10,frame(10,33,base+31500));
        stats.frame(1_800_000,11,frame(11,31,base));
        stats.frame(1_800_961,11,frame(11,32,base));
        stats.frame(1_801_000,0,new byte[2]);
        byte[] malformed = frame(10,34,base+63000);
        malformed[16]=(byte)128;
        stats.frame(1_802_000,10,malformed);
        RecorderStats.Sample s=stats.sample(1_803_000);
        check(s.get(Count.BREAK_MOTION)==1 && s.get(Count.BREAK_OPTICAL)==1);
        check(s.get(Count.INVALID_CLOCK)==2);
        stats.start(2_000_000);
        long previous = stats.sample(2_000_000).get(Count.SHADOW_HIGH_MS);
        for (int i=0;i<25;i++) {
            triplet(stats,2_000_000+i*961L,i);
            stats.poll(2_000_000+i*961L,i==21);
        }
        check(stats.sample(2_025_000).get(Count.SHADOW_HIGH_MS)-previous==25_000);
    }

    private static void dayReplay() {
        RecorderStats stats = new RecorderStats(0);
        stats.start(0);
        stats.priority(0,true,true);
        int frames=0, late=0;
        long end=86_400_000;
        for (long t=0;t<end;t+=961) {
            long now=t;
            if (frames%117==60 && t+961<end) {
                now+=945;
                late++;
            }
            triplet(stats,now,frames++);
            if (frames%2==0) stats.poll(now,false);
        }
        stats.stop(end);
        RecorderStats.Sample sample=stats.sample(end+1000);
        check(sample.get(Count.MATCHED)==frames && sample.get(Count.LATE_COMPACT)==late);
        check(sample.get(Count.RUN_MS)==end && sample.get(Count.HIGH_MS)==end);
        check(sample.get(Count.BREAK_COMPACT)+sample.get(Count.BREAK_MOTION)+
              sample.get(Count.BREAK_OPTICAL)==0);
        check(sample.get(Count.WOULD_LOWER_MS)+sample.get(Count.SHADOW_HIGH_MS)==end);
        // The three clocks can each advance normally while one is offset.
        // Without matching triplets the comparison must stay conservative.
        stats.start(end);
        for (int i=0;i<32;i++) {
            long tick=1_798_000_000L*32768+31500L*i;
            long now=end+i*961L;
            stats.frame(now,0,frame(0,0,tick));
            stats.frame(now,10,frame(10,i,tick));
            stats.frame(now,11,frame(11,i,tick+10));
            stats.poll(now,false);
        }
        check(stats.sample(end+32000).get(Count.SHADOW_HIGH_MS)-sample.get(Count.SHADOW_HIGH_MS)==32000);
        System.out.println("Synthetic 24 h: "+frames+" triples, "+late+" delayed per stream, zero breaks");
    }

    private static void intervals() throws Exception {
        RecorderStats stats=new RecorderStats(0);
        ArrayList<String> saved = new ArrayList<>();
        PhoneDrain meter=new PhoneDrain("[]",saved::add,stats);
        stats.start(0);
        stats.committed(99);
        stats.priority(0,true,true);
        stats.phy(1,2);
        meter.sample(10_000,10_000,80,4000000);
        stats.synced(12_000,1024,200);
        stats.committed(3);
        meter.sample(910_000,910_000,79,3950000);
        stats.priority(910_000,false,true);
        stats.committed(2);
        meter.sample(1_810_000,1_810_000,78,3900000);
        meter.pause("ready");
        check(saved.size()==3);
        check(!new org.json.JSONArray(saved.get(1)).getJSONObject(0).getBoolean("complete"));
        PhoneDrain restored=new PhoneDrain(saved.get(2),value -> {});
        check(restored.snapshot().getJSONArray("rows").getJSONObject(0).getBoolean("complete"));
        JSONObject data=restored.snapshot().getJSONArray("rows").getJSONObject(0).getJSONObject("recorder");
        check(data.getLong("durationMs")==1_800_000 && data.getLong("RUN_MS")==1_800_000);
        check(data.getLong("HIGH_MS")==900_000 && data.getLong("BALANCED_MS")==900_000);
        check(data.getInt("FRAMES")==5 && data.getInt("COMMITS")==2);
        check(data.getInt("tx")==1 && data.getInt("rx")==2 && data.getInt("SYNC")==1);
        check(data.getInt("UP_BYTES")==1024 && data.getInt("DOWN_BYTES")==200);
        check(data.getLong("SYNC_RECENT_MS")==15000 && !data.has("RUN_ENDS"));
        stats.stop(1_820_000);
        meter.sample(1_830_000,1_830_000,78,3900000);
        meter.sample(2_730_000,2_730_000,77,3850000);
        meter.pause("off");
        data=meter.snapshot().getJSONArray("rows").getJSONObject(0).getJSONObject("recorder");
        check(!data.has("SYNC") && !data.has("COMMITS") && !data.has("RUN_MS"));
    }

    private static void lockBoundaries() throws Exception {
        RecorderStats stats = new RecorderStats(0);
        stats.start(0);
        stats.synced(1000,1,1);
        RecorderStats.Sample start = stats.lockSample(6000,true);
        check(stats.lockSample(8700,false).get(Count.SYNC_RECENT_MS)==0);
        stats.synced(9000,1,1);
        stats.synced(18000,1,1);
        check(stats.sample(20000).get(Count.SYNC_RECENT_MS)==19000);
        stats.stop(28000);
        stats.stop(29000);
        stats.start(148000);
        stats.synced(200000,1,1);
        JSONObject lock = PhoneDrain.summary(stats.lockSample(202000,false),start);
        check(lock.getLong("SYNC_RECENT_MS")==26000);
        check(lock.getInt("RUNS")==1 && lock.getInt("RUN_ENDS")==1);
        check(lock.getLong("RUN_MS")==76000);
        check(stats.sample(240000).get(Count.SYNC_RECENT_MS)==47000);
        stats.synced(250000,1,1);
        stats.lockSample(251000,true);
        check(stats.lockSample(3851000,false).get(Count.SYNC_RECENT_MS)==0);
    }

    private static void sensorWindow() {
        RecorderStats stats = new RecorderStats(0);
        check(stats.sensorWindow(0).motionAge == -1);
        stats.start(0);
        long clock = 1_798_000_000L * 32768;
        // The foreground may have been closed for hours. Verify ring wrap,
        // no compact dependency and exact sensor ticks, not callback timing.
        for (int i=0; i<=300; i++) {
            long tick = clock + i*31504L;
            stats.frame(i*961,10,frame(10,i,tick));
            stats.frame(i*961+5,11,frame(11,i,i==299 ? tick+1 : tick));
        }
        long last = 300*961;
        stats.frame(last+8,11,frame(11,300,clock+300*31504L));
        RecorderStats.SensorWindow w = stats.sensorWindow(last+10);
        check(w.motion == 125 && w.optical == 125 && w.pairs == 124);
        check(w.motionAge == 10 && w.opticalAge == 5);
        check(stats.sample(last+10).get(Count.MATCHED) == 0);
        stats.stop(last+20);
        w = stats.sensorWindow(last+120000);
        check(w.motion == 0 && w.optical == 1 && w.pairs == 0);
        w = stats.sensorWindow(last+120005);
        check(w.motion == 0 && w.optical == 0 && w.opticalAge == 120000);
        stats.start(last+121000);
        stats.frame(last+121010,10,frame(10,301,clock+301*31504L));
        w = stats.sensorWindow(last+121011);
        check(w.motion == 1 && w.motionAge == 1 && w.optical == 0 && w.pairs == 0);
    }

    public static void main(String[] args) throws Exception {
        sensorWindow();
        policy();
        asynchronousPoll();
        phyAndWrites();
        discontinuities();
        dayReplay();
        intervals();
        lockBoundaries();
        System.out.println("Shadow isolation, tick continuity, counter wrap, history holds and locked deltas passed");
    }
}
