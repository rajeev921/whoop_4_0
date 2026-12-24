package local.straplab.phone;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

import org.json.JSONException;
import org.json.JSONObject;

/** Run with Android org.json, or its host-compatible android-json test jar. */
public final class PixelSyncTest {
    private static void check(boolean pass) {
        if (!pass) throw new AssertionError();
    }

    private static void negotiatedReports() throws JSONException {
        PixelSync.Reports<String> reports = new PixelSync.Reports<>();
        String old = new String("session"), current = new String("session");
        JSONObject storage = new JSONObject().put("storageReport", true);
        JSONObject both = new JSONObject().put("storageReport", true).put("uploadReport", true);
        check(reports.fields(old) == 0);
        reports.accept(old, storage, false);
        check(reports.fields(old) == 5);
        reports.accept(old, both, false);
        reports.accept(old, null, false); // unchanged grant omitted
        check(reports.fields(old) == 9);
        reports.comparison = reports.audit = reports.rests = reports.power = reports.powerDetails = true;
        reports.nextCheck = reports.nextPower = 5000;
        check(reports.fields(current) == 0); // identity, even with an equal value
        check(!reports.comparison && !reports.audit && !reports.rests && reports.nextCheck == 0);
        check(!reports.power && !reports.powerDetails && reports.nextPower == 0);
        reports.accept(current, null, false);
        check(reports.fields(current) == 0);
        reports.accept(current, new JSONObject().put("uploadReport", true), false);
        check(reports.fields(current) == 0);
        reports.accept(current, storage.put("uploadReport", "true"), false);
        check(reports.fields(current) == 5);
        reports.accept(current, both, false);
        check(reports.fields(current) == 9);
        reports.accept(current, new JSONObject(), false);
        check(reports.fields(current) == 0);
        List<String> used = java.util.Arrays.asList("a", "b");
        check(reports.unreported(current, used).equals(used));
        check(reports.unreported(current, used).equals(used)); // a failed attempt is retried
        reports.accept(current, both, false);
        check(reports.unreported(current, used).equals(used)); // cache unavailable on the Mac
        reports.accept(current, null, true);
        check(reports.unreported(current, used).isEmpty());
        check(reports.unreported(current, java.util.Arrays.asList("c", "a", "b"))
                .equals(java.util.Collections.singletonList("c")));
        check(reports.unreported(old, used).equals(used)); // reconnect always reconciles
    }

    // A frame the phone already backed up may be restored by the Mac first.
    private static void catchup() throws JSONException {
        String source = "a".repeat(32);
        PixelSync.Frame live = new PixelSync.Frame(94, 1700000000094L, "hr", new byte[]{22,70,0,4});
        PixelSync.Request req = new PixelSync.Request(source, "live", 0, 0, List.of(), List.of(), false,
                null, null, null, 88, false, live);
        JSONObject msg = new JSONObject(new String(req.body, StandardCharsets.UTF_8));
        check(msg.getJSONArray("rows").length() == 0 && msg.getJSONArray("liveProof").getInt(0) == 94);
        check(!msg.getBoolean("ownDrive"));
        String reply = "{\"v\":1,\"role\":\"pixel\",\"after\":0,\"rows\":[],\"more\":false,\"verified\":0,\"ack\":";
        check(!new PixelSync.Reply(req, reply + "0}", 94).more);
        check(new PixelSync.Reply(req, reply + "88}", 94).more);
        rejected(req, reply + "89}");
        rejected(new PixelSync.Request(source, "live", 0, 0, List.of()), reply + "1}");
    }

    // Slower only after an explicit "nobody is watching", with the screen off
    // and live. Every other state keeps the interval it had before 1.49.
    private static void syncInterval(PixelSync.Request req, String valid) throws JSONException {
        JSONObject text = new JSONObject(valid).put("more", false).put("ack", 2);
        PixelSync.Reply silent = new PixelSync.Reply(req, text.toString(), 2);
        PixelSync.Reply quiet = new PixelSync.Reply(req, text.put("watching", false).toString(), 2);
        PixelSync.Reply watched = new PixelSync.Reply(req, text.put("watching", true).toString(), 2);
        PixelSync.Reply odd = new PixelSync.Reply(req, text.put("watching", 0).toString(), 2);
        check(quiet.quiet && !silent.quiet && !watched.quiet && !odd.quiet);
        check(MacClient.delay("live", false, false, quiet) == 12_000);
        check(MacClient.delay("live", false, true, quiet) == 12_000);
        for (PixelSync.Reply reply : new PixelSync.Reply[]{silent, watched, odd, null})
            check(MacClient.delay("live", false, false, reply) == 5000);
        check(MacClient.delay("live", true, false, quiet) == 2000);
        check(MacClient.delay("claim", false, false, quiet) == 400);
        check(MacClient.delay("standby", false, false, quiet) == 5000);
        check(MacClient.delay("off", false, true, quiet) == 5000);
        PixelSync.Reply wait = new PixelSync.Reply(req,
                text.put("watching", false).put("role", "wait").toString(), 2);
        check(MacClient.delay("live", false, false, wait) == 400);
        PixelSync.Reply more = new PixelSync.Reply(req, text.put("more", true).toString(), 2);
        check(MacClient.delay("live", false, false, more) == 50);
        // The Mac drops the lease after 35 s without a sync.
        check(MacClient.QUIET_SYNC + 10_000 < 35_000);
    }

    private static void rejected(PixelSync.Request req, String reply) {
        try {
            new PixelSync.Reply(req, reply, 94);
            throw new AssertionError("Malformed response accepted");
        } catch (JSONException expected) { }
    }

    public static void main(String[] args) throws Exception {
        negotiatedReports();
        catchup();
        String source = "0123456789abcdef0123456789abcdef";
        List<PixelSync.Frame> batch = new ArrayList<>();
        batch.add(new PixelSync.Frame(1, 1000, "hr", new byte[]{0, 75}));
        batch.add(new PixelSync.Frame(2, 1010, "battery", new byte[]{100}));
        PixelSync.Request req = new PixelSync.Request(source, "claim", 0, 10, batch);
        JSONObject request = new JSONObject(new String(req.body, StandardCharsets.UTF_8));
        check(request.getJSONArray("rows").getJSONArray(0).getString(3).equals("AEs="));
        check(!request.has("used"));
        check(!request.has("storage"));
        PixelSync.Request counters = new PixelSync.Request(source, "claim", 0, 10, batch,
                new ArrayList<>(), false, new long[]{300,100,123,385,120});
        check(new JSONObject(new String(counters.body, StandardCharsets.UTF_8))
                .getJSONArray("storage").getLong(3) == 385);
        PixelSync.Request upload = new PixelSync.Request(source, "claim", 0, 10, batch,
                new ArrayList<>(), false, new long[]{300,100,123,385,120,200,429,12,340});
        JSONObject extended = new JSONObject(new String(upload.body, StandardCharsets.UTF_8));
        check(extended.getJSONArray("storage").length() == 9);
        check(extended.getJSONArray("storage").getLong(6) == 429);
        check(extended.getJSONArray("storage").getLong(8) == 340);
        check(upload.sentThrough == req.sentThrough && upload.previousAck == req.previousAck
                && upload.after == req.after);
        check(PixelSync.validStorage(new long[]{1,0,0,0,0,0,599,12,0}));
        for (long[] bad : new long[][]{new long[6], new long[8], new long[10],
                {1,0,0,0,0,-1,0,0,0}, {1,0,0,0,0,0,600,0,0}, {1,0,0,0,0,0,0,13,0},
                {1,0,0,0,0,253402300800L,0,0,0}, {1,0,0,0,0,0,0,0,253402300800L}}) {
            try {
                new PixelSync.Request(source, "claim", 0, 10, batch, new ArrayList<>(), false, bad);
                throw new AssertionError("Invalid diagnostics accepted");
            } catch (IllegalArgumentException expected) { }
        }
        PixelSync.Request withSlots = new PixelSync.Request(source, "claim", 0, 10, batch,
                java.util.Collections.singletonList(source));
        check(new JSONObject(new String(withSlots.body, StandardCharsets.UTF_8))
                .getJSONArray("used").getString(0).equals(source));
        check(req.sentThrough == 2 && req.after == 10);
        String valid = "{\"v\":1,\"ack\":2,\"verified\":1,\"macVerified\":70,\"role\":\"pixel\"," +
                "\"after\":20,\"more\":false,\"rows\":[[12,4000,72,[800.5],null],[15,5000,null,[],17.7]]}";
        PixelSync.Reply reply = new PixelSync.Reply(req, valid, 2);
        check(!reply.usedAccepted);
        syncInterval(req, valid);
        check(new PixelSync.Reply(req, new JSONObject(valid).put("usedAccepted", true).toString(), 2).usedAccepted);
        long[][] motion = PixelSync.movementRows(new org.json.JSONArray("[[900,200,30]]"), 800000, 1500);
        check(motion.length==1 && motion[0][2]==30);
        for (String invalid : new String[]{"[[900,200,201]]","[[900,299,2],[900,240,1]]",
                "[[600,180,4]]","[[1201,250,10]]","[[1500,200,40]]","[[900,119,4]]"}) {
            try {
                PixelSync.movementRows(new org.json.JSONArray(invalid), 800000, 1500);
                throw new AssertionError("Invalid movement summary");
            } catch (JSONException expected) { }
        }
        check(!reply.comparison && !reply.power && reply.movement == null);
        PixelSync.Reply enhanced = new PixelSync.Reply(req, new JSONObject(valid)
                .put("phoneCheck", 1).put("powerCheck",1).put("recoveryModel", 1)
                .put("movement", new org.json.JSONArray()).toString(), 2);
        check(enhanced.comparison && enhanced.audit && enhanced.power && enhanced.movement.length() == 0);
        check(!enhanced.powerDetails && !enhanced.rests);
        check(!new PixelSync.Reply(req, new JSONObject(valid).put("restModel",1).toString(),2).rests);
        check(new PixelSync.Reply(req, new JSONObject(valid).put("phoneCheck",1)
                .put("recoveryModel",1).put("restModel",1).toString(),2).rests);
        org.json.JSONArray audit = new org.json.JSONArray("[1,null,3]");
        org.json.JSONArray extra = new org.json.JSONArray().put(new JSONObject()
                .put("start",1000).put("end",1600).put("restMin",8).put("kind","nap"));
        check(PixelSync.withRests(audit, extra).toString().equals("[1,null,3,[[1000,1600,8]]]"));
        check(audit.toString().equals("[1,null,3]"));
        check(!new PixelSync.Reply(req,new JSONObject(valid).put("powerDetails",1).toString(),2).powerDetails);
        check(new PixelSync.Reply(req,new JSONObject(valid).put("powerCheck",1)
                .put("powerDetails",1).toString(),2).powerDetails);
        org.json.JSONArray detail = new org.json.JSONArray("[23,1,0,true]");
        PixelSync.Request report = new PixelSync.Request(source, "live", 0, 0, batch,
                new ArrayList<>(), false, null, detail);
        check(new JSONObject(new String(report.body, StandardCharsets.UTF_8))
                .getJSONArray("phoneCheck").getInt(0)==23);
        check(!new JSONObject(new String(report.body, StandardCharsets.UTF_8)).has("powerCheck"));
        PixelSync.Request powered = new PixelSync.Request(source, "live", 0, 0, batch,
                new ArrayList<>(), false, null, detail, new org.json.JSONArray("[28,4000,[0,0,0,0,0,0],[]]"));
        check(new JSONObject(new String(powered.body, StandardCharsets.UTF_8))
                .getJSONArray("powerCheck").getInt(0)==28 && powered.sentThrough==report.sentThrough);
        check(!reply.unchanged(2, 1, 20, 0, null)); // incoming observations
        JSONObject idle = new JSONObject(valid).put("rows", new org.json.JSONArray());
        PixelSync.Reply empty = new PixelSync.Reply(req, idle.toString(), 2);
        check(empty.unchanged(2, 1, 20, 0, null));
        check(!empty.unchanged(2, 0, 20, 0, null));
        check(!empty.unchanged(1, 1, 20, 0, null));
        check(!empty.unchanged(2, 1, 19, 0, null));
        check(!empty.unchanged(2, 1, 20, 10, null));
        HistoryReader.Grant grant = new HistoryReader.Grant(1600000000000L, 10, 20, 0, 1, 0, 0);
        check(!empty.unchanged(2, 1, 20, 0, grant));
        JSONObject placed = new JSONObject(valid).put("since", 1600000000000L)
                .put("history", new JSONObject("{\"limit\":10,\"cursor\":20,\"pending\":0,\"wrap\":1}"));
        HistoryReader.Grant older = new PixelSync.Reply(req, placed.toString(), 2).history;
        check(!older.across && older.cursor == 131092 && older.sameArchive(grant));
        placed.remove("history");
        placed.put("historyLater", new JSONObject(
                "{\"limit\":10,\"cursor\":262150,\"pending\":0,\"wrap\":1,\"across\":true}"));
        HistoryReader.Grant later = new PixelSync.Reply(req, placed.toString(), 2).history;
        check(later.across && later.cursor == 262150 && later.sameArchive(older));
        check(!reply.more && reply.ack == 2 && reply.verified == 1 && reply.macVerified == 70);
        check(reply.rows.size() == 2 && reply.rows.get(0).rr[0] == 800.5);
        check(reply.rows.get(0).rrSource == 2);
        check(new PixelSync.Reply(req, valid.replace("[800.5],null", "[800.5],null,6"), 2)
                .rows.get(0).rrSource == 6);
        try {
            new PixelSync.Reply(req, valid.replace("[800.5],null", "[800.5],null,3"), 2);
            throw new AssertionError("Mac attempted to claim a Pixel source");
        } catch (JSONException expected) { }
        check(reply.rows.get(1).battery == 17.7 && reply.rows.get(1).bpm == null);
        check(new PixelSync.Reply(req, valid, 3).more);
        for (String invalid : new String[]{valid.replace("\"ack\":2", "\"ack\":3"),
                valid.replace("\"verified\":1", "\"verified\":2.5"),
                valid.replace("\"verified\":1", "\"verified\":3"),
                valid.replace("\"verified\":1", "\"verified\":\"1\""),
                valid.replace("\"after\":20","\"after\":9"),
                valid.replace("15,5000", "12,5000"), valid.replace("12,4000", "9,4000"),
                valid.replace("17.7", "100.1"), valid.replace("pixel", "invalid")}) {
            try {
                new PixelSync.Reply(req, invalid, 3);
                throw new AssertionError("Malformed response accepted");
            } catch (JSONException expected) { }
        }
        for (int i = 3; i <= 128; ++i) batch.add(new PixelSync.Frame(i, 1000, "data", new byte[8196]));
        PixelSync.Request large = new PixelSync.Request(source, "live", 0, 0, batch);
        check(large.sentThrough < 128 && large.body.length <= 512 * 1024);
        check(new JSONObject(new String(large.body, StandardCharsets.UTF_8))
                .getJSONArray("rows").length() == large.sentThrough);
        System.out.println("Pixel sync round trip, session-scoped upload diagnostics, malformed replies and upload cap passed");
    }
}
