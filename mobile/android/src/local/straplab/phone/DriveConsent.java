package local.straplab.phone;

import android.app.AlertDialog;
import android.content.Context;
import android.content.Intent;
import android.content.IntentSender;
import android.os.Build;
import android.widget.Toast;

/** The selected helper holds its own Drive grant. */
final class DriveConsent {
    static void start(MainActivity activity) {
        new AlertDialog.Builder(activity).setTitle("Drive backup")
            .setItems(new String[]{"Automate · free flow","Tasker · existing profile","Use Mac links",
                    "Open Automate in this profile"},
                    (d,i)->{
                        if (i==3) openAutomate(activity);
                        else if (i==2) activity.backupMode(DriveBackup.Mode.MAC);
                        else confirm(activity,i==0?DriveBackup.Mode.AUTOMATE:DriveBackup.Mode.TASKER);
                    }).setNegativeButton("Cancel",null).show();
    }
    // A user-invoked launch tests the Android profile without making a
    // successful package query a prerequisite for scheduled backups.
    private static void openAutomate(MainActivity activity) {
        try {
            if (Build.VERSION.SDK_INT>=33) {
                IntentSender target=activity.getPackageManager().getLaunchIntentSenderForPackage(AutomateDrive.APP);
                activity.startIntentSender(target,null,0,0,0);
            } else {
                activity.startActivity(new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
                        .setPackage(AutomateDrive.APP));
            }
        } catch (IntentSender.SendIntentException | android.content.ActivityNotFoundException |
                SecurityException blocked) {
            show(activity,"Cannot open LlamaLab Automate in this Android profile");
        }
    }

    private static void confirm(MainActivity activity, DriveBackup.Mode mode) {
        new AlertDialog.Builder(activity).setTitle("Hourly backup with "+mode.label)
            .setMessage((mode==DriveBackup.Mode.AUTOMATE ?
                    "In LlamaLab Automate, open the private Strap Lab Backup flow and tap Start. " :
                    "Install Tasker and enable the private Strap Lab profile. ")
                    + "Authorize your backup account in "+mode.label+". Files go to My Drive / Strap Lab Pixel Backups. "
                    + "Keep this folder private. Mobile data may be used. "
                    + "The Pixel verifies a new download again after 24 hours before clearing raw frames. Compact history stays.")
            .setPositiveButton("Enable",(d,w)->activity.backupMode(mode))
            .setNegativeButton("Cancel",null).show();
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
