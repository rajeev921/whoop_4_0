package local.straplab.phone;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.zip.GZIPInputStream;
import javax.crypto.AEADBadTagException;
import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

import org.json.JSONArray;
import org.json.JSONObject;

/** Host test uses Android SDK classes and android-json. No network or accounts. */
public final class DriveBackupTest {
    private static void check(boolean pass) {
        if (!pass) throw new AssertionError();
    }

    private static JSONObject open(byte[] body, byte[] key) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, new SecretKeySpec(key, "AES"),
                new GCMParameterSpec(128, body, 32, 12));
        byte[] zip = cipher.doFinal(body, 44, body.length - 44);
        try (GZIPInputStream input = new GZIPInputStream(new ByteArrayInputStream(zip))) {
            return new JSONObject(new String(input.readAllBytes(), StandardCharsets.UTF_8));
        }
    }

    public static void main(String[] args) throws Exception {
        final String base = "https://www.googleapis.com/upload/drive/v3/files";
        final String slot = base + "?upload_id=synthetic_1&fields=id%2Csha256Checksum&uploadType=resumable";
        DriveBackup.checkUrl(slot);
        DriveBackup.checkUrl(slot + "&session_crd=abc-123%2Fdef");
        DriveBackup.checkUrl(base + "?uploadType=resumable&upload_id=synthetic_2");
        for (String invalid : new String[]{slot.replace("https", "http"),
                slot.replace("www.", "test@www."), slot.replace(".com", ".com.invalid"),
                slot.replace("/files?", "/files/../files?"), slot + "#extra",
                slot + "&upload_id=second", slot + "&other=false", slot.replace("resumable", "media"),
                slot.replace("synthetic_1", "")}) {
            try {
                DriveBackup.checkUrl(invalid);
                throw new AssertionError("Invalid origin or upload URL accepted");
            } catch (IllegalArgumentException expected) { }
        }
        String source = "0123456789abcdef0123456789abcdef";
        byte[] key = new byte[32];
        DriveBackup.Page frames = (limit, after) -> {
            check(limit <= 128);
            ArrayList<PixelSync.Frame> page = new ArrayList<>();
            for (long i = after + 1; i <= Math.min(after + limit, 8300); ++i) {
                page.add(new PixelSync.Frame(i, 1797000000000L + i, "hr", new byte[]{0, 75}));
            }
            return page;
        };
        DriveBackup.Chunk first = DriveBackup.seal(source, key, 0, frames);
        check(first.count == 8192 && first.through == 8192);
        check(source.equals(new String(first.body, 0, 32, StandardCharsets.US_ASCII)));
        JSONObject restored = open(first.body, key);
        check(restored.getInt("v") == 1 && source.equals(restored.getString("source")));
        JSONArray rows = restored.getJSONArray("rows");
        check(rows.length() == 8192 && rows.getJSONArray(8191).getInt(0) == 8192);
        check(rows.getJSONArray(0).getString(3).equals("AEs="));
        DriveBackup.Chunk next = DriveBackup.seal(source, key, first.through, frames);
        check(next.count == 108 && next.through == 8300);
        check(open(next.body, key).getJSONArray("rows").getJSONArray(0).getInt(0) == 8193);
        check(!Arrays.equals(Arrays.copyOfRange(first.body,32,44),Arrays.copyOfRange(next.body,32,44)));
        check(DriveBackup.seal(source, key, 0, (n, id) -> Collections.emptyList()).body.length == 0);
        String receipt = "{\"sha256Checksum\":\"" + DriveBackup.hash(first.body) + "\"}";
        DriveBackup.verify(first.body, 200, receipt);
        DriveBackup.verify(first.body, 201, receipt);
        try {
            DriveBackup.verify(first.body, 308, receipt);
            throw new AssertionError("Incomplete PUT accepted");
        } catch (IOException expected) { }
        first.body[47] ^= 1;
        try {
            open(first.body, key);
            throw new AssertionError("Tampered ciphertext accepted");
        } catch (AEADBadTagException expected) { }
        try {
            DriveBackup.verify(first.body, 200, receipt);
            throw new AssertionError("Mismatched upload checksum accepted");
        } catch (IOException expected) { }
        System.out.println("Drive endpoint, encrypted 8192 + 108 frame restore, tamper and checksum gates passed");
    }
}
