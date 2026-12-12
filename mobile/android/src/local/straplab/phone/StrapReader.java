package local.straplab.phone;

import android.Manifest;
import android.annotation.SuppressLint;
import android.os.SystemClock;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothGatt;
import android.bluetooth.BluetoothGattCallback;
import android.bluetooth.BluetoothGattCharacteristic;
import android.bluetooth.BluetoothGattDescriptor;
import android.bluetooth.BluetoothGattService;
import android.bluetooth.BluetoothManager;
import android.bluetooth.BluetoothProfile;
import android.bluetooth.le.BluetoothLeScanner;
import android.bluetooth.le.ScanCallback;
import android.bluetooth.le.ScanFilter;
import android.bluetooth.le.ScanRecord;
import android.bluetooth.le.ScanResult;
import android.bluetooth.le.ScanSettings;
import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.ParcelUuid;
import android.util.Base64;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.UUID;

/**
 * Owned by RecorderService. All GATT operations run serially on the main looper.
 * A Mac CoreBluetooth identifier cannot be used as an Android Bluetooth address.
 * Only the owner-confirmed Android peer may reconnect. Never issue receipts,
 * change the clock, or copy unsolicited history/firmware packets.
 */
@SuppressLint("MissingPermission")
@SuppressWarnings("deprecation") // Legacy BLE callbacks and writes support Android 10–12.
public final class StrapReader {
    public interface Listener {
        void status(String message);
        void found(String label, Runnable confirm);
        void pulse(int bpm, double[] rrMillis, long millis);
        void battery(double percentage);
        void data();
        void released();
    }

    private static UUID sig(String code) {
        return UUID.fromString("0000" + code + "-0000-1000-8000-00805f9b34fb");
    }

    private static UUID whoop(int code) {
        return UUID.fromString("6108000" + code + "-8d6d-82b8-614a-1c8cb0f8dcc6");
    }

    private static final UUID SERVICE = whoop(1), WRITE = whoop(2), RESPONSE = whoop(3), DATA = whoop(5);
    private static final UUID HR_SERVICE = sig("180d"), HR = sig("2a37"), CCCD = sig("2902");
    private static final UUID BATTERY_SERVICE = sig("180f"), LEVEL = sig("2a19");
    private final Context context;
    private final PixelStore store;
    private final long cutoff;
    private final RecordingMode mode;
    private final Listener listener;
    private final SharedPreferences preferences;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private boolean active;
    private int generation;
    private String pin;
    private BluetoothLeScanner scanner;
    private ScanCallback scan;
    private BluetoothDevice selected;
    private BluetoothGatt link;
    private BluetoothGattCharacteristic control;
    private PulseDecoder decoder, replies;
    private LiveGuard guard;
    private int sequence, writing, fwSequence, batterySequence;
    private long busySince, nextBattery, nextQuery, queryDeadline, firmwareDeadline;
    private boolean reading, rawOn, rawReceived, forceStandard, closing, recovering;
    private BluetoothGattCharacteristic standard;
    private final Runnable maintain = () -> safely(this::monitor);
    private final Runnable closeTimeout = this::closed;
    private boolean vendor, enabled, received, discovering, pulsePresent;
    private Runnable deadline;

    StrapReader(Context context, Listener listener, long cutoff, RecordingMode mode) {
        this.context = context.getApplicationContext();
        this.store = PixelStore.get(context);
        this.cutoff = cutoff;
        this.mode = mode;
        this.listener = listener;
        preferences = context.getSharedPreferences("strap-reader", Context.MODE_PRIVATE);
    }

    public boolean isActive() { return active; }
    boolean isClosing() { return closing; }

    private boolean granted(String permission) {
        return context.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED;
    }

    public void start() {
        if (active || closing) return;
        active = true;
        generation++;
        forceStandard = mode == RecordingMode.STANDARD;
        selected = null;
        pin = preferences.getString("confirmed", null);
        safely(() -> {
            boolean missing = Build.VERSION.SDK_INT >= 31
                    ? !granted(Manifest.permission.BLUETOOTH_SCAN) || !granted(Manifest.permission.BLUETOOTH_CONNECT)
                    : !granted(Manifest.permission.ACCESS_FINE_LOCATION);
            if (missing) {
                finish("Allow nearby Bluetooth access to read your strap.");
                return;
            }
            BluetoothManager manager = context.getSystemService(BluetoothManager.class);
            BluetoothAdapter adapter = manager == null ? null : manager.getAdapter();
            if (adapter == null || !adapter.isEnabled() || adapter.getBluetoothLeScanner() == null) {
                finish("Turn on Bluetooth to read your strap.");
                return;
            }
            scanner = adapter.getBluetoothLeScanner();
            scan = new ScanCallback() {
                @Override public void onScanResult(int type, ScanResult result) {
                    ui.post(() -> {
                        if (this == scan) safely(() -> candidate(result));
                    });
                }

                @Override public void onScanFailed(int code) {
                    ui.post(() -> {
                        if (this == scan) finish("Bluetooth scan unavailable.");
                    });
                }
            };
            listener.status(pin == null ? "Looking for your WHOOP 4.0…" : "Looking for your saved strap…");
            scanner.startScan(Arrays.asList(filter(SERVICE), filter(HR_SERVICE)),
                    new ScanSettings.Builder().setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY).build(), scan);
            timeout(15000, () -> finish("Waiting for your strap nearby."));
        });
    }

    private static ScanFilter filter(UUID service) {
        return new ScanFilter.Builder().setServiceUuid(new ParcelUuid(service)).build();
    }

    private static String identity(BluetoothDevice device) {
        try {
            byte[] raw = device.getAddress().getBytes(StandardCharsets.US_ASCII);
            return Base64.encodeToString(MessageDigest.getInstance("SHA-256").digest(raw), Base64.NO_WRAP);
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    private void candidate(ScanResult result) {
        ScanRecord record = result.getScanRecord();
        List<ParcelUuid> ids = record == null ? null : record.getServiceUuids();
        if (ids == null) return;
        BluetoothDevice device = result.getDevice();
        String name = record.getDeviceName();
        if (name == null) name = device.getName();
        boolean named = name != null && name.toUpperCase(Locale.ROOT).startsWith("WHOOP");
        if (!ids.contains(new ParcelUuid(SERVICE))
                && !(named && ids.contains(new ParcelUuid(HR_SERVICE)))) return;
        if (pin != null) {
            if (!pin.equals(identity(device))) return;
            selected = device;
            endScan();
            connect();
            return;
        }
        // Never select the strongest nearby strap automatically.
        if (selected != null) {
            if (!selected.equals(device)) finish("Multiple straps nearby. Isolate yours and try again.");
            return;
        }
        selected = device;
        int session = generation;
        timeout(2500, () -> {
            endScan();
            String label = "One WHOOP nearby · address ending " + device.getAddress().substring(12);
            listener.found(label + ". Confirm only if this is your strap.", () -> {
                if (active && generation == session && link == null && selected == device) safely(this::connect);
            });
        });
    }

    private void endScan() {
        ScanCallback old = scan;
        scan = null;
        if (old != null) {
            try { scanner.stopScan(old); } catch (SecurityException | IllegalStateException ignored) { }
        }
        scanner = null;
    }

    private void safely(Runnable action) {
        if (!active) return;
        try {
            action.run();
        } catch (SecurityException denied) {
            finish("Bluetooth permission unavailable. Check Nearby devices.");
        } catch (IllegalStateException unavailable) {
            finish("Bluetooth unavailable. Turn it on and try again.");
        }
    }

    private void timeout(int ms, Runnable action) {
        if (deadline != null) ui.removeCallbacks(deadline);
        deadline = () -> safely(action);
        ui.postDelayed(deadline, ms);
    }

    private static long now() { return SystemClock.elapsedRealtime(); }

    private void connect() {
        if (pin != null && !pin.equals(identity(selected))) {
            finish("The device does not match your saved strap.");
            return;
        }
        listener.status(forceStandard ? "Trying standard pulse…" : "Connecting to your strap…");
        decoder = new PulseDecoder();
        replies = new PulseDecoder();
        discovering = received = enabled = reading = rawOn = rawReceived = recovering = false;
        pulsePresent = false;
        writing = 0;
        fwSequence = batterySequence = -1;
        standard = control = null;
        link = selected.connectGatt(context, false, callbacks, BluetoothDevice.TRANSPORT_LE);
        if (link == null) finish("The strap is unavailable.");
        else timeout(18000, this::lost);
    }

    private void lost() { finish("Signal lost."); }

    private void discover(BluetoothGatt g) {
        if (discovering) return;
        discovering = true;
        timeout(15000, this::lost);
        if (!g.discoverServices()) lost();
    }

    private void fallback() {
        // Never subscribe to vendor and SIG pulse together on this hardware.
        if (vendor && standard != null && !forceStandard) {
            forceStandard = true;
            listener.status("Compact pulse unavailable. Switching to standard pulse…");
            release();
        } else {
            finish("No usable pulse. Check strap contact.");
        }
    }

    private void configure() {
        BluetoothGattService service = link.getService(SERVICE);
        if (service == null) {
            finish("WHOOP 4.0 service missing. No strap data accepted.");
            return;
        }
        BluetoothGattCharacteristic write = mode == RecordingMode.CONTROLS
                ? service.getCharacteristic(WRITE) : null;
        if (write != null && (write.getProperties() & BluetoothGattCharacteristic.PROPERTY_WRITE) != 0
                && service.getCharacteristic(DATA) != null && service.getCharacteristic(RESPONSE) != null) {
            control = write;
        }
        BluetoothGattService hr = link.getService(HR_SERVICE);
        standard = hr == null ? null : hr.getCharacteristic(HR);
        if (standard == null && control == null) {
            finish(mode == RecordingMode.STANDARD
                    ? "This strap is not offering standard heart rate."
                    : "No compatible live measurement service.");
            return;
        }
        if (pin == null) {
            pin = identity(selected);
            if (!preferences.edit().putString("confirmed", pin).commit()) {
                finish("Could not save your strap. Check phone storage.");
                return;
            }
        }
        vendor = control != null && !forceStandard;
        long remaining = preferences.getLong("resume-raw",0) - System.currentTimeMillis();
        if (pending(63)) remaining = Math.max(remaining,LiveGuard.RETRY);
        guard = new LiveGuard(now(), Math.min(remaining, LiveGuard.RETRY));
        recovering = true;
        beginStream();
    }

    private void beginStream() {
        // Clean up any interrupted stop on this same confirmed strap first.
        if (control != null && (pending(63) || pending(3))) {
            if (write(pending(63) ? -63 : -3)) return;
            vendor = false;
        }
        recovering = false;
        if (vendor) {
            if (!subscribe(link.getService(SERVICE).getCharacteristic(RESPONSE))) fallback();
        } else if (standard == null || !subscribe(standard)) {
            finish("Passive heart rate unavailable.");
        }
    }

    private boolean subscribe(BluetoothGattCharacteristic ch) {
        if (mode == RecordingMode.STANDARD && !HR.equals(ch.getUuid())) return false;
        BluetoothGattDescriptor descriptor = ch.getDescriptor(CCCD);
        if (descriptor == null || !link.setCharacteristicNotification(ch, true)) return false;
        int flags = ch.getProperties();
        byte[] value;
        if ((flags & BluetoothGattCharacteristic.PROPERTY_NOTIFY) != 0) {
            value = BluetoothGattDescriptor.ENABLE_NOTIFICATION_VALUE;
        } else if ((flags & BluetoothGattCharacteristic.PROPERTY_INDICATE) != 0) {
            value = BluetoothGattDescriptor.ENABLE_INDICATION_VALUE;
        } else return false;
        if (Build.VERSION.SDK_INT >= 33) return link.writeDescriptor(descriptor, value) == 0;
        return descriptor.setValue(value) && link.writeDescriptor(descriptor);
    }

    private boolean pending(int code) {
        return mode.allowsCommand(-code) && preferences.getBoolean("pending-" + code, false);
    }

    // Negative codes stop an existing stream. Persist intent before enabling.
    private boolean write(int operation) {
        if (!mode.allowsCommand(operation) || writing != 0 || reading
                || link == null || control == null) return false;
        boolean enable = operation == 3 || operation == 63;
        if (enable && !preferences.edit().putBoolean("pending-" + operation,true).commit()) return false;
        int seq = sequence++ & 255;
        byte[] payload = PulseDecoder.command(Math.abs(operation),seq,enable);
        int writeType = BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT;
        boolean sent;
        if (Build.VERSION.SDK_INT >= 33) {
            sent = link.writeCharacteristic(control,payload,writeType) == 0;
        } else {
            control.setWriteType(writeType);
            sent = control.setValue(payload) && link.writeCharacteristic(control);
        }
        if (sent) {
            writing = operation;
            busySince = now();
            if (operation == 7) {
                fwSequence = seq;
                firmwareDeadline = busySince + 10000;
            } else if (operation == 26) {
                batterySequence = seq;
                queryDeadline = busySince + 10000;
            }
        }
        return sent;
    }

    private void subscribed(UUID channel) {
        if (vendor && RESPONSE.equals(channel)) {
            if (!subscribe(link.getService(SERVICE).getCharacteristic(DATA))) fallback();
        } else if (vendor && DATA.equals(channel)) {
            enabled = write(3);
            if (!enabled) fallback();
        } else if (!vendor && HR.equals(channel)) {
            streaming();
        }
    }

    private void written(int status) {
        int operation = writing;
        writing = 0;
        boolean ok = status == BluetoothGatt.GATT_SUCCESS;
        if (operation < 0 && ok) preferences.edit().remove("pending-" + Math.abs(operation)).apply();
        if (closing) {
            if (operation < 0 && !ok) closed();
            else drain();
            return;
        }
        if (recovering) {
            if (ok) beginStream();
            else {
                vendor = recovering = false;
                if (standard == null || !subscribe(standard)) finish("Previous stream stop unconfirmed.");
            }
        } else if (operation == 3) {
            if (ok) streaming();
            else fallback();
        } else if (operation == 63 && !ok) {
            pauseRaw();
        } else if (operation == -63 && !ok) {
            finish("High-rate stop unconfirmed.");
        }
    }

    private void streaming() {
        if (!received) listener.status("Connected. Waiting for pulse…");
        timeout(15000, this::fallback);
        nextQuery = nextBattery = 0;
        if (vendor) write(7);
        monitor();
    }

    private void pauseRaw() {
        deferRaw();
        rawOn = rawReceived = false;
        if (!write(-63)) finish("High-rate stop unconfirmed.");
        else listener.status("Compact recording · high rate paused");
    }

    private void deferRaw() {
        if (guard != null) guard.pause(now());
        preferences.edit().putLong("resume-raw",System.currentTimeMillis() + LiveGuard.RETRY).apply();
    }

    private void monitor() {
        long time = now();
        if (writing != 0 || reading) {
            if (time - busySince > 6000) {
                finish("Bluetooth request timed out.");
                return;
            }
        } else if (rawOn && !guard.allow(time,true,store.canRecordRaw())) {
            pauseRaw();
        } else if (time >= nextBattery) {
            nextBattery = time + 60000;
            BluetoothGattService battery = link.getService(BATTERY_SERVICE);
            BluetoothGattCharacteristic c = battery == null ? null : battery.getCharacteristic(LEVEL);
            if (c != null && (c.getProperties() & BluetoothGattCharacteristic.PROPERTY_READ) != 0) {
                reading = link.readCharacteristic(c);
                busySince = time;
            }
        } else if (vendor && time >= nextQuery) {
            nextQuery = time + 60000;
            write(26);
        } else if (vendor && received && !rawOn && guard.allow(time,false,store.canRecordRaw())) {
            rawOn = write(63);
            if (rawOn) guard.burst(time);
            else pauseRaw();
        }
        if (active && !closing) ui.postDelayed(maintain,2000);
    }

    private long since() { return Math.max(cutoff,store.since()); }

    private void takeCharge(byte[] raw, double value, boolean precise, long millis) {
        if (millis < since()) return;
        store.record(millis,precise ? "response" : "battery",raw,null,null,value);
        if (guard.charge(now(),value,precise)) listener.battery(value);
    }

    private void response(byte[] raw, long millis) {
        if (now() <= firmwareDeadline && PulseDecoder.supportedFirmware(raw,fwSequence)) {
            guard.supported = true;
            fwSequence = -1;
        } else if (now() <= queryDeadline) {
            Double charge = PulseDecoder.charge(raw,batterySequence);
            if (charge != null) {
                batterySequence = -1;
                takeCharge(raw,charge,true,millis);
            }
        }
    }

    private void notifyPulse(PulseDecoder.Sample sample, byte[] raw, long millis) {
        if (millis < since()) return;
        // Keep a structurally valid compact packet with zero BPM for later
        // analysis, but never invent a pulse or count it as a valid beat.
        if (sample == null && (!vendor || (raw[13] & 255) > 4)) return;
        store.record(millis,vendor ? "data" : "hr",raw,sample == null ? null : sample.bpm,
                sample == null ? null : sample.rrMillis,null);
        if (!received || pulsePresent != (sample != null)) {
            pulsePresent = sample != null;
            if (!pulsePresent) listener.status("Recording sensors · waiting for pulse");
            else if (rawReceived) listener.status("Recording pulse + high-rate sensors");
            else listener.status(vendor ? "Recording compact pulse" : "Recording standard pulse");
        }
        if (!received) listener.data();
        received = true;
        timeout(15000, this::fallback);
        if (sample != null) listener.pulse(sample.bpm,sample.rrMillis,millis);
    }

    private void incoming(UUID channel, byte[] value, long millis) {
        if (!vendor && HR.equals(channel)) {
            notifyPulse(PulseDecoder.standard(value),value,millis);
        } else if (vendor && RESPONSE.equals(channel)) {
            for (byte[] raw : replies.frames(value)) response(raw,millis);
        } else if (vendor && enabled && DATA.equals(channel)) {
            for (byte[] raw : decoder.frames(value)) {
                if (millis < since() || !PulseDecoder.recent(raw,millis,since())) continue;
                if (raw[4] == 40) {
                    notifyPulse(PulseDecoder.compact(raw),raw,millis);
                } else if (rawOn && PulseDecoder.burst(raw)) {
                    guard.burst(now());
                    store.record(millis,"data",raw,null,null,null);
                    timeout(15000, this::fallback);
                    if (!rawReceived) {
                        listener.status(pulsePresent ? "Recording pulse + high-rate sensors"
                                : "Recording high-rate sensors · waiting for pulse");
                    }
                    rawReceived = true;
                }
            }
        }
    }

    private void dispatch(BluetoothGatt g, Runnable action) {
        ui.post(() -> {
            if (link == g && !closing) safely(action);
        });
    }

    private final BluetoothGattCallback callbacks = new BluetoothGattCallback() {
        @Override public void onConnectionStateChange(BluetoothGatt g, int status, int state) {
            ui.post(() -> {
                if (link != g) return;
                if (status != BluetoothGatt.GATT_SUCCESS || state == BluetoothProfile.STATE_DISCONNECTED) {
                    if (pending(63)) deferRaw();
                    if (closing) closed();
                    else lost();
                } else if (!closing && state == BluetoothProfile.STATE_CONNECTED && !discovering) {
                    safely(() -> {
                        if (g.requestMtu(247)) timeout(4000, () -> discover(g));
                        else discover(g);
                    });
                }
            });
        }

        @Override public void onMtuChanged(BluetoothGatt g, int mtu, int status) {
            dispatch(g, () -> discover(g));
        }

        @Override public void onServicesDiscovered(BluetoothGatt g, int status) {
            dispatch(g, () -> {
                if (status == BluetoothGatt.GATT_SUCCESS) configure();
                else lost();
            });
        }

        @Override public void onDescriptorWrite(BluetoothGatt g, BluetoothGattDescriptor d, int status) {
            dispatch(g, () -> {
                if (status == BluetoothGatt.GATT_SUCCESS) subscribed(d.getCharacteristic().getUuid());
                else fallback();
            });
        }

        @Override public void onCharacteristicWrite(BluetoothGatt g, BluetoothGattCharacteristic c, int status) {
            ui.post(() -> {
                if (link != g || !WRITE.equals(c.getUuid())) return;
                if (closing) written(status);
                else safely(() -> written(status));
            });
        }

        @Override public void onCharacteristicChanged(BluetoothGatt g, BluetoothGattCharacteristic c) {
            byte[] value = c.getValue();
            if (value != null) onCharacteristicChanged(g, c, value.clone());
        }

        @Override public void onCharacteristicChanged(BluetoothGatt g, BluetoothGattCharacteristic c, byte[] value) {
            long millis = System.currentTimeMillis();
            dispatch(g, () -> incoming(c.getUuid(),value,millis));
        }

        @Override public void onCharacteristicRead(BluetoothGatt g, BluetoothGattCharacteristic c, int status) {
            byte[] value = c.getValue();
            onCharacteristicRead(g,c,value != null ? value.clone() : new byte[0],status);
        }

        @Override public void onCharacteristicRead(BluetoothGatt g, BluetoothGattCharacteristic c, byte[] value, int status) {
            long millis = System.currentTimeMillis();
            ui.post(() -> {
                if (link != g) return;
                reading = false;
                if (closing) drain();
                else if (status == BluetoothGatt.GATT_SUCCESS && LEVEL.equals(c.getUuid())
                        && value.length == 1 && (value[0] & 255) <= 100) {
                    takeCharge(value,value[0] & 255,false,millis);
                }
            });
        }
    };

    private void release() {
        if (deadline != null) ui.removeCallbacks(deadline);
        ui.removeCallbacks(maintain);
        if (closing) return;
        closing = true;
        ui.postDelayed(closeTimeout,3000);
        drain();
    }

    private void drain() {
        if (writing != 0 || reading) return;
        try {
            if (control != null && (pending(63) || pending(3)) && write(pending(63) ? -63 : -3)) return;
        } catch (SecurityException | IllegalStateException ignored) { }
        closed();
    }

    private void closed() {
        ui.removeCallbacks(closeTimeout);
        closing = false;
        BluetoothGatt old = link;
        link = null;
        control = null;
        reading = false;
        writing = 0;
        if (old != null) {
            try { old.disconnect(); } catch (SecurityException | IllegalStateException ignored) { }
            try { old.close(); } catch (SecurityException | IllegalStateException ignored) { }
        }
        if (active) timeout(1200,this::connect);
        else listener.released();
    }

    private void finish(String message) {
        stop();
        listener.status(message);
    }

    public void stop() {
        active = false;
        generation++;
        endScan();
        release();
        selected = null;
        decoder = replies = null;
    }
}
