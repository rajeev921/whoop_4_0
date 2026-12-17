package local.straplab.phone;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.IpPrefix;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;
import android.os.Build;
import android.os.SystemClock;

import java.io.Closeable;
import java.io.IOException;
import java.net.Inet4Address;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketTimeoutException;

import javax.net.ssl.SSLException;
import javax.net.ssl.SSLSocketFactory;

/** Shared by the foreground recorder and viewer. Never binds to all interfaces. */
final class PixelListener implements Closeable {
    private static final int PORT = 28445;
    private final Context app;
    private final ConnectivityManager connectivity;
    private final NsdManager nsd;
    private final Runnable changed;
    private final Thread worker;
    private volatile boolean closed;
    private volatile String address;
    private ServerSocket listener;
    private Socket pending, peer;
    private ReverseSession session;
    private boolean trustError;

    PixelListener(Context app, Runnable changed) {
        this.app = app;
        this.changed = changed;
        connectivity = app.getSystemService(ConnectivityManager.class);
        nsd = app.getSystemService(NsdManager.class);
        worker = new Thread(this::run, "StrapLab Wi-Fi");
        worker.start();
    }

    String address() { return address; }

    private LinkAddress privateWifi(Network network) {
        if (network == null || !network.equals(connectivity.getActiveNetwork())) return null;
        NetworkCapabilities caps = connectivity.getNetworkCapabilities(network);
        if (caps == null || !caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
                || caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) return null;
        LinkProperties properties = connectivity.getLinkProperties(network);
        if (properties != null) {
            for (LinkAddress link : properties.getLinkAddresses()) {
                if (link.getAddress() instanceof Inet4Address && link.getAddress().isSiteLocalAddress()
                        && link.getPrefixLength() >= 8) return link;
            }
        }
        return null;
    }

    private void run() {
        while (!closed) {
            try {
                Network wifi = connectivity.getActiveNetwork();
                LinkAddress link = privateWifi(wifi);
                if (link != null) listen(wifi, link);
            } catch (IOException | SecurityException | IllegalStateException unavailable) {
                // A network switch or a busy port must not discard the offline view.
            } finally {
                synchronized (this) { release(); }
                if (address != null) {
                    address = null;
                    changed.run();
                }
            }
            if (!closed) {
                try { Thread.sleep(2000); }
                catch (InterruptedException stopped) { return; }
            }
        }
    }

    private void listen(Network wifi, LinkAddress link) throws IOException {
        String hostname = MacClient.hostname(app);
        String service = MacClient.serviceName(app);
        SSLSocketFactory factory = (SSLSocketFactory)SSLSocketFactory.getDefault();
        IpPrefix subnet = new IpPrefix(link.getAddress(), link.getPrefixLength());
        try (ServerSocket server = new ServerSocket()) {
            synchronized (this) {
                if (closed) return;
                listener = server;
            }
            server.setReuseAddress(true);
            server.bind(new InetSocketAddress(link.getAddress(), PORT), 3);
            server.setSoTimeout(2500);
            address = link.getAddress().getHostAddress();
            changed.run();
            Advertisement registration = null;
            long nextAdvertisement = 0;
            try {
                while (!closed && link.equals(privateWifi(wifi))) {
                    // A transient discovery error used to leave the phone
                    // undiscoverable until Wi-Fi changed. Keep the listener
                    // and any authenticated session open while retrying.
                    if (nsd != null && Build.VERSION.SDK_INT >= 33
                            && (registration == null || registration.failed)
                            && SystemClock.elapsedRealtime() >= nextAdvertisement) {
                        nextAdvertisement = SystemClock.elapsedRealtime() + 30_000L;
                        registration = advertise(wifi, service);
                    }
                    Socket remote;
                    try { remote = server.accept(); }
                    catch (SocketTimeoutException poll) { continue; }
                    if (!remote.getInetAddress().isSiteLocalAddress()
                            || !subnet.contains(remote.getInetAddress())) {
                        quietClose(remote);
                        continue;
                    }
                    authenticate(remote, factory, hostname);
                }
            } finally {
                if (registration != null && !registration.failed) {
                    try { nsd.unregisterService(registration); }
                    catch (IllegalArgumentException | IllegalStateException | SecurityException ignored) { }
                }
            }
        }
    }

    private static final class Advertisement implements NsdManager.RegistrationListener {
        volatile boolean failed;
        @Override public void onServiceRegistered(NsdServiceInfo service) { }
        @Override public void onServiceUnregistered(NsdServiceInfo service) { }
        @Override public void onRegistrationFailed(NsdServiceInfo service, int code) { failed = true; }
        @Override public void onUnregistrationFailed(NsdServiceInfo service, int code) { }
    }

    private Advertisement advertise(Network wifi, String instance) {
        // Restrict announcements to this Wi-Fi network. Older OS versions can
        // still use the address shown in the app with manual Mac setup.
        if (nsd == null || Build.VERSION.SDK_INT < 33) return null;
        NsdServiceInfo info = new NsdServiceInfo();
        info.setServiceType("_straplab._tcp.");
        info.setServiceName(instance);
        info.setPort(PORT);
        info.setNetwork(wifi);
        Advertisement registration = new Advertisement();
        try {
            nsd.registerService(info, NsdManager.PROTOCOL_DNS_SD, registration);
            return registration;
        } catch (SecurityException | IllegalArgumentException | IllegalStateException unavailable) {
            return null;
        }
    }

    private void authenticate(Socket remote, SSLSocketFactory factory, String hostname) {
        synchronized (this) {
            if (closed) { quietClose(remote); return; }
            pending = remote;
        }
        try {
            ReverseSession candidate = ReverseSession.connect(remote, factory, hostname);
            synchronized (this) {
                if (closed) { quietClose(remote); return; }
                // A genuine Mac may reconnect while the user is entering a code.
                // An unauthenticated peer can never evict a working connection.
                quietClose(peer);
                peer = remote;
                session = candidate;
                trustError = false;
                notifyAll();
            }
            changed.run();
        } catch (IOException | IllegalArgumentException failed) {
            quietClose(remote);
            synchronized (this) { trustError = failed instanceof SSLException; }
        } finally {
            synchronized (this) { pending = null; }
        }
    }

    synchronized ReverseSession connected() { return session; }

    synchronized ReverseSession await() throws IOException {
        long deadline = SystemClock.elapsedRealtime() + 10000;
        while (!closed && session == null) {
            long left = deadline - SystemClock.elapsedRealtime();
            if (left <= 0) break;
            try { wait(left); }
            catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw new IOException(interrupted);
            }
        }
        if (closed || session == null) {
            if (trustError && !closed) throw new SSLException("Could not verify the Mac");
            throw new SocketTimeoutException();
        }
        return session;
    }

    synchronized void discard(ReverseSession failed) {
        if (session != failed) return;
        quietClose(peer);
        peer = null;
        session = null;
    }

    private static void quietClose(Closeable handle) {
        if (handle != null) try { handle.close(); } catch (IOException ignored) { }
    }

    private void release() {
        quietClose(listener);
        quietClose(pending);
        quietClose(peer);
        listener = null;
        pending = peer = null;
        session = null;
        notifyAll();
    }

    @Override public synchronized void close() {
        closed = true;
        release();
        worker.interrupt();
    }
}
