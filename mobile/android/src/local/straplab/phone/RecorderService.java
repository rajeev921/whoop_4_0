package local.straplab.phone;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;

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
        void pulse(int bpm, double[] intervals, Double battery, long millis);
    }

    private static final String STOP = "local.straplab.phone.STOP";
    private static final String CHANNEL = "recording";
    private static final int NOTICE = 17;
    private static WeakReference<Viewer> viewer = new WeakReference<>(null);
    private static RecorderService running;
    private static String lastStatus = "Phone recorder off";
    private final Handler main = new Handler(Looper.getMainLooper());
    private final RecorderRole role = new RecorderRole();
    private final Runnable retry = this::acquire;
    private final Runnable checkStorage = this::storageHealth;
    private MacClient client;
    private PixelStore store;
    private StrapReader reader;
    private NotificationManager notices;
    private String mode, label;
    private Runnable confirm;
    private boolean stopping, retryPending, blocked;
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

    private boolean allowed() {
        for (String p : permissions()) {
            if (checkSelfPermission(p) != PackageManager.PERMISSION_GRANTED) return false;
        }
        return true;
    }

    static void attach(Viewer ui) {
        viewer = new WeakReference<>(ui);
        ui.recorder(running != null,lastStatus,running != null && running.confirm != null);
        if (running != null && running.confirm != null) ui.found(running.label,running.confirm);
    }

    static void detach(Viewer ui) {
        if (viewer.get() == ui) viewer.clear();
    }

    static void start(Context context, RecordingMode choice) {
        context.startForegroundService(new Intent(context,RecorderService.class).setAction(choice.action));
    }

    static void stopRecording() {
        if (running != null) running.disable();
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
            disable();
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
        reader = new StrapReader(this,this,cutoff,choice);
        client = MacClient.shared(this);
        main.postDelayed(checkStorage,5000);
        status(text);
        // Even a pinned strap waits for the authenticated Mac lease first.
        report("claim");
        // Android may redeliver the same active recording after process loss.
        // No preference, pairing or saved device can authorize a new session.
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
        if (next.equals(mode) || stopping) return;
        mode = next;
        client.recording(next,this::handoff);
    }

    private void handoff(String next) {
        if (running != this || stopping) return;
        if (!allowed()) {
            disable();
            return;
        }
        role.update(next);
        if (!blocked && role.canAcquire()) {
            if (!retryPending && !reader.isActive() && !reader.isClosing()) acquire();
        } else if (blocked || !role.keepLive("live".equals(mode))) {
            main.removeCallbacks(retry);
            retryPending = false;
            confirm = null;
            if (reader.isActive()) reader.stop();
            else if (!reader.isClosing()) standby();
        }
    }

    private void storageHealth() {
        if (stopping || running != this) return;
        boolean failed = !store.canRecordPulse();
        if (failed != blocked) {
            blocked = failed;
            if (blocked) {
                handoff("wait");
            } else {
                // Request a new lease. The Mac could have taken over while
                // the phone's journal was full or could not commit.
                role.update("wait");
                report("claim");
                status("Storage available · checking with the Mac…");
            }
        }
        main.postDelayed(checkStorage,5000);
    }

    private void standby() {
        report(blocked || role.standby() ? "standby" : "claim");
        if (blocked) status("Recording paused · check phone storage");
        else status(role.standby() ? "Mac recording window · phone on standby"
                : "Waiting for the Mac to release the strap…");
    }

    private void acquire() {
        retryPending = false;
        if (blocked || stopping || running != this || !role.canAcquire()) return;
        report("claim");
        reader.start();
    }

    @Override public void released() {
        if (running != this) return;
        confirm = null;
        battery = null;
        if (stopping) {
            // The final lease message follows GATT close, never just user intent.
            client.recording("off",null);
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
        } else if (blocked || !role.canAcquire()) {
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
        main.removeCallbacks(retry);
        confirm = null;
        if (reader != null) reader.stop();
        else stopSelf();
    }

    @Override public void status(String message) {
        if (running != this || stopping) return;
        String text = !reader.isActive() && role.canAcquire() ? message + " Retrying…" : message;
        if (text.equals(lastStatus)) return;
        lastStatus = text;
        Viewer ui = viewer.get();
        if (ui != null) ui.recorder(true,text,confirm != null);
        try { notices.notify(NOTICE,notification(text)); }
        catch (SecurityException denied) { disable(); }
    }

    @Override public void found(String candidate, Runnable proceed) {
        label = candidate;
        confirm = () -> {
            confirm = null;
            proceed.run();
        };
        status("Open Strap Lab to confirm your strap");
        Viewer ui = viewer.get();
        if (ui != null) ui.found(label,confirm);
    }

    @Override public void data() {
        backoff = 5;
        report("live");
    }

    @Override public void pulse(int bpm, double[] intervals, long millis) {
        Viewer ui = viewer.get();
        if (ui != null) ui.pulse(bpm,intervals,
                SystemClock.elapsedRealtime() - batteryAt <= 180000 ? battery : null,millis);
    }

    @Override public void battery(double percentage) {
        battery = percentage;
        batteryAt = SystemClock.elapsedRealtime();
    }

    @Override public void onDestroy() {
        main.removeCallbacksAndMessages(null);
        if (running == this) {
            running = null;
            if (!stopping) {
                reader.stop();
                client.recording("off",null);
            }
            lastStatus = "Phone recorder off";
            Viewer ui = viewer.get();
            if (ui != null) ui.recorder(false,lastStatus,false);
        }
        super.onDestroy();
    }
}
