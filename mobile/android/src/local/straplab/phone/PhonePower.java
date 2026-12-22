package local.straplab.phone;

import android.app.KeyguardManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.os.BatteryManager;
import android.os.Build;
import android.os.PowerManager;
import android.os.SystemClock;

/** Main looper only. Reuse the recorder's heartbeat, without another timer,
 * wake lock, Bluetooth request or network path. */
final class PhonePower extends BroadcastReceiver {
    private final Context app;
    private final PhoneDrain drain;
    private final IntentFilter battery = new IntentFilter(Intent.ACTION_BATTERY_CHANGED);
    private boolean registered, bluetooth, measuring;
    private long next;

    PhonePower(Context app, PhoneDrain drain) {
        this.app = app;
        this.drain = drain;
    }

    void start(boolean enabled) {
        IntentFilter events = new IntentFilter();
        events.addAction(Intent.ACTION_SCREEN_OFF);
        events.addAction(Intent.ACTION_SCREEN_ON);
        events.addAction(Intent.ACTION_USER_PRESENT);
        events.addAction(Intent.ACTION_POWER_CONNECTED);
        events.addAction(Intent.ACTION_POWER_DISCONNECTED);
        try {
            if (Build.VERSION.SDK_INT >= 33) app.registerReceiver(this, events, Context.RECEIVER_NOT_EXPORTED);
            else app.registerReceiver(this, events);
            registered = true;
            check(enabled);
        } catch (RuntimeException unavailable) {
            drain.pause("unavailable");
        }
    }

    void check(boolean enabled) {
        if (!registered) return;
        long now = SystemClock.elapsedRealtime();
        if (bluetooth == enabled && now < next) return;
        bluetooth = enabled;
        read(now, false);
    }

    @Override public void onReceive(Context context, Intent intent) {
        if (!registered) return;
        String action = intent.getAction();
        if (Intent.ACTION_POWER_CONNECTED.equals(action)) {
            pause("plugged");
            return;
        }
        if (Intent.ACTION_USER_PRESENT.equals(action)) {
            pause("ready");
            return;
        }
        read(SystemClock.elapsedRealtime(), Intent.ACTION_SCREEN_ON.equals(action));
    }

    private void pause(String why) {
        measuring = false;
        drain.pause(why);
    }

    private void read(long now, boolean screenOn) {
        next = now + 60_000;
        if (!bluetooth) {
            pause("bluetooth");
            return;
        }
        try {
            PowerManager power = app.getSystemService(PowerManager.class);
            KeyguardManager keyguard = app.getSystemService(KeyguardManager.class);
            boolean interactive = power.isInteractive();
            boolean locked = keyguard.isDeviceLocked();
            Intent info = app.registerReceiver(null, battery);
            if (info == null) {
                pause("unavailable");
                return;
            }
            int plug = info.getIntExtra(BatteryManager.EXTRA_PLUGGED, -1);
            boolean plugged = plug != 0 || info.getIntExtra(BatteryManager.EXTRA_STATUS, -1)
                    == BatteryManager.BATTERY_STATUS_CHARGING;
            String condition = PhoneDrain.condition(bluetooth, plugged, interactive, locked);
            if (plug < 0) {
                pause("unavailable");
                return;
            }
            // Screen-off can precede the configured automatic lock delay.
            if (!interactive && !locked && !plugged) next = now + 5_000;
            boolean closing = screenOn && measuring && !plugged;
            if (!closing && (screenOn || !"measuring".equals(condition))) {
                pause(screenOn && !plugged ? "ready" : condition);
                return;
            }
            int level = info.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
            int scale = info.getIntExtra(BatteryManager.EXTRA_SCALE, 0);
            if (scale <= 0 || level < 0 || level > scale) {
                pause("unavailable");
                return;
            }
            int charge = 0;
            try {
                charge = app.getSystemService(BatteryManager.class)
                        .getIntProperty(BatteryManager.BATTERY_PROPERTY_CHARGE_COUNTER);
            } catch (RuntimeException unsupported) { /* Percentage is still useful. */ }
            long cpu = -1;
            try { cpu = android.os.Process.getElapsedCpuTime(); }
            catch (RuntimeException unavailable) { /* Keep both battery gauges. */ }
            drain.sample(now, System.currentTimeMillis(), (int)Math.round(100.0 * level / scale), charge, cpu);
            measuring = true;
            if (closing) pause("ready");
        } catch (RuntimeException unavailable) {
            pause("unavailable");
        }
    }

    void stop() {
        if (registered) {
            registered = false;
            try { app.unregisterReceiver(this); } catch (IllegalArgumentException ignored) { }
        }
        pause("off");
    }
}
