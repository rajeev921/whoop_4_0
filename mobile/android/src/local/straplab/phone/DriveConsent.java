package local.straplab.phone;

import android.app.AlertDialog;
import android.content.Context;
import android.widget.Toast;

/** Drive backup needs no other app. This only offers an immediate run. */
final class DriveConsent {
    static void start(MainActivity activity) {
        new AlertDialog.Builder(activity).setTitle("Google Drive backup")
            .setMessage("Strap Lab encrypts new recordings and uploads them itself. No other app is needed.\n\n" +
                    "The phone uploads about once an hour, or sooner when a full file is waiting, over Wi-Fi " +
                    "or mobile data. Recordings the Mac has already checked in Drive are not sent again.\n\n" +
                    "Upload links come from the script in your Google account, so the Mac can be off. " +
                    "Without that script, the paired Mac supplies them.")
            .setPositiveButton("Back up now",(d,w)->activity.backUpNow())
            .setNegativeButton("Close",null).show();
    }

    static void show(Context context,String message) {
        Toast.makeText(context,message,Toast.LENGTH_LONG).show();
    }
}
