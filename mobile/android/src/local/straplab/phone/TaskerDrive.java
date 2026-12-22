package local.straplab.phone;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.util.Arrays;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import static local.straplab.phone.PhoneProof.require;

/** One in-memory request at a time. Never hand a key or a frame to Tasker. */
final class TaskerDrive extends ArchiveTransport {
    static final String APP="net.dinglisch.android.taskerm";
    static final String ACTION="local.straplab.phone.TASKER_BACKUP";
    static final int LIMIT=5*1024*1024, PAGE=65536;
    static final String FOLDER="tasker-v1";
    private static volatile Request current;
    private static long lastFinished;
    interface Wake { void send() throws IOException; }
    private final Wake trigger;
    private String stamp;
    TaskerDrive(Wake trigger) { this.trigger=trigger; }

    static boolean caller(String name) { return APP.equals(name); }

    static final class Request {
        final String ticket=uuid(), owner, file;
        final byte[] out;
        final CountDownLatch returned=new CountDownLatch(1);
        private final ByteArrayOutputStream in=new ByteArrayOutputStream();
        private boolean taken, closed, wrongOwner;
        private int offset;
        String id;
        IOException failure;
        Request(String owner,String file,byte[] out) {
            this.owner=owner; this.file=file; this.out=out;
        }
        synchronized boolean take(String match) {
            if (taken || closed) return false;
            if (!owner.equals(match)) { wrongOwner=true; return false; }
            taken=true;
            return true;
        }
        private synchronized boolean unclaimed() {
            return !taken && !closed && !wrongOwner;
        }
        private synchronized Unavailable timeout() {
            if (!taken) return new Unavailable(wrongOwner ?
                    "Tasker profile does not match this Drive enrollment" :
                    "Tasker did not start · check that Strap Lab Backup is enabled in Tasker");
            if (out==null) return new Unavailable("Tasker did not return the full Drive download");
            return new Unavailable(offset<out.length ? "Tasker did not finish reading the encrypted file" :
                    "Tasker did not return the Drive file ID");
        }
        void dispatch(Wake wake,long initialMs,long remainingMs) throws IOException,InterruptedException {
            wake.send();
            if (returned.await(initialMs,TimeUnit.MILLISECONDS)) return;
            // Repeat only an unanswered wakeup. Even racing receivers can
            // take this ticket just once, and the total deadline is unchanged.
            if (unclaimed()) wake.send();
            if (!returned.await(remainingMs,TimeUnit.MILLISECONDS)) throw timeout();
        }
        private void check(String token) throws IOException {
            require(taken && !closed && ticket.equals(token));
        }
        synchronized byte[] read(String token,int position) throws IOException {
            check(token);
            require(out!=null && position==offset && offset<out.length);
            int next=Math.min(out.length,offset+PAGE);
            byte[] result=Arrays.copyOfRange(out,offset,next);
            offset=next;
            return result;
        }
        synchronized void write(String token,int position,byte[] page) throws IOException {
            check(token);
            require(out==null && position==in.size() && page!=null && page.length>0 &&
                    page.length<=PAGE && in.size()+page.length<=LIMIT);
            in.write(page,0,page.length);
        }
        synchronized void finish(String token,String result,String error,int after) throws IOException {
            check(token);
            if (error!=null) {
                failure=error(error,after);
                if (failure instanceof Unavailable) failure=new Unavailable(out==null ?
                        "Tasker download failed · check the Tasker run log" :
                        "Tasker upload failed · check the Tasker run log");
            }
            else if (out!=null) {
                require(offset==out.length && validId(result));
                id=result;
            } else require(in.size()>60);
            closed=true;
            returned.countDown();
        }
        synchronized void cancel() { closed=true; }
    }

    static IOException error(String category,int after) {
        String hold=after>0 && after<=86400?Integer.toString(after):null;
        if ("rate".equals(category)) return new DriveBackup.UploadFailure(429,"",hold);
        if ("storage".equals(category)) return new DriveBackup.UploadFailure(403,
                "{\"error\":{\"errors\":[{\"reason\":\"storageQuotaExceeded\"}]}}",hold);
        if ("daily".equals(category)) return new DriveBackup.UploadFailure(403,
                "{\"error\":{\"errors\":[{\"reason\":\"dailyLimitExceeded\"}]}}",hold);
        if ("access".equals(category)) return new DriveBackup.UploadFailure(401,"",hold);
        if ("service".equals(category)) return new DriveBackup.UploadFailure(503,"",hold);
        if (hold!=null) return new DriveBackup.UploadFailure(503,"",hold);
        return new Unavailable("Tasker transfer incomplete");
    }

    static Request pending() { return current; }
    private static String uuid() { return UUID.randomUUID().toString().replace("-",""); }
    static boolean validId(String id) { return id!=null && id.matches("[a-zA-Z0-9_-]{10,256}"); }
    static boolean placeholder(String id) { return id!=null && id.matches("pending\\.[a-f0-9]{32}"); }
    String allocate() { return "pending."+uuid(); }
    void bind(String owner,String folder) throws IOException {
        require(owner!=null && owner.matches("[a-f0-9]{64}") && (folder.isEmpty() || FOLDER.equals(folder)));
        stamp=owner;
    }
    private Request exchange(String file,byte[] out) throws IOException {
        require(stamp!=null);
        Request job=new Request(stamp,file,out);
        synchronized (TaskerDrive.class) {
            require(current==null);
            current=job;
        }
        try {
            // Tasker's default collision policy drops a new invocation before
            // the previous task returns. Space requests on the backup worker.
            long wait=lastFinished+1500-System.nanoTime()/1_000_000;
            if (lastFinished!=0 && wait>0) Thread.sleep(Math.min(wait,1500));
            job.dispatch(trigger,8000,142000);
            if (job.failure!=null) throw job.failure;
            return job;
        } catch (InterruptedException stopped) {
            Thread.currentThread().interrupt();
            throw new IOException("Backup interrupted");
        } finally {
            job.cancel();
            lastFinished=System.nanoTime()/1_000_000;
            current=null;
        }
    }
    static final class Unavailable extends IOException {
        Unavailable() { this("Tasker is unavailable · check that Tasker is installed and enabled"); }
        Unavailable(String message) { super(message); }
    }
    String upload(String file,byte[] encrypted) throws IOException {
        require(placeholder(file) && encrypted.length>60 && encrypted.length<=LIMIT);
        return exchange(file.substring(8)+".slp",encrypted).id;
    }
    byte[] download(String file,String expected) throws IOException {
        require(validId(file));
        byte[] restored=exchange(file,null).in.toByteArray();
        require(expected==null || DriveBackup.hash(restored).equals(expected));
        return restored;
    }
}
