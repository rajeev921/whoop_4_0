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

    public static void main(String[] args) throws Exception {
        String source = "0123456789abcdef0123456789abcdef";
        List<PixelSync.Frame> batch = new ArrayList<>();
        batch.add(new PixelSync.Frame(1, 1000, "hr", new byte[]{0, 75}));
        batch.add(new PixelSync.Frame(2, 1010, "battery", new byte[]{100}));
        PixelSync.Request req = new PixelSync.Request(source, "claim", 0, 10, batch);
        JSONObject request = new JSONObject(new String(req.body, StandardCharsets.UTF_8));
        check(request.getJSONArray("rows").getJSONArray(0).getString(3).equals("AEs="));
        check(!request.has("used"));
        PixelSync.Request withSlots = new PixelSync.Request(source, "claim", 0, 10, batch,
                java.util.Collections.singletonList(source));
        check(new JSONObject(new String(withSlots.body, StandardCharsets.UTF_8))
                .getJSONArray("used").getString(0).equals(source));
        check(req.sentThrough == 2 && req.after == 10);
        String valid = "{\"v\":1,\"ack\":2,\"verified\":1,\"macVerified\":70,\"role\":\"pixel\"," +
                "\"after\":20,\"more\":false,\"rows\":[[12,4000,72,[800.5],null],[15,5000,null,[],17.7]]}";
        PixelSync.Reply reply = new PixelSync.Reply(req, valid, 2);
        check(!reply.more && reply.ack == 2 && reply.verified == 1 && reply.macVerified == 70);
        check(reply.rows.size() == 2 && reply.rows.get(0).rr[0] == 800.5);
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
        System.out.println("Pixel sync round trip, nine malformed replies and upload cap passed");
    }
}
