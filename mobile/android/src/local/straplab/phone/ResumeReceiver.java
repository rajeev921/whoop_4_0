package local.straplab.phone;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Continues an unfinished recording after the phone restarts or the app is updated. */
public final class ResumeReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        String action = intent.getAction();
        if (Intent.ACTION_BOOT_COMPLETED.equals(action) || Intent.ACTION_MY_PACKAGE_REPLACED.equals(action))
            RecorderService.resume(context);
    }
}
