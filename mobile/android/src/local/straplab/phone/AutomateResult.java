package local.straplab.phone;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ProviderInfo;
import android.net.Uri;
import java.io.InputStream;
import java.io.IOException;

/** The returned URI must belong to Automate. During goAsync the temporary
 * read grant is valid. Nothing here can advance a receipt or remove a row. */
public final class AutomateResult extends BroadcastReceiver {
    @Override public void onReceive(Context context,Intent intent) {
        AutomateDrive.Job job=AutomateDrive.pending();
        if (job==null) return;
        try {
            boolean failure=AutomateDrive.FAILED.equals(intent.getAction());
            if (!failure && !AutomateDrive.DONE.equals(intent.getAction())) return;
            String ticket=intent.getStringExtra("ticket");
            if (!job.ticket.equals(ticket)) return;
            if (failure) {
                String message=intent.getStringExtra("failure");
                if (job.receive(ticket,true)) job.complete(null,AutomateDrive.error(message));
                return;
            }
            Uri uri=intent.getData();
            if (uri==null || !"content".equals(uri.getScheme()) || uri.getAuthority()==null) return;
            ProviderInfo provider=context.getPackageManager().resolveContentProvider(uri.getAuthority(),0);
            if (provider==null || !AutomateDrive.APP.equals(provider.packageName) || !job.receive(ticket,false)) return;
            PendingResult result=goAsync();
            new Thread(()->{
                try (InputStream input=context.getContentResolver().openInputStream(uri)) {
                    job.complete(AutomateDrive.read(input),null);
                } catch (IOException | RuntimeException bad) {
                    job.complete(null,new TaskerDrive.Unavailable(
                            "Could not read the file returned by Automate · check its flow log"));
                } finally { result.finish(); }
            },"strap-restore").start();
        } catch (RuntimeException invalid) {
            // Malformed broadcasts can't confer file access or authorize cleanup.
        }
    }
}
