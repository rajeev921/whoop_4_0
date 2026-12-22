package local.straplab.phone;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.Closeable;
import java.io.DataInputStream;
import java.io.EOFException;
import java.io.IOException;
import java.io.OutputStream;
import java.net.Socket;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.zip.GZIPInputStream;
import java.util.zip.GZIPOutputStream;

import javax.net.ssl.SSLParameters;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;

/** The Mac initiates TCP. Android remains the authenticated TLS server's client. */
public final class ReverseSession implements Closeable {
    static final int LIMIT = 2 * 1024 * 1024;
    static final int UPLOAD_LIMIT = 512 * 1024;
    private final SSLSocket socket;
    private final DataInputStream input;
    private final OutputStream output;
    private static volatile boolean gzipReportSupported = true;
    private static volatile boolean gzipSyncSupported = true;
    // Read by the single sync worker only. Concurrent REPORT calls never touch these.
    int syncUploaded, syncDownloaded;

    public static final class Rejected extends IOException {
        private static final long serialVersionUID = 1L;
        public final int code;
        Rejected(int code) { this.code = code; }
    }

    private ReverseSession(SSLSocket socket) throws IOException {
        this.socket = socket;
        input = new DataInputStream(new BufferedInputStream(socket.getInputStream()));
        // Avoid a separate tiny TLS write for the SYNC header. Each request
        // still flushes before reading its response, including REPORT and PIN.
        output = new BufferedOutputStream(socket.getOutputStream(), 16 * 1024);
    }

    public static ReverseSession connect(Socket accepted, SSLSocketFactory factory, String hostname)
            throws IOException {
        try {
            accepted.setTcpNoDelay(true);
            accepted.setSoTimeout(5000);
            SSLSocket tls = (SSLSocket)factory.createSocket(accepted, hostname, accepted.getPort(), true);
            tls.setUseClientMode(true);
            SSLParameters parameters = tls.getSSLParameters();
            parameters.setEndpointIdentificationAlgorithm("HTTPS");
            tls.setSSLParameters(parameters);
            tls.startHandshake();
            tls.setSoTimeout(12000);
            return new ReverseSession(tls);
        } catch (IOException | RuntimeException error) {
            accepted.close();
            throw error;
        }
    }

    private static byte[] gzip(byte[] raw) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream(raw.length / 2 + 64);
        try (GZIPOutputStream gz = new GZIPOutputStream(out)) {
            gz.write(raw);
        }
        return out.toByteArray();
    }

    private static byte[] gunzip(byte[] compressed) throws IOException {
        try (GZIPInputStream gz = new GZIPInputStream(new ByteArrayInputStream(compressed));
             ByteArrayOutputStream out = new ByteArrayOutputStream(compressed.length * 3)) {
            byte[] buf = new byte[8192];
            int n;
            while ((n = gz.read(buf)) != -1) {
                if (n > LIMIT - out.size()) throw new IOException("Report too large");
                out.write(buf, 0, n);
            }
            return out.toByteArray();
        }
    }

    /** No application bytes are written until TLS authenticates the Mac. */
    public String report(String key, int span, String pin) throws IOException {
        if (key == null || !key.matches("[0-9a-f]{64}")
                || (pin != null && !pin.matches("[0-9]{10}"))
                || (span != 300 && span != 3600 && span != 21600 && span != 86400 && span != 604800)) {
            throw new IOException("Invalid report request");
        }
        // Enroll once with a request understood by 1.2. A legacy Mac closes
        // the connection on REPORTZ or 300 before it can process the PIN.
        int legacySpan = span == 300 ? 3600 : span;
        if (pin != null) {
            String enrolled = fetchReport(key, legacySpan, pin, false);
            if (span == legacySpan || !gzipReportSupported) return enrolled;
            // A 5-minute selection needs one more request, now without a PIN.
        }
        if (gzipReportSupported) {
            try {
                return fetchReport(key, span, null, true);
            } catch (Rejected denied) {
                if (denied.code != 400) throw denied;
                gzipReportSupported = false;
                try { close(); } catch (IOException ignored) { }
                throw new IOException("Peer does not support REPORTZ; retrying uncompressed");
            }
        }
        return fetchReport(key, legacySpan, null, false);
    }

    // The Mac can still be building its first report. Each attempt releases
    // the request lock before waiting so the recorder can exchange frames.
    // A retry authenticates only with the key, never a spent pairing code.
    private String fetchReport(String key, int span, String pin, boolean zipped) throws IOException {
        String prefix = (zipped ? "REPORTZ " : "REPORT ") + key + " " + span + " ";
        long start = System.nanoTime();
        for (int attempt = 0; ; attempt++) {
            try {
                return request(prefix + (attempt == 0 && pin != null ? pin : "-") + "\n", null, zipped);
            } catch (Rejected denied) {
                if (denied.code != 503 || System.nanoTime()-start >= 75_000_000_000L) throw denied;
                try {
                    Thread.sleep(Math.min(2000, 500 + attempt*250));
                } catch (InterruptedException stopped) {
                    Thread.currentThread().interrupt();
                    throw new IOException("Report interrupted", stopped);
                }
            }
        }
    }

    public String sync(String key, byte[] payload) throws IOException {
        if (key == null || !key.matches("[0-9a-f]{64}") || payload == null
                || payload.length == 0 || payload.length > UPLOAD_LIMIT) {
            throw new IOException("Invalid sync request");
        }
        if (gzipSyncSupported && payload.length > 512) {
            byte[] compressed = gzip(payload);
            if (compressed.length < payload.length) {
                try {
                    return request("SYNCZ " + key + " " + compressed.length + "\n", compressed, true);
                } catch (Rejected denied) {
                    if (denied.code != 400) throw denied;
                    gzipSyncSupported = false;
                    try { close(); } catch (IOException ignored) { }
                    throw new IOException("Peer does not support SYNCZ; retrying uncompressed");
                }
            }
        }
        return request("SYNC " + key + " " + payload.length + "\n", payload, false);
    }

    // Both the foreground report and background replica share this TLS stream.
    // Never let one caller read the other caller's reply, including on timeout.
    private synchronized String request(String line, byte[] payload, boolean zipped) throws IOException {
        try {
            output.write(line.getBytes(StandardCharsets.US_ASCII));
            if (payload != null) output.write(payload);
            String result = response(zipped, payload != null);
            if (payload != null) syncUploaded = payload.length;
            return result;
        } catch (Rejected denied) {
            throw denied;
        } catch (IOException lost) {
            try { close(); } catch (IOException ignored) { }
            throw lost;
        }
    }

    private String response(boolean zipped, boolean sync) throws IOException {
        output.flush();
        StringBuilder head = new StringBuilder(11);
        while (true) {
            int b = input.read();
            if (b < 0) throw new EOFException();
            if (b == '\n') break;
            if (head.length() >= 11 || (b != ' ' && (b < '0' || b > '9'))) {
                throw new IOException("Malformed response header");
            }
            head.append((char)b);
        }
        String header = head.toString();
        if (header.matches("(400|401|403|429|503) 0")) {
            throw new Rejected(Integer.parseInt(header.substring(0, 3)));
        }
        if (!header.matches("200 [1-9][0-9]{0,6}")) throw new IOException("Unexpected report status");
        int length = Integer.parseInt(header.substring(4));
        if (length > LIMIT) throw new IOException("Report too large");
        byte[] body = new byte[length];
        input.readFully(body);
        if (sync) syncDownloaded = body.length;
        if (zipped) body = gunzip(body);
        return StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(body)).toString();
    }

    @Override public void close() throws IOException { socket.close(); }
}
