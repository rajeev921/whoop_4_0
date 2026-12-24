package local.straplab.phone;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;

import java.io.IOException;
import java.lang.ref.WeakReference;

/**
 * Single owner of the Bluetooth session. The activity can disappear while
 * recording, while waiting for the Mac or while retrying a lost connection.
 * All callbacks, transitions and viewer changes run on the main looper.
 */
public final class RecorderService extends Service implements StrapReader.Listener {
    interface Viewer {
        void recorder(boolean enabled, String status, boolean confirming);
        void found(String label, Runnable confirm);
        void pulse(int bpm, double[] intervals, long millis);
        void battery(double percentage, long millis);
        boolean wantsBursts();
        default void burst(String json) { }
    }

    private static final String STOP = "local.straplab.phone.STOP";
    private static final String CHANNEL = "recording";
    private static final int NOTICE = 17;
    private static volatile WeakReference<Viewer> viewer = new WeakReference<>(null);
    private static RecorderService running;
    // Main-looper state. Android may start a replacement service before the
    // previous reader has completed its asynchronous GATT teardown.
    private static int closingReaders;
    private static String lastStatus = "Phone recorder off";
    private final Handler main = new Handler(Looper.getMainLooper());
    private final RecorderRole role = new RecorderRole();
    private final Runnable retry = this::acquire;
    private final Runnable checkStorage = this::storageHealth;
    private final BroadcastReceiver adapterChanged = new BroadcastReceiver() {
        @Override public void onReceive(Context context, Intent intent) {
            // A broadcast is only a wake-up. Never trust its extras to grant
            // permission, select a device or override the adapter's real state.
            if (BluetoothAdapter.ACTION_STATE_CHANGED.equals(intent.getAction())) checkAvailability();
        }
    };
    private MacClient client;
    private PixelStore store;
    private PhonePower power;
    private StrapReader reader;
    private NotificationManager notices;
    private volatile String mode;
    private String label;
    private Runnable confirm;
    private boolean stopping, retryPending, blocked, bluetoothOff, watchingAdapter, reclaimAfterClose;
    private int backoff = 5;
    private Double battery;
    private long batteryAt;

    static String[] permissions() {
        if (Build.VERSION.SDK_INT < 31) return new String[]{Manifest.permission.ACCESS_FINE_LOCATION};
        if (Build.VERSION.SDK_INT < 33) return new String[]{
                Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.BLUETOOTH_CONNECT};
        return new String[]{Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.BLUETOOTH_CONNECT,
                Manifest.permission.POST_NOTIFICATIONS};
    }

    private boolean allowed() { return allowed(this); }

    private static boolean allowed(Context context) {
        for (String p : permissions()) {
            if (context.checkSelfPermission(p) != PackageManager.PERMISSION_GRANTED) return false;
        }
        return true;
    }

    // The mode of a recording the owner started and has not stopped since.
    private static final String WANTED = "wanted";

    private static SharedPreferences wanted(Context context) {
        return context.getSharedPreferences("recorder", Context.MODE_PRIVATE);
    }

    /** After a restart of the phone or an app update. Never a new recording. */
    static void resume(Context context) {
        RecordingMode choice = RecordingMode.fromAction(wanted(context).getString(WANTED, null));
        if (choice == null || running != null || !allowed(context)) return;
        try { start(context, choice); }
        catch (IllegalStateException | SecurityException denied) {
            lastStatus = "Recording did not resume. Tap Record.";
        }
    }

    static void attach(Viewer ui) {
        viewer = new WeakReference<>(ui);
        ui.recorder(running != null,lastStatus,running != null && running.confirm != null);
        replayCharge(ui);
        if (running != null && running.confirm != null) ui.found(running.label,running.confirm);
    }

    static void replayCharge(Viewer ui) {
        if (running != null && running.battery != null && viewer.get() == ui) {
            ui.battery(running.battery, running.batteryAt);
        }
    }

    static void detach(Viewer ui) {
        if (viewer.get() == ui) viewer.clear();
    }

    static void start(Context context, RecordingMode choice) {
        context.startForegroundService(new Intent(context,RecorderService.class).setAction(choice.action));
    }

    static void stopRecording() {
        if (running != null) running.stopped();
    }

    private void stopped() {
        wanted(this).edit().remove(WANTED).commit();
        disable();
    }

    private Notification notification(String status) {
        Intent open = new Intent(this,MainActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        Intent stop = new Intent(this,RecorderService.class).setAction(STOP);
        int flags = PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT;
        Notification.Builder builder = new Notification.Builder(this,CHANNEL)
                .setContentTitle("Strap Lab · Pixel recorder")
                .setContentText(status)
                .setSmallIcon(android.R.drawable.stat_notify_sync)
                .setContentIntent(PendingIntent.getActivity(this,0,open,flags))
                .addAction(new Notification.Action.Builder(null,"Stop recording",
                        PendingIntent.getService(this,1,stop,flags)).build())
                .setVisibility(Notification.VISIBILITY_PRIVATE)
                .setOngoing(true).setOnlyAlertOnce(true);
        if (Build.VERSION.SDK_INT >= 31) {
            builder.setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE);
        }
        return builder.build();
    }

    @Override public IBinder onBind(Intent intent) { return null; }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && STOP.equals(intent.getAction())) {
            stopped();
            return START_NOT_STICKY;
        }
        if (running == this) return stopping ? START_NOT_STICKY : START_REDELIVER_INTENT;
        RecordingMode choice = RecordingMode.fromAction(intent == null ? null : intent.getAction());
        if (choice == null) return fail("Tap Record and choose a recording mode.");
        if (!allowed()) return fail("Allow nearby devices and notifications to record.");
        notices = getSystemService(NotificationManager.class);
        notices.createNotificationChannel(new NotificationChannel(CHANNEL,"Strap recorder",
                NotificationManager.IMPORTANCE_LOW));
        String text = "Checking whether the Mac is recording…";
        try {
            startForeground(NOTICE,notification(text),ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE);
        } catch (IllegalStateException | SecurityException denied) {
            return fail("Android blocked recording. Check permissions and re-open the app.");
        }
        long cutoff;
        try {
            cutoff = Long.parseLong(MacClient.read(getAssets().open("cutoff.txt"),64).trim());
            if (cutoff <= 0 || cutoff > System.currentTimeMillis()) throw new IOException();
        } catch (IOException | NumberFormatException bad) {
            return fail("Cannot verify the recording start date. Check phone time and the Mac installer.");
        }
        running = this;
        store = PixelStore.get(this);
        reader = new StrapReader(this,this,cutoff,choice,role);
        client = MacClient.shared(this);
        watchAdapter();
        bluetoothOff = !adapterEnabled();
        power = new PhonePower(getApplicationContext(), store.phoneDrain);
        power.start(!bluetoothOff);
        main.postDelayed(checkStorage,5000);
        requestLease();
        // Android may redeliver the same active recording after process loss.
        // No pairing or saved device can authorize a new session. The saved mode
        // only continues one the owner started, until the owner stops it.
        wanted(this).edit().putString(WANTED, choice.action).apply();
        return START_REDELIVER_INTENT;
    }

    private int fail(String reason) {
        lastStatus = reason;
        Viewer ui = viewer.get();
        if (ui != null) ui.recorder(false,reason,false);
        stopSelf();
        return START_NOT_STICKY;
    }

    private void report(String next) {
        if (running != this || closingReaders != 0 || next.equals(mode) || stopping
                || role.draining()) return;
        mode = next;
        client.recording(next,this::handoff);
    }

    private void watchAdapter() {
        IntentFilter filter = new IntentFilter(BluetoothAdapter.ACTION_STATE_CHANGED);
        try {
            if (Build.VERSION.SDK_INT >= 33) {
                // The system Bluetooth stack runs outside the application UID.
                registerReceiver(adapterChanged,filter,Context.RECEIVER_EXPORTED);
            } else {
                registerReceiver(adapterChanged,filter);
            }
            watchingAdapter = true;
        } catch (IllegalStateException | SecurityException unavailable) {
            // The periodic storage check also reconciles missed radio changes.
        }
    }

    private boolean adapterEnabled() {
        try {
            BluetoothManager manager = getSystemService(BluetoothManager.class);
            BluetoothAdapter adapter = manager == null ? null : manager.getAdapter();
            return adapter != null && adapter.isEnabled();
        } catch (SecurityException | IllegalStateException unavailable) {
            return false;
        }
    }

    private boolean paused() { return blocked || bluetoothOff; }

    private void requestLease() {
        if (stopping || running != this || closingReaders != 0) return;
        if (role.draining()) {
            reclaimAfterClose = true;
            return;
        }
        if (paused()) {
            standby();
        } else if ("standby".equals(mode) && role.canAcquire()) {
            // Already offline for the lease timeout while Bluetooth was off.
            // No reason to wait through a second timeout on radio restoration.
            acquire();
        } else {
            role.update("wait");
            // A fast off/on cycle can finish teardown with mode still "claim".
            // Give this new claim its own timeout and ignore earlier replies.
            mode = null;
            report("claim");
            status("Checking whether the Mac is recording…");
        }
    }

    private void handoff(String next) {
        if (running != this || stopping) return;
        if (!allowed()) {
            disable();
            return;
        }
        role.update(next);
        if (role.draining()) return;
        if (!paused() && role.canAcquire()) {
            if (!retryPending && !role.held()) acquire();
        } else if (paused() || !role.keepLive("live".equals(mode))) {
            main.removeCallbacks(retry);
            retryPending = false;
            confirm = null;
            if (role.drain()) reader.stop();
            else standby();
        }
    }

    private void storageHealth() {
        if (stopping || running != this) return;
        store.stats.count(RecorderStats.Count.STORAGE_CHECKS);
        checkAvailability();
        main.postDelayed(checkStorage,5000);
    }

    private void checkAvailability() {
        if (stopping || running != this) return;
        if (!allowed()) {
            disable();
            return;
        }
        boolean failed = !store.canRecordPulse(), off = !adapterEnabled();
        power.check(!off);
        if (failed == blocked && off == bluetoothOff) return;
        boolean alreadyPaused = paused();
        blocked = failed;
        bluetoothOff = off;
        if (paused()) {
            // Only advertise standby after the old reader actually closed.
            // A second pause reason must not erase a later offline grant.
            if (!alreadyPaused) handoff("wait");
            else if (!role.draining()) standby();
        } else {
            backoff = 5;
            requestLease();
        }
    }

    private void standby() {
        report(paused() || role.standby() ? "standby" : "claim");
        if (blocked) status("Recording paused · check phone storage");
        else if (bluetoothOff) status("Bluetooth off · recording will resume when enabled");
        else status(role.standby() ? "Mac recording window · phone on standby"
                : "Waiting for the Mac to release the strap…");
    }

    private void acquire() {
        retryPending = false;
        if (paused() || stopping || running != this || !role.claim()) return;
        report("claim");
        reader.start();
    }

    @Override public void released() {
        if (running != this) return;
        if (!role.released() && !stopping) return;
        confirm = null;
        battery = null;
        if (stopping) {
            // The final lease message follows GATT close, never just user intent.
            if (closingReaders == 0) client.recording("off",null);
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
        } else if (reclaimAfterClose) {
            reclaimAfterClose = false;
            requestLease();
        } else if (paused() || !role.canAcquire()) {
            standby();
        } else {
            report("claim");
            retryPending = true;
            main.removeCallbacks(retry);
            main.postDelayed(retry,backoff * 1000L);
            backoff = Math.min(60,backoff * 2);
        }
    }

    private void disable() {
        if (stopping) return;
        stopping = true;
        if (power != null) power.stop();
        main.removeCallbacks(retry);
        confirm = null;
        if (reader == null) stopSelf();
        else if (role.drain()) reader.stop();
        else if (!role.draining()) released();
    }

    @Override public void status(String message) {
        if (running != this || stopping) return;
        String text = !paused() && !reader.isActive() && role.canAcquire() ? message + " Retrying…" : message;
        if (text.equals(lastStatus)) return;
        lastStatus = text;
        Viewer ui = viewer.get();
        if (ui != null) ui.recorder(true,text,confirm != null);
        try { notices.notify(NOTICE,notification(text)); }
        catch (SecurityException denied) { disable(); }
    }

    @Override public void found(String candidate, Runnable proceed) {
        if (running != this || stopping || !role.held() || !reader.isActive()) return;
        label = candidate;
        confirm = () -> {
            confirm = null;
            proceed.run();
        };
        status("Open Strap Lab to confirm your strap");
        Viewer ui = viewer.get();
        if (ui != null) ui.found(label,confirm);
    }

    // Called from the BLE looper. The next sync rides on this wakeup.
    @Override public void awake() { client.awake(); }

    @Override public void data() {
        if (running != this || stopping || !role.held() || !reader.isActive()) return;
        backoff = 5;
        report("live");
    }

    @Override public void pulse(int bpm, double[] intervals, long millis) {
        if (running != this || stopping || paused() || !role.held() || !reader.isActive()) return;
        if (!"live".equals(mode)) data();
        Viewer ui = viewer.get();
        if (ui != null) ui.pulse(bpm,intervals,millis);
    }

    @Override public boolean wantsPulse() {
        // Read from the BLE looper. Always deliver transitions into live mode.
        return !"live".equals(mode) || viewer.get() != null;
    }

    @Override public boolean wantsBursts() {
        Viewer ui = viewer.get();
        return ui != null && ui.wantsBursts();
    }

    @Override public void burst(String json) {
        if (running != this || stopping || paused() || !role.held() || !reader.isActive()) return;
        Viewer ui = viewer.get();
        if (ui != null) ui.burst(json);
    }

    @Override public void battery(double percentage, long millis) {
        if (running != this || stopping || paused() || !role.held() || !reader.isActive()) return;
        battery = percentage;
        batteryAt = millis;
        Viewer ui = viewer.get();
        if (ui != null) ui.battery(percentage, millis);
    }

    @Override public void onDestroy() {
        main.removeCallbacksAndMessages(null);
        if (power != null) power.stop();
        if (watchingAdapter) {
            watchingAdapter = false;
            unregisterReceiver(adapterChanged);
        }
        if (running == this) {
            running = null;
            stopping = true;
            if (reader != null) {
                closingReaders++;
                reader.shutdown(() -> {
                    if (--closingReaders != 0) return;
                    if (running == null) client.recording("off",null);
                    else running.requestLease();
                });
            }
            lastStatus = "Phone recorder off";
            Viewer ui = viewer.get();
            if (ui != null) ui.recorder(false,lastStatus,false);
        }
        super.onDestroy();
    }
}
