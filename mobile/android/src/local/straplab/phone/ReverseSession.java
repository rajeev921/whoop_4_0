package local.straplab.phone;

import java.io.BufferedInputStream;
import java.io.Closeable;
import java.io.DataInputStream;
import java.io.EOFException;
import java.io.IOException;
import java.io.OutputStream;
import java.net.Socket;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;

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

    public static final class Rejected extends IOException {
        private static final long serialVersionUID = 1L;
        public final int code;
        Rejected(int code) { this.code = code; }
    }

    private ReverseSession(SSLSocket socket) throws IOException {
        this.socket = socket;
        input = new DataInputStream(new BufferedInputStream(socket.getInputStream()));
        output = socket.getOutputStream();
    }

    public static ReverseSession connect(Socket accepted, SSLSocketFactory factory, String hostname)
            throws IOException {
        try {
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

    /** No application bytes are written until TLS authenticates the Mac. */
    public String report(String key, int span, String pin) throws IOException {
        if (key == null || !key.matches("[0-9a-f]{64}")
                || (pin != null && !pin.matches("[0-9]{10}"))
                || (span != 3600 && span != 21600 && span != 86400 && span != 604800)) {
            throw new IOException("Invalid report request");
        }
        String line = "REPORT " + key + " " + span + " " + (pin == null ? "-" : pin) + "\n";
        return request(line, null);
    }

    public String sync(String key, byte[] payload) throws IOException {
        if (key == null || !key.matches("[0-9a-f]{64}") || payload == null
                || payload.length == 0 || payload.length > UPLOAD_LIMIT) {
            throw new IOException("Invalid sync request");
        }
        return request("SYNC " + key + " " + payload.length + "\n", payload);
    }

    // Both the foreground report and background replica share this TLS stream.
    // Never let one caller read the other caller's reply, including on timeout.
    private synchronized String request(String line, byte[] payload) throws IOException {
        try {
            output.write(line.getBytes(StandardCharsets.US_ASCII));
            if (payload != null) output.write(payload);
            return response();
        } catch (Rejected denied) {
            throw denied;
        } catch (IOException lost) {
            try { close(); } catch (IOException ignored) { }
            throw lost;
        }
    }

    private String response() throws IOException {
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
        return StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(body)).toString();
    }

    @Override public void close() throws IOException { socket.close(); }
}
