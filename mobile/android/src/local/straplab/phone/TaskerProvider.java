package local.straplab.phone;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import java.io.IOException;

/** Android verifies the calling package against the Binder UID. The broadcast
 * is only a wakeup. It contains no capability, path, identifier or payload. */
public final class TaskerProvider extends ContentProvider {
    @Override public boolean onCreate() { return true; }

    @Override public Bundle call(String method,String ticket,Bundle args) {
        if (!TaskerDrive.caller(getCallingPackage())) throw new SecurityException();
        TaskerDrive.Request r=TaskerDrive.pending();
        Bundle reply=new Bundle();
        if (r==null || args==null) return reply;
        try {
            switch (method) {
                case "take":
                    if (!r.take(args.getString("owner"))) return reply;
                    reply.putString("ticket",r.ticket);
                    reply.putString("file",r.file);
                    reply.putInt("length",r.out==null?0:r.out.length);
                    break;
                case "read":
                    reply.putByteArray("bytes",r.read(ticket,args.getInt("offset",-1)));
                    break;
                case "write":
                    r.write(ticket,args.getInt("offset",-1),args.getByteArray("bytes"));
                    break;
                case "finish":
                    r.finish(ticket,args.getString("id"),args.getString("error"),args.getInt("after",0));
                    break;
                default: return reply;
            }
            reply.putBoolean("ok",true);
        } catch (IOException rejected) {
            // Unknown/expired ticket, out-of-order page or malformed receipt.
            // A failed call can never complete a pending backup.
            return Bundle.EMPTY;
        }
        return reply;
    }
    @Override public Cursor query(Uri u,String[] p,String w,String[] a,String o) { throw new SecurityException(); }
    @Override public String getType(Uri u) { return null; }
    @Override public Uri insert(Uri u,ContentValues v) { throw new SecurityException(); }
    @Override public int delete(Uri u,String w,String[] a) { throw new SecurityException(); }
    @Override public int update(Uri u,ContentValues v,String w,String[] a) { throw new SecurityException(); }
}
