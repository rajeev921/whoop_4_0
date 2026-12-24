package local.straplab.phone;

import java.io.IOException;
import java.util.Collections;
import org.json.JSONException;
import org.json.JSONObject;

/** Signed link requests and the answers a phone may trust. No network. */
public final class DriveAccessTest {
    private static final String URL = "https://script.google.com/macros/s/" +
            String.join("", Collections.nCopies(40, "A")) + "/exec";
    private static final String KEY = String.join("", Collections.nCopies(32, "5f"));
    private static final String NONCE = String.join("", Collections.nCopies(16, "ab"));
    private static final String NAME = String.join("", Collections.nCopies(16, "cd")) + ".slp";
    private static final String LINK =
            "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&upload_id=x";

    private static void check(boolean pass) {
        if (!pass) throw new AssertionError();
    }

    private interface Call { void run() throws Exception; }

    private static Exception refused(Call call) {
        try { call.run(); } catch (Exception expected) { return expected; }
        throw new AssertionError("Accepted");
    }

    private static String reply(String nonce, String name, String link) {
        return "{\"v\":1,\"nonce\":\"" + nonce + "\",\"links\":[[\"" + name + "\",\"" + link + "\"]]}";
    }

    public static void main(String[] args) throws Exception {
        // The same bytes and signature as phone_drive.signed() on the Mac.
        JSONObject wire = new JSONObject(new DriveAccess(URL, KEY).request(NONCE, NAME, 1798128945L));
        check(wire.length() == 2);
        check(wire.getString("body").equals("{\"v\":1,\"time\":1798128945,\"nonce\":\"" + NONCE +
                "\",\"names\":[\"" + NAME + "\"]}"));
        check(wire.getString("mac").equals("f81a2f9ce02431c3a52317bbc3f02a2617d3b99afb7a4f1e638773b0a98bb0cf"));
        check(DriveAccess.token().matches("[a-f0-9]{32}") && !DriveAccess.token().equals(DriveAccess.token()));

        for (String[] bad : new String[][]{{"http" + URL.substring(5), KEY}, {URL + "?x=1", KEY},
                {URL.replace("script.google.com", "script.google.com.example.com"), KEY},
                {URL, KEY.toUpperCase()}, {URL, ""}})
            refused(() -> new DriveAccess(bad[0], bad[1]));

        check(DriveAccess.link(reply(NONCE, NAME, LINK), NONCE, NAME).equals(LINK));
        check(refused(() -> DriveAccess.link(reply(NAME, NAME, LINK), NONCE, NAME)) instanceof JSONException);
        refused(() -> DriveAccess.link(reply(NONCE, "other.slp", LINK), NONCE, NAME));
        refused(() -> DriveAccess.link(reply(NONCE, NAME, "https://example.com/upload"), NONCE, NAME));
        refused(() -> DriveAccess.link("<html>Sign in</html>", NONCE, NAME));
        Object[][] errors = {{"busy", DriveBackup.Reason.SERVICE}, {"limit", DriveBackup.Reason.SCRIPT},
                {"key", DriveBackup.Reason.SCRIPT}, {"clock", DriveBackup.Reason.SCRIPT},
                {"drive", DriveBackup.Reason.SCRIPT}};
        for (Object[] row : errors) {
            Exception e = refused(() -> DriveAccess.link("{\"error\":\"" + row[0] + "\"}", NONCE, NAME));
            check(((DriveBackup.UploadFailure)e).reason == row[1]);
        }

        // Only an access that worked lately lets the Mac stop issuing links.
        long now = 1798128945L, day = 86400;
        check(DriveBackup.independent(true, 0, now, now) && DriveBackup.independent(true, 2, now - day + 1, now));
        check(!DriveBackup.independent(false, 0, now, now) && !DriveBackup.independent(true, 3, now, now));
        check(!DriveBackup.independent(true, 0, 0, now) && !DriveBackup.independent(true, 0, now - day, now));
        check(!DriveBackup.independent(true, 0, now + 1, now));

        check(DriveAccess.page("https://script.googleusercontent.com/macros/echo?k=1").getHost()
                .equals("script.googleusercontent.com"));
        for (String bad : new String[]{null, "http://script.googleusercontent.com/x",
                "https://script.googleusercontent.com:444/x", "https://accounts.google.com/x"})
            check(refused(() -> DriveAccess.page(bad)) instanceof IOException);
        System.out.println("Own Drive links: signature, reply checks and error meanings passed");
    }
}
