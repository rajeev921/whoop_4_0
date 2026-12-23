package local.straplab.phone;

import android.app.AlertDialog;
import android.content.Context;
import android.content.Intent;
import android.widget.Toast;

/** Drive backup needs no other app. This only offers an immediate run. */
final class DriveConsent {
    static void start(MainActivity activity) {
        new AlertDialog.Builder(activity).setTitle("Google Drive backup")
            .setMessage("Strap Lab encrypts new recordings and uploads them itself. No other app is needed.\n\n" +
                    "Near your Mac, the Mac's checked backup is used first. Away from it, the phone uploads " +
                    "about once an hour, over Wi-Fi or mobile data, with links it received from the Mac. " +
                    "If the links run out, recordings stay on the phone until it sees the Mac again.")
            .setPositiveButton("Back up now",(d,w)->activity.backUpNow())
            .setNegativeButton("Close",null).show();
    }

    static void wake(Context context) throws TaskerDrive.Unavailable {
        try {
            if (!context.getPackageManager().getApplicationInfo(TaskerDrive.APP,0).enabled)
                throw new TaskerDrive.Unavailable();
            context.sendBroadcast(new Intent(TaskerDrive.ACTION).setPackage(TaskerDrive.APP));
        } catch (android.content.pm.PackageManager.NameNotFoundException | SecurityException absent) {
            throw new TaskerDrive.Unavailable();
        }
    }
    static void show(Context context,String message) {
        Toast.makeText(context,message,Toast.LENGTH_LONG).show();
    }
}
