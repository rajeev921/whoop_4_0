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
import android.os.HandlerThread;
import android.os.Looper;
import android.os.ParcelUuid;
import android.os.Process;
import android.util.Base64;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Owned by RecorderService. All GATT operations run serially on the BLE looper.
 * A Mac CoreBluetooth identifier cannot be used as an Android Bluetooth address.
 * Only the owner-confirmed Android peer may reconnect. History requires a
 * separate enrollment and verified local commit. Never set the strap clock.
 */
@SuppressLint("MissingPermission")
@SuppressWarnings("deprecation") // Legacy BLE callbacks and writes support Android 10–12.
public final class StrapReader {
    public interface Listener {
        void status(String message);
        void found(String label, Runnable confirm);
        void pulse(int bpm, double[] rrMillis, long millis);
        default boolean wantsPulse() { return true; }
        default void burst(String json) { }
        default boolean wantsBursts() { return false; }
        void battery(double percentage, long millis);
        void data();
        /** The strap just woke the phone, about once a second while recording. */
        default void awake() { }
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
    private final RecorderRole role;
    private final Listener listener;
    private final SharedPreferences preferences;
    private final Handler mainUi = new Handler(Looper.getMainLooper());
    private final HandlerThread bleThread;
    private final Handler ui;
    private final AtomicInteger targetGen = new AtomicInteger();
    private volatile boolean desiredActive, shuttingDown;
    private Runnable shutdownComplete;
    private boolean active;
    private boolean missedScan;
    private int generation;
    private String pin;
    private BluetoothLeScanner scanner;
    private ScanCallback scan;
    private BluetoothDevice selected;
    private BluetoothGatt link;
    private BluetoothGattCharacteristic control;
    private PulseDecoder decoder, replies;
    private LiveGuard guard;
    private HistoryReader history;
    private long historyEnded, historyDelay, historyFaults, historyStarted;
    private LiveGuard.CompactRecovery compactRecovery;
    private final LiveGuard.DisconnectRetry disconnectRetry = new LiveGuard.DisconnectRetry();
    private int sequence, writing, fwSequence, batterySequence;
    private long busySince, nextBattery, queryDeadline, firmwareDeadline;
    private boolean closing;
    private boolean reading, rawOn, rawReceived, forceStandard, recovering;
    private boolean phyRead;
    private BluetoothGattCharacteristic standard;
    private final Runnable maintain = () -> safely(this::monitor);
    private final Runnable closeTimeout = this::closed;
    private boolean vendor, enabled, received, discovering, pulsePresent;
    private Runnable deadline;

    StrapReader(Context context, Listener listener, long cutoff, RecordingMode mode, RecorderRole role) {
        this.context = context.getApplicationContext();
        this.store = PixelStore.get(context);
        this.cutoff = cutoff;
        this.mode = mode;
        this.role = role;
        this.listener = listener;
        preferences = context.getSharedPreferences("strap-reader", Context.MODE_PRIVATE);
        bleThread = new HandlerThread("StrapBLE", Process.THREAD_PRIORITY_MORE_FAVORABLE);
        bleThread.start();
        ui = new Handler(bleThread.getLooper());
    }

    private void onMain(Runnable action) { mainUi.post(action); }

    public boolean isActive() { return desiredActive; }

    private boolean granted(String permission) {
        return context.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED;
    }

    public void start() {
        if (desiredActive || shuttingDown) return;
        desiredActive = true;
        int ticket = targetGen.incrementAndGet();
        ui.post(() -> startOnBle(ticket));
    }

    private void startOnBle(int ticket) {
        if (!desiredActive || shuttingDown || ticket != targetGen.get() || active || closing) return;
        active = true;
        generation++;
        forceStandard = mode == RecordingMode.STANDARD;
        compactRecovery = new LiveGuard.CompactRecovery();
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
            String msg = pin == null ? "Looking for your WHOOP 4.0…" : "Looking for your saved strap…";
            onMain(() -> listener.status(msg));
            int scanMode = pin != null && missedScan
                    ? ScanSettings.SCAN_MODE_BALANCED : ScanSettings.SCAN_MODE_LOW_LATENCY;
            scanner.startScan(Arrays.asList(filter(SERVICE), filter(HR_SERVICE)),
                    new ScanSettings.Builder().setScanMode(scanMode).build(), scan);
            timeout(15000, () -> {
                missedScan = true;
                finish("Waiting for your strap nearby.");
            });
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
            missedScan = false;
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
            onMain(() -> listener.found(label + ". Confirm only if this is your strap.", () -> ui.post(() -> {
                if (active && generation == session && link == null && selected == device) safely(this::connect);
            })));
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
        // A wait response may keep an existing link alive, but cannot grant
        // a new one. Recheck after the close delay, not just at initial scan.
        if (!desiredActive || shuttingDown) return;
        if (!role.canConnect()) {
            finish("Waiting for permission to resume recording.");
            return;
        }
        if (pin != null && !pin.equals(identity(selected))) {
            finish("The device does not match your saved strap.");
            return;
        }
        String statusMsg = forceStandard ? "Trying standard pulse…" : "Connecting to your strap…";
        onMain(() -> listener.status(statusMsg));
        decoder = new PulseDecoder();
        replies = new PulseDecoder();
        disconnectRetry.connecting(pin, preferences.getLong("resume-raw",0));
        phyRead = false;
        store.stats.phy(0, 0);
        discovering = received = enabled = reading = rawOn = rawReceived = recovering = false;
        pulsePresent = false;
        history = null;
        historyAfter(now(), 10_000);
        store.historyStatus(forceStandard ? "History · standard pulse only"
                : "History · waiting for live connection",false);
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
        fallback("Compact pulse unavailable.");
    }

    private void fallback(String reason) {
        // Never subscribe to vendor and SIG pulse together on this hardware.
        if (vendor && standard != null && !forceStandard) {
            forceStandard = true;
            compactRecovery.fallback(now(), mode == RecordingMode.CONTROLS);
            onMain(() -> listener.status(reason + " Switching to standard pulse…"));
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
        // beginStream first requires the pending stop to succeed. Its presence
        // alone (e.g. after installing an update) is not another radio fault.
        // An actual failure still persists its original deadline in deferRaw.
        guard = new LiveGuard(now(), Math.min(remaining, LiveGuard.RETRY), store.stats);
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
        if (enable && pending(operation)) return false;
        int seq = sequence++ & 255;
        byte[] payload = PulseDecoder.command(Math.abs(operation),seq,enable);
        if (!enable) return send(operation,seq,payload);
        String key = "pending-" + operation;
        return LiveGuard.enable(() -> preferences.edit().putBoolean(key,true).commit(),
                () -> send(operation,seq,payload), () -> preferences.edit().remove(key).apply());
    }

    private boolean send(int operation, int seq, byte[] payload) {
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
        if (operation == 11 || operation == 34 || operation == 22 || operation == 23) {
            if (!ok && history != null) history.failed();
        } else if (recovering) {
            disconnectRetry.stopped(operation,ok);
            if (ok) beginStream();
            else {
                vendor = recovering = false;
                if (standard == null || !subscribe(standard)) finish("Previous stream stop unconfirmed.");
            }
        } else if (operation == 3) {
            if (ok) streaming();
            else fallback();
        } else if (operation == 63) {
            if (ok && link != null) {
                guard.enableConfirmed();
                priority(BluetoothGatt.CONNECTION_PRIORITY_HIGH);
            } else if (!ok) {
                pauseRaw();
            }
        } else if (operation == -63 && !ok) {
            finish("High-rate stop unconfirmed.");
        }
    }

    private void streaming() {
        if (!received) onMain(() -> listener.status("Connected. Waiting for pulse…"));
        if (vendor) {
            guard.expectCompact(now());
            watchCompact();
        } else timeout(15000, this::fallback);
        nextBattery = 0;
        monitor();
    }

    private void watchCompact() {
        int wait = guard.compactWait(now());
        if (wait == 0) fallback("Compact packets stopped.");
        else timeout(wait,this::watchCompact);
    }

    private boolean priority(int value) {
        boolean accepted;
        try { accepted = link != null && link.requestConnectionPriority(value); }
        catch (SecurityException | IllegalStateException ignored) { accepted = false; }
        store.stats.priority(now(), value == BluetoothGatt.CONNECTION_PRIORITY_HIGH, accepted);
        return accepted;
    }

    private void updateRadio(long time, boolean transfer) {
        if (!rawOn || reading || writing != 0) return;
        guard.radio(time, decoder.faults() + replies.faults(), transfer,
                () -> priority(BluetoothGatt.CONNECTION_PRIORITY_HIGH),
                () -> priority(BluetoothGatt.CONNECTION_PRIORITY_BALANCED));
    }

    private void pauseRaw() {
        cancelHistory();
        deferRaw();
        rawOn = rawReceived = false;
        store.stats.stop(now());
        priority(BluetoothGatt.CONNECTION_PRIORITY_BALANCED);
        if (!write(-63)) finish("High-rate stop unconfirmed.");
        else onMain(() -> listener.status("Compact recording · high rate paused"));
    }

    private long deferRaw() {
        disconnectRetry.clear();
        if (guard != null) guard.pause(now());
        long deadline = System.currentTimeMillis() + LiveGuard.RETRY;
        preferences.edit().putLong("resume-raw",deadline).apply();
        return deadline;
    }

    private boolean canStartRaw(long time) {
        if (!guard.compactReady(time)) return false;
        boolean space = store.canRecordRaw();
        if (guard.allow(time,false,space)) return true;
        // Called only on an idle transport, outside a history session.
        return disconnectRetry.tryResume(time,guard,space && active && desiredActive
                && !closing && !shuttingDown && role.canConnect() && !forceStandard
                && enabled && pending(3) && !pending(63)
                && decoder.faults() == 0 && replies.faults() == 0)
                && guard.allow(time,false,space);
    }

    private void cancelHistory() {
        if (history != null) {
            if (!history.paused()) store.stats.count(RecorderStats.Count.INTERRUPTED);
            store.stats.transferEnded(now());
            store.hold.ended(history,now());
            history = null;
            historyAfter(now(), 30_000);
            store.historyStatus("History · paused until next check",false);
        }
    }

    private boolean eligibleForHistory(long time) {
        return vendor && mode == RecordingMode.CONTROLS && guard.supported
                && control != null && received && guard.allowHistory(time,history == null)
                && role.canConnect() && active && desiredActive && !closing && !shuttingDown
                && store.canRecordRaw();
    }

    // Runs only on the serial BLE looper. Disk work goes to the existing writer.
    // Never queue a second GATT operation or retry a receipt after interruption.
    private void pumpHistory() {
        HistoryReader reader = history;
        if (reader == null) return;
        long time = now();
        if (!eligibleForHistory(time) || !reader.grant.sameArchive(store.historyGrant())
                || reader.grant.since != since()) reader.failed();
        else if (time - historyStarted > LiveGuard.HISTORY_SESSION)
            reader.failed(RecorderStats.Count.SESSION_TIMEOUT);
        else if (decoder.faults() + replies.faults() != historyFaults) reader.failed();
        reader.checkTimeout(time);
        if (!reader.paused() && writing == 0 && !reading
                && decoder.complete() && replies.complete()) {
            // Check the deadline before handing any work to SQLite, even
            // if we spent time waiting for the last GATT callback.
            int seq = sequence & 255;
            byte[] command = reader.poll(seq,time);
            HistoryReader.Batch batch = reader.takeBatch();
            if (batch != null) {
                store.saveHistory(batch, ok -> ui.post(() -> {
                    if (history != reader || closing || !active) return;
                    long checked = now();
                    if (reader.verified(batch,ok,checked)) {
                        guard.historyVerified(checked,batch.stop,batch.hasRecentPulse(System.currentTimeMillis()));
                    }
                    safely(this::pumpHistory);
                }));
            }
            if (command != null) {
                sequence++;
                if (!send(command[6],seq,command)) reader.failed();
            }
        }
        if (reader.paused()) {
            store.stats.transferEnded(time);
            store.hold.ended(reader,time);
            history = null;
            historyAfter(time, reader.retryDelay());
        }
        store.historyStatus(reader.status(),!reader.paused() || reader.retryDelay() == HistoryReader.CAUGHT_UP);
    }

    private void historyAfter(long time, long delay) {
        historyEnded = time;
        historyDelay = delay;
    }

    private void startHistory(long time) {
        HistoryReader.Grant grant = store.historyGrant();
        if (grant == null || grant.since != since()) {
            store.historyStatus("History · sync with enrolled Mac to enable",false);
            historyAfter(time, 5000);
        } else if (decoder.complete() && replies.complete() && eligibleForHistory(time)) {
            updateRadio(time, true);
            history = new HistoryReader(grant, store.stats);
            historyStarted = time;
            historyFaults = decoder.faults() + replies.faults();
            pumpHistory();
        }
    }

    private void monitor() {
        long time = now();
        store.sensorState(time, guard.sensorState(time,rawOn,store.canRecordRaw(),vendor,history!=null),
                guard.retrySeconds(time));
        if (writing != 0 || reading) {
            if (time - busySince > 6000) {
                finish("Bluetooth request timed out.");
                return;
            }
        } else if (vendor && received && history == null && guard.needsPulseFallback(time)) {
            fallback(guard.measurementStalled(time) ? "No usable sensor data for 60 seconds."
                    : "Pulse present in saved readings only.");
            return;
        } else if (rawOn && !guard.allow(time,true,store.canRecordRaw())) {
            pauseRaw();
        } else if (history != null) {
            pumpHistory();
        } else if (vendor && guard.takeFirmwareQuery(time)) {
            write(7);
        } else if (vendor && guard.takeChargeQuery(time)) {
            write(26);
        } else if (time >= nextBattery && guard.needStandardCharge()) {
            nextBattery = time + 60000;
            BluetoothGattService battery = link.getService(BATTERY_SERVICE);
            BluetoothGattCharacteristic c = battery == null ? null : battery.getCharacteristic(LEVEL);
            if (c != null && (c.getProperties() & BluetoothGattCharacteristic.PROPERTY_READ) != 0) {
                reading = link.readCharacteristic(c);
                busySince = time;
            }
        } else if (vendor && received && !rawOn && canStartRaw(time)) {
            rawOn = write(63);
            if (rawOn) guard.startBursts(time);
            else {
                // Nothing was queued. A stop here could tear down a working
                // compact session on the same busy GATT transport.
                deferRaw();
                onMain(() -> listener.status("High rate unavailable · keeping compact stream"));
            }
        } else if (vendor && received && guard.supported
                && guard.historyDue(time, historyEnded, historyDelay, listener.wantsPulse())
                && !disconnectRetry.settling(time, guard)) {
            startHistory(time);
        } else if (!vendor && forceStandard && control != null && received && role.canConnect()
                && compactRecovery.takeRetry(time,mode,guard,store.canRecordRaw(),
                                             pending(3) || pending(63))) {
            // A vendor outage used to leave a healthy controls session on
            // standard pulse forever. Close SIG before attempting compact
            // again. A failed trial falls back without rearming itself.
            forceStandard = false;
            onMain(() -> listener.status("Retrying compact pulse after fallback…"));
            release();
            return;
        }
        if (active && !closing) {
            if (rawOn && history == null) updateRadio(time, false);
            // Read once, only on an idle, confirmed connection. No PHY preference,
            // retry, timeout or dependency on this optional controller report.
            if (!phyRead && received && link != null && history == null && !reading && writing == 0) {
                phyRead = true;
                try { link.readPhy(); } catch (RuntimeException unavailable) { /* Unknown PHY. */ }
            }
            long delay = vendor && !rawOn && guard.starting(time) ? 400 : 2000;
            ui.postDelayed(maintain, history != null ? 180 : delay);
        }
    }

    private long since() { return Math.max(cutoff,store.since()); }

    private void takeCharge(byte[] raw, double value, boolean precise, long millis) {
        if (millis < since()) return;
        store.record(millis,precise ? "response" : "battery",raw,null,null,value);
        long time = now();
        if (guard.charge(time,value,precise)) {
            if (!guard.allowHistory(time,false)) store.historyStatus("History · waiting for charge above 25%",false);
            onMain(() -> listener.battery(value,millis));
        }
    }

    private void response(byte[] raw, long millis) {
        if (history != null) history.response(raw,millis,now());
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
        listener.awake();
        if (millis < since()) return;
        // Keep a structurally valid compact packet with zero BPM for later
        // analysis, but never invent a pulse or count it as a valid beat.
        if (sample == null && (vendor ? (raw[13] & 255) > 4 : !PulseDecoder.standardWaiting(raw))) return;
        if (vendor) {
            // Zero BPM still proves transport liveness, never a valid beat.
            long time = now();
            if (sample != null || raw[12] == 0) {
                guard.compactFrame(time,raw);
                store.stats.frame(time, 0, raw);
            }
            if (sample != null) {
                guard.pulse(time);
                compactRecovery.compact(time);
            }
        } else timeout(15000, this::fallback);
        if (vendor || sample != null) {
            store.record(millis,vendor ? "data" : "hr",raw,sample == null ? null : sample.bpm,
                    sample == null ? null : sample.rrMillis,null);
        }
        if (sample != null && !pulsePresent) onMain(listener::data);
        if (!received || pulsePresent != (sample != null)) {
            pulsePresent = sample != null;
            String msg = !vendor && !pulsePresent ? "Standard connected · check strap contact"
                    : !pulsePresent ? "Recording sensors · waiting for pulse"
                    : rawReceived ? "Recording pulse + high-rate sensors"
                    : vendor ? "Recording compact pulse"
                    : mode == RecordingMode.STANDARD ? "Standard mode · pulse only"
                    : "Standard pulse fallback · high rate unavailable";
            onMain(() -> listener.status(msg));
        }
        received = true;
        if (sample != null && listener.wantsPulse())
            onMain(() -> listener.pulse(sample.bpm, sample.rrMillis, millis));
    }

    private void incoming(UUID channel, byte[] value, long millis) {
        long faults = decoder.faults() + replies.faults();
        if (!vendor && HR.equals(channel)) {
            notifyPulse(PulseDecoder.standard(value),value,millis);
        } else if (vendor && RESPONSE.equals(channel)) {
            for (byte[] raw : replies.frames(value)) response(raw,millis);
            if (history != null) pumpHistory();
        } else if (vendor && enabled && DATA.equals(channel)) {
            for (byte[] raw : decoder.frames(value)) {
                if (history != null && raw[4] != 40 && raw[4] != 43) {
                    history.data(raw,millis,now());
                    continue;
                }
                if (millis < since() || !PulseDecoder.recent(raw,millis,since())) continue;
                if (raw[4] == 40) {
                    notifyPulse(PulseDecoder.compact(raw),raw,millis);
                } else if (rawOn && PulseDecoder.burst(raw)) {
                    store.record(millis,"data",raw,null,null,null);
                    int revision = PulseDecoder.activeBurstRevision(raw);
                    if (revision == 0) {
                        store.stats.invalid(now());
                        continue;
                    }
                    long time = now();
                    boolean both = guard.burst(time,revision);
                    store.stats.frame(time,revision,raw);
                    if (listener.wantsBursts()) {
                        String json = PulseDecoder.burstJson(raw, millis);
                        if (json != null) onMain(() -> listener.burst(json));
                    }
                    if (both && !rawReceived) {
                        // Publish lease progress independently of the visible
                        // tab. Only a genuine pulse can update the HR display.
                        if (!pulsePresent) onMain(listener::data);
                        String msg = pulsePresent ? "Recording pulse + high-rate sensors"
                                : "Recording high-rate sensors · waiting for pulse";
                        onMain(() -> listener.status(msg));
                    }
                    rawReceived = both;
                }
            }
            if (history != null && history.waitingForSave()) pumpHistory();
        }
        long added = decoder.faults() + replies.faults() - faults;
        if (added > 0) store.stats.fault(now(), added);
    }

    private void dispatch(BluetoothGatt g, Runnable action) {
        ui.post(() -> {
            if (link == g && !closing) safely(action);
        });
    }

    private final BluetoothGattCallback callbacks = new BluetoothGattCallback() {
        @Override public void onPhyRead(BluetoothGatt g, int tx, int rx, int status) {
            if (status == BluetoothGatt.GATT_SUCCESS) dispatch(g, () -> store.stats.phy(tx, rx));
        }

        @Override public void onPhyUpdate(BluetoothGatt g, int tx, int rx, int status) {
            onPhyRead(g, tx, rx, status);
        }

        @Override public void onConnectionStateChange(BluetoothGatt g, int status, int state) {
            ui.post(() -> {
                if (link != g) return;
                if (status != BluetoothGatt.GATT_SUCCESS || state == BluetoothProfile.STATE_DISCONNECTED) {
                    // Some stacks forward the HCI connection timeout (0x08)
                    // instead of the framework timeout. Only on a disconnect.
                    boolean timeout = state == BluetoothProfile.STATE_DISCONNECTED
                            && (status == 0x08 || status == BluetoothGatt.GATT_CONNECTION_TIMEOUT);
                    if (!closing && active && state == BluetoothProfile.STATE_DISCONNECTED) {
                        store.stats.count(RecorderStats.Count.DISCONNECTS);
                        if (timeout) store.stats.count(RecorderStats.Count.TIMEOUT_DROPS);
                    }
                    if (pending(63)) {
                        long deadline = deferRaw();
                        if (state == BluetoothProfile.STATE_DISCONNECTED && !closing && active
                                && desiredActive && !shuttingDown && rawOn && rawReceived
                                && vendor && enabled && !recovering && history == null
                                && writing == 0 && !reading && role.canConnect() && store.canRecordRaw()
                                && decoder.faults() == 0 && replies.faults() == 0)
                            disconnectRetry.disconnected(now(),pin,deadline,guard,timeout);
                    } else disconnectRetry.clear();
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
        if (guard != null) guard.endTrial();
        store.stats.stop(now());
        store.stats.phy(0, 0);
        cancelHistory();
        store.historyStatus("History · waiting for recording",false);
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
        if (active && desiredActive && !shuttingDown) {
            timeout(1200, this::connect);
        } else {
            desiredActive = false;
            if (shutdownComplete != null) {
                onMain(shutdownComplete);
                shutdownComplete = null;
                bleThread.quitSafely();
            } else {
                // A stop queued during fallback close can complete twice.
                // Never let its late callback release a replacement claim.
                int ticket = targetGen.get();
                onMain(() -> {
                    if (ticket == targetGen.get()) listener.released();
                });
            }
        }
    }

    private void finish(String message) {
        desiredActive = false;
        stopOnBle();
        onMain(() -> listener.status(message));
    }

    public void stop() {
        desiredActive = false;
        targetGen.incrementAndGet();
        ui.post(() -> {
            disconnectRetry.clear();
            stopOnBle();
            store.hold.clear();
        });
    }

    private void stopOnBle() {
        active = false;
        generation++;
        endScan();
        release();
        selected = null;
        decoder = replies = null;
    }

    void shutdown(Runnable complete) {
        shuttingDown = true;
        desiredActive = false;
        targetGen.incrementAndGet();
        // Keep the worker alive for outstanding writes and the close timeout.
        // Only a close after this task may signal final shutdown.
        ui.post(() -> {
            shutdownComplete = complete;
            stopOnBle();
        });
    }
}
