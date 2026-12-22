import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.security.cert.CertificateFactory;
import java.util.HexFormat;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.security.MessageDigest;
import javax.net.ssl.*;
import local.straplab.phone.ReverseSession;

/** Run the same Java transport used by Pixel, in-process reports never printed. */
public class PixelInterop {
    public static void main(String[] args) throws Exception {
        BufferedReader pipe = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        String host = pipe.readLine();
        String key = pipe.readLine();
        String code = pipe.readLine();
        String legacyCode = pipe.readLine();
        long receipt = System.currentTimeMillis();
        byte[] batch = ("{\"v\":1,\"source\":\"1234567890abcdef1234567890abcdef\","
                + "\"mode\":\"off\",\"after\":0,\"rows\":[[1," + receipt + ",\"hr\",\"AEs=\"]]}")
                .getBytes(StandardCharsets.UTF_8);
        // Same transaction, padded with legal JSON whitespace to require SYNCZ.
        byte[] padded = (" ".repeat(600) + new String(batch, StandardCharsets.UTF_8))
                .getBytes(StandardCharsets.UTF_8);
        KeyStore ks = KeyStore.getInstance(KeyStore.getDefaultType());
        ks.load(null, null);
        try (FileInputStream f = new FileInputStream(args[0])) {
            ks.setCertificateEntry("mac", CertificateFactory.getInstance("X.509").generateCertificate(f));
        }
        TrustManagerFactory tm = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm());
        tm.init(ks);
        SSLContext ssl = SSLContext.getInstance("TLS");
        ssl.init(null, tm.getTrustManagers(), null);
        try (ServerSocket phone = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            phone.setSoTimeout(10000);
            System.out.println(phone.getLocalPort());
            for (int n = 0; n < 2; ++n) {
                try (ReverseSession conn = ReverseSession.connect(phone.accept(), ssl.getSocketFactory(), host)) {
                    if (n == 0) {
                        try {
                            conn.report(key, 3600, null);
                            throw new AssertionError("Anonymous request accepted");
                        } catch (ReverseSession.Rejected denied) {
                            if (denied.code != 401) throw denied;
                        }
                    }
                    for (int span : n == 0 ? new int[]{3600,300,21600} : new int[]{86400,604800}) {
                        String json;
                        if (span == 300 && args.length > 1) {
                            FutureTask<String> pending = new FutureTask<>(() -> conn.report(key, span, null));
                            new Thread(pending).start();
                            if (!"pending".equals(pipe.readLine())) throw new AssertionError("Missing handshake");
                            if (!conn.sync(key, batch).contains("\"ack\":1,")) {
                                throw new AssertionError("Blocked background sync");
                            }
                            json = pending.get(5, TimeUnit.SECONDS);
                        } else {
                            json = conn.report(key, span, span == 3600 ? code : null);
                        }
                        if (!json.contains("\"coach\"")) throw new AssertionError("Missing daily report");
                        byte[] bytes = json.getBytes(StandardCharsets.UTF_8);
                        System.out.println(HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes)));
                        // The same pulse is replayed across the TCP reconnect. It
                        // must be committed exactly once, with only Mac rows returned.
                        String reply = conn.sync(key, n == 0 ? batch : padded);
                        if (!reply.contains("\"phoneCheck\":1")) throw new AssertionError("Missing capability");
                        if (!reply.contains("\"recoveryModel\":1")) throw new AssertionError("Missing recovery model");
                        long sec = receipt / 1000;
                        String day = java.time.Instant.ofEpochSecond(sec - 300)
                                .atZone(java.time.ZoneId.systemDefault()).toLocalDate().toString();
                        String comparison = n == 0 ? "[23,1,0,false]" : "[24,1,0,false," + sec
                                + ",[[\"" + day + "\"," + (sec-1200) + "," + (sec-300)
                                + ",14,null,false,false,0,0,0,1,[]]]]";
                        String check = new String(batch, StandardCharsets.UTF_8)
                                .replace("{\"v\":1,", "{\"v\":1,\"phoneCheck\":" + comparison + ",");
                        String second = conn.sync(key, check.getBytes(StandardCharsets.UTF_8));
                        if (!second.contains("\"ack\":1,") || !second.contains("\"verified\":0,"))
                            throw new AssertionError("Comparison changed durable receipt");
                        if (!reply.contains("\"ack\":1,") || !reply.contains("\"verified\":0,")
                                || !reply.contains("\"rows\":[[1,") || !reply.contains("\"after\":2,")
                                || !reply.contains("\"role\":\"mac\"")) {
                            throw new AssertionError("Unexpected SYNC reply");
                        }
                    }
                }
            }
            // Simulate fresh enrollment on 1.2 with the new 5m selection.
            try (ReverseSession conn = ReverseSession.connect(phone.accept(), ssl.getSocketFactory(), host)) {
                try {
                    conn.report(key, 300, legacyCode);
                    throw new AssertionError("Expected unsupported compression to require reconnect");
                } catch (ReverseSession.Rejected denied) {
                    throw denied;
                } catch (IOException reconnect) {
                    // The initial pairing must survive this reconnect without replaying the PIN.
                }
            }
            try (ReverseSession conn = ReverseSession.connect(phone.accept(), ssl.getSocketFactory(), host)) {
                if (!conn.report(key, 300, null).equals("legacy-hour")) {
                    throw new AssertionError("No compatible legacy report");
                }
            }
        }
    }
}
