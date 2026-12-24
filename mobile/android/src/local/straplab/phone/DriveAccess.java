package local.straplab.phone;

import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import java.io.IOException;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URI;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * Upload links from the owner's own Google script, so a backup needs no Mac.
 * The script accepts signed requests only. It hands out links for new files, and
 * reads an uploaded file back from Drive before this phone removes its frames.
 */
final class DriveAccess {
    static final String TABLE = "CREATE TABLE IF NOT EXISTS phone_script(" +
            "slot INTEGER PRIMARY KEY,source TEXT NOT NULL,url TEXT NOT NULL,secret TEXT NOT NULL)";
    private static final String HOST = "script.googleusercontent.com";
    private static final int MAX_REPLY = 65536;

    final String url, secret;

    DriveAccess(String url, String secret) {
        if (!url.matches("https://script\\.google\\.com/macros/s/[A-Za-z0-9_-]{20,200}/exec")
                || !secret.matches("[0-9a-f]{64}")) throw new IllegalArgumentException();
        this.url = url;
        this.secret = secret;
    }

    static final String SAVE = "INSERT OR REPLACE INTO phone_script SELECT 1,source,?,? FROM state";
    static final String LOAD = "SELECT url,secret FROM phone_script WHERE slot=1 AND source=" +
            "(SELECT source FROM state)";

    /** From the paired Mac. An older Mac sends nothing, null means disconnected. True if it changed. */
    static boolean save(SQLiteDatabase db, JSONObject grant) throws JSONException {
        if (!grant.has("access")) return false;
        DriveAccess held = load(db);
        if (grant.isNull("access")) {
            db.execSQL("DELETE FROM phone_script");
            return held != null;
        }
        JSONObject row = grant.getJSONObject("access");
        DriveAccess fresh = new DriveAccess(row.getString("url"), row.getString("key"));
        if (held != null && held.url.equals(fresh.url) && held.secret.equals(fresh.secret)) return false;
        db.execSQL(SAVE, new Object[]{fresh.url, fresh.secret});
        return true;
    }

    static DriveAccess load(SQLiteDatabase db) {
        try (Cursor c = db.rawQuery(LOAD, null)) {
            return c.moveToFirst() ? new DriveAccess(c.getString(0), c.getString(1)) : null;
        }
    }

    static String token() {
        byte[] bytes = new byte[16];
        new SecureRandom().nextBytes(bytes);
        return hex(bytes);
    }

    private static String hex(byte[] bytes) {
        StringBuilder text = new StringBuilder();
        for (byte b : bytes) text.append(String.format("%02x", b & 255));
        return text.toString();
    }

    private String sign(String text) throws GeneralSecurityException {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(secret.getBytes(StandardCharsets.US_ASCII), "HmacSHA256"));
        return hex(mac.doFinal(text.getBytes(StandardCharsets.US_ASCII)));
    }

    String request(String nonce, List<String> names, boolean check, long now)
            throws GeneralSecurityException, JSONException {
        // Only digits and lower-case hex go into this text.
        String body = "{\"v\":1,\"time\":" + now + ",\"nonce\":\"" + nonce + "\",\"names\":[\"" +
                String.join("\",\"", names) + "\"]" + (check ? ",\"check\":1" : "") + "}";
        return new JSONObject().put("body", body).put("mac", sign(body)).toString();
    }

    private static JSONObject answer(String reply, String nonce) throws IOException, JSONException {
        JSONObject data = new JSONObject(reply);
        String error = data.optString("error");
        if (!error.isEmpty()) {
            throw new DriveBackup.UploadFailure(error.equals("busy") ? DriveBackup.Reason.SERVICE
                    : DriveBackup.Reason.SCRIPT);
        }
        if (data.getInt("v") != 1 || !nonce.equals(data.getString("nonce"))) throw new JSONException("Other request");
        return data;
    }

    /**
     * SHA-256 of each file as the script just read it from Drive, empty if it is
     * not there. This can permit removing frames, so it must be signed as well.
     */
    List<String> checked(String reply, String nonce, int count)
            throws IOException, JSONException, GeneralSecurityException {
        JSONObject data = answer(reply, nonce);
        JSONArray rows = data.getJSONArray("checked");
        List<String> found = new ArrayList<>();
        for (int i = 0; i < rows.length(); i++) {
            String hash = rows.getString(i);
            if (!hash.matches("|[0-9a-f]{64}")) throw new JSONException("Bad check");
            found.add(hash);
        }
        if (found.size() != count || !sign("checked:" + nonce + ":" + String.join(",", found))
                .equals(data.getString("mac"))) throw new JSONException("Unsigned check");
        return found;
    }

    static String link(String reply, String nonce, String name) throws IOException, JSONException {
        JSONArray links = answer(reply, nonce).getJSONArray("links");
        if (links.length() != 1
                || !name.equals(links.getJSONArray(0).getString(0))) throw new JSONException("Other request");
        String target = links.getJSONArray(0).getString(1);
        DriveBackup.checkUrl(target);
        return target;
    }

    static URL page(String location) throws IOException {
        if (location == null || location.length() > 8192) throw new IOException("No script answer");
        URI target = URI.create(location);
        if (!"https".equals(target.getScheme()) || !HOST.equals(target.getRawAuthority()))
            throw new IOException("Unexpected script answer");
        return target.toURL();
    }

    static final class Link {
        final String name, url;
        Link(String name, String url) {
            this.name = name;
            this.url = url;
        }
    }

    /** One fresh single-use link. Nothing is stored, so an unused one just lapses. */
    Link link(long now) throws IOException, GeneralSecurityException, JSONException {
        String nonce = token(), name = token() + ".slp";
        return new Link(name, link(call(request(nonce, Collections.singletonList(name), false, now)), nonce, name));
    }

    /** The script downloads these files and hashes them. The phone downloads nothing. */
    List<String> check(List<String> names, long now) throws IOException, GeneralSecurityException, JSONException {
        String nonce = token();
        return checked(call(request(nonce, names, true, now)), nonce, names.size());
    }

    private String call(String text) throws IOException {
        byte[] body = text.getBytes(StandardCharsets.US_ASCII);
        HttpURLConnection http = open(new URL(url));
        String location;
        try {
            http.setRequestMethod("POST");
            http.setDoOutput(true);
            http.setRequestProperty("Content-Type", "application/json");
            http.setFixedLengthStreamingMode(body.length);
            try (OutputStream out = http.getOutputStream()) { out.write(body); }
            if (http.getResponseCode() != 302) throw new IOException("Script unavailable");
            location = http.getHeaderField("Location");
        } finally { http.disconnect(); }
        HttpURLConnection answer = open(page(location));
        try {
            if (answer.getResponseCode() != 200) throw new IOException("Script unavailable");
            return MacClient.read(answer.getInputStream(), MAX_REPLY);
        } finally { answer.disconnect(); }
    }

    private static HttpURLConnection open(URL target) throws IOException {
        HttpURLConnection http = (HttpURLConnection)target.openConnection();
        http.setInstanceFollowRedirects(false);
        http.setUseCaches(false);
        http.setConnectTimeout(15000);
        http.setReadTimeout(90000);
        return http;
    }
}
