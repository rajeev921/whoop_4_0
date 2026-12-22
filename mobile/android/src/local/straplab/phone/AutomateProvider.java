package local.straplab.phone;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;

import java.io.FileNotFoundException;
import java.io.IOException;
import java.io.OutputStream;
import java.util.List;

/** Read-only, app-restricted provider for three single-use content reads. */
public final class AutomateProvider extends ContentProvider {
    /** PackageManager lookup alone cannot tell whether the flow is alive.
     * Make the provider visible in the other direction before waking the
     * receiver. Each URI gets its own grant, never a prefix or write grant. */
    static AutomateDrive.Link link(Context context) {
        return new AutomateDrive.Link() {
            private static final int READ=Intent.FLAG_GRANT_READ_URI_PERMISSION;
            private Uri[] opened;

            @Override public void open(AutomateDrive.Job job) throws IOException {
                String[] paths=job.paths();
                opened=new Uri[paths.length];
                try {
                    for (int i=0;i<paths.length;i++) {
                        opened[i]=Uri.parse("content://"+AutomateDrive.AUTHORITY+"/"+job.owner+"/"+paths[i]);
                        context.grantUriPermission(AutomateDrive.APP,opened[i],READ);
                    }
                } catch (SecurityException | IllegalArgumentException blocked) {
                    throw new TaskerDrive.Unavailable("Android refused temporary read access for Automate · check the app profile");
                }
            }

            @Override public void send() throws IOException {
                try {
                    context.sendBroadcast(new Intent(AutomateDrive.ACTION)
                            .setPackage(AutomateDrive.APP).addFlags(Intent.FLAG_RECEIVER_FOREGROUND));
                } catch (SecurityException blocked) {
                    throw new TaskerDrive.Unavailable("Android blocked the Automate wakeup");
                }
            }

            @Override public void close(AutomateDrive.Job job) {
                if (opened==null) return;
                for (Uri uri:opened) {
                    if (uri==null) continue;
                    try { context.revokeUriPermission(AutomateDrive.APP,uri,READ); }
                    catch (SecurityException | IllegalArgumentException gone) {
                        // The job is already closed and cannot serve any caller.
                    }
                }
                opened=null;
            }
        };
    }

    @Override public boolean onCreate() { return true; }

    private static String relative(Uri uri) {
        List<String> path=uri.getPathSegments();
        return path.size()==2?path.get(1):path.get(1)+"/"+path.get(2);
    }

    private AutomateDrive.Job request(Uri uri) {
        List<String> path=uri.getPathSegments();
        AutomateDrive.Job job=AutomateDrive.pending();
        if (job==null || !AutomateDrive.AUTHORITY.equals(uri.getAuthority()) ||
                (path.size()!=2 && path.size()!=3) ||
                !job.matches(getCallingPackage(),path.get(0),relative(uri))) throw new SecurityException();
        job.contacted();
        return job;
    }

    @Override public Cursor query(Uri uri,String[] projection,String selection,String[] args,String order) {
        AutomateDrive.Job job=request(uri);
        String path=relative(uri);
        String[] names=projection==null ?
                new String[]{OpenableColumns.DISPLAY_NAME,OpenableColumns.SIZE}:projection;
        MatrixCursor response=new MatrixCursor(names,1);
        MatrixCursor.RowBuilder row=response.newRow();
        for (String column:names) {
            if (OpenableColumns.DISPLAY_NAME.equals(column)) row.add(job.displayName(path));
            else if (OpenableColumns.SIZE.equals(column)) row.add(path.endsWith("/put")?job.out.length:1);
            else if ("mime_type".equals(column)) row.add(getType(uri));
            else row.add(null);
        }
        return response;
    }

    @Override public String getType(Uri uri) {
        // Only a constant type marker is public. Ticket and file names are
        // returned exclusively by the caller-checked query.
        return "application/octet-stream";
    }

    @Override public ParcelFileDescriptor openFile(Uri uri,String mode) throws FileNotFoundException {
        if (!"r".equals(mode)) throw new FileNotFoundException();
        AutomateDrive.Job job=request(uri);
        try {
            byte[] data=job.serve(getCallingPackage(),uri.getPathSegments().get(0),relative(uri));
            return openPipeHelper(uri,getType(uri),null,data,(output,u,type,opts,body)->{
                try (OutputStream sink=new ParcelFileDescriptor.AutoCloseOutputStream(output)) {
                    sink.write(body);
                } catch (IOException interrupted) {
                    // A partial stream never passes the mandatory full restore.
                }
            });
        } catch (IOException invalid) {
            throw new FileNotFoundException("Transfer expired");
        }
    }

    @Override public Uri insert(Uri u,ContentValues v) { throw new SecurityException(); }
    @Override public int delete(Uri u,String w,String[] a) { throw new SecurityException(); }
    @Override public int update(Uri u,ContentValues v,String w,String[] a) { throw new SecurityException(); }
}
