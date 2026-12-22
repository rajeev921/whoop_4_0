package local.straplab.phone;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import static local.straplab.phone.PhoneProof.require;

/** One authenticated transfer at a time. Never expose the Drive credential,
 * encryption key or plaintext to the flow. A wakeup contains no input data. */
final class AutomateDrive extends ArchiveTransport {
    static final String APP="com.llamalab.automate";
    static final String ACTION="local.straplab.phone.AUTOMATE_BACKUP";
    static final String DONE=ACTION+".DONE", FAILED=ACTION+".FAILED";
    static final String AUTHORITY="local.straplab.phone.automate";
    private static volatile Job current;
    interface Link {
        default void open(Job job) throws IOException {}
        void send() throws IOException;
        default void close(Job job) {}
    }
    private final Link link;
    private final long startWait, finishWait;
    private String owner, justUploaded;
    private byte[] firstRead;

    AutomateDrive(Link link) { this(link,10000,140000); }
    AutomateDrive(Link link,long startWait,long finishWait) {
        this.link=link; this.startWait=startWait; this.finishWait=finishWait;
    }

    private static String random() { return UUID.randomUUID().toString().replace("-",""); }
    static Job pending() { return current; }

    /** The caller must own Automate's UID. The private flow contains the
     * enrolled account fingerprint. The ticket is fresh even for a recheck. */
    static final class Job {
        final String ticket=random(), owner, file;
        final byte[] out;
        final CountDownLatch returned=new CountDownLatch(1);
        private boolean contacted, claimed, described, served, receiving, closed;
        private byte[] restored;
        private IOException failure;
        Job(String owner,String file,byte[] out) {
            this.owner=owner; this.file=file; this.out=out;
        }
        String[] paths() {
            return new String[]{"claim",ticket+"/mode",ticket+(out==null?"/get":"/put")};
        }
        synchronized void contacted() { contacted=true; }
        synchronized String progress() {
            if (closed) return "";
            if (receiving) return "Checking the returned file";
            if (served) return out==null?"Waiting for a fresh Drive download":"Waiting for Drive upload and download";
            if (described) return "Flow connected · preparing transfer";
            if (claimed) return "Flow connected · reading operation";
            return contacted?"Flow contacted Strap Lab · waiting for read":"Waiting for the Strap Lab Backup flow";
        }
        synchronized boolean matches(String caller,String stamp,String path) {
            return !closed && APP.equals(caller) && owner.equals(stamp) &&
                    ("claim".equals(path) || (claimed && ((ticket+"/mode").equals(path) ||
                    (described && (ticket+(out==null?"/get":"/put")).equals(path)))));
        }
        String displayName(String path) {
            if ("claim".equals(path)) return ticket;
            if (path.endsWith("/mode")) return out==null?"verify":"upload";
            return file;
        }
        synchronized byte[] serve(String caller,String stamp,String path) throws IOException {
            require(matches(caller,stamp,path));
            if ("claim".equals(path)) {
                require(!claimed);
                claimed=true;
                // Overwrite the previous download with an invalid one-byte
                // marker before every fetch. Only a fresh restore can pass.
                return new byte[1];
            }
            if (path.endsWith("/mode")) {
                require(!described);
                described=true;
                return new byte[1];
            }
            require(described && !served);
            served=true;
            return out==null?new byte[1]:out;
        }
        synchronized boolean receive(String token,boolean failed) {
            if (closed || !claimed || (!served && !failed) || receiving || !ticket.equals(token)) return false;
            receiving=true;
            return true;
        }
        synchronized void complete(byte[] data,IOException error) {
            if (!receiving || closed) return;
            closed=true;
            restored=data;
            failure=error;
            returned.countDown();
        }
        synchronized boolean unclaimed() { return !claimed && !closed; }
        synchronized void cancel() { closed=true; }
        synchronized IOException timeout() {
            return new TaskerDrive.Unavailable(!contacted && !claimed?
                    "No flow response · in Automate open Strap Lab Backup and check its log at Broadcast receive" :
                    !claimed?"Automate reached Strap Lab but did not read the first file · check Content read in its log" :
                    !described?"Automate connected but did not read the operation · check the flow log" :
                    !served?"Automate did not read the transfer file · check the flow log" :
                    "Automate did not return a download · check its flow log and Drive permission");
        }
    }

    static byte[] read(InputStream input) throws IOException {
        if (input==null) throw new IOException("Missing download");
        ByteArrayOutputStream bytes=new ByteArrayOutputStream();
        byte[] chunk=new byte[65536];
        for (int n;(n=input.read(chunk))!=-1;) {
            require(n>0 && n<=TaskerDrive.LIMIT-bytes.size());
            bytes.write(chunk,0,n);
        }
        require(bytes.size()>60);
        return bytes.toByteArray();
    }

    // Treat only the classification and bounded delay as diagnostics. Never
    // persist a provider exception (it can include account or file details).
    static IOException error(String message) {
        String text=message==null?"":message.substring(0,Math.min(message.length(),2048)).toLowerCase(Locale.ROOT);
        Matcher hint=Pattern.compile("retry[- ]after[ :=]+(\\d{1,6})").matcher(text);
        int hold=hint.find()?Math.min(86400,Integer.parseInt(hint.group(1))):0;
        String type;
        if (text.contains("storagequota") || text.contains("storage full")) type="storage";
        else if (text.contains("dailylimit") || text.contains("daily limit")) type="daily";
        else if (text.contains("429") || text.contains("ratelimit") || text.contains("rate limit") ||
                text.contains("quota") || text.contains("too many requests")) type="rate";
        else if (text.contains("401") || text.contains("403") || text.contains("permission") ||
                text.contains("auth")) type="access";
        else if (text.contains("503") || hold>0) type="service";
        else return new TaskerDrive.Unavailable("Automate transfer failed · check the flow log");
        return TaskerDrive.error(type,hold);
    }

    private byte[] exchange(String file,byte[] out) throws IOException {
        require(owner!=null && file!=null && file.matches("[0-9a-f]{32}\\.slp"));
        Job job=new Job(owner,file,out);
        synchronized (AutomateDrive.class) {
            require(current==null);
            current=job;
        }
        try {
            link.open(job);
            link.send();
            if (!job.returned.await(startWait,TimeUnit.MILLISECONDS)) {
                if (job.unclaimed()) link.send();
                if (!job.returned.await(finishWait,TimeUnit.MILLISECONDS)) throw job.timeout();
            }
            if (job.failure!=null) throw job.failure;
            require(job.restored!=null && job.restored.length>60 && job.restored.length<=TaskerDrive.LIMIT);
            return job.restored;
        } catch (InterruptedException stopped) {
            Thread.currentThread().interrupt();
            throw new IOException("Interrupted verification");
        } finally {
            job.cancel();
            try { link.close(job); }
            finally { current=null; }
        }
    }

    @Override void bind(String stamp,String folder) throws IOException {
        // Both adapters use the same enrolled private archive directory.
        require(stamp!=null && stamp.matches("[0-9a-f]{64}") &&
                (folder.isEmpty() || TaskerDrive.FOLDER.equals(folder)));
        owner=stamp;
    }
    @Override String allocate() { return "pending."+random(); }

    @Override String upload(String reservation,byte[] sealed) throws IOException {
        require(TaskerDrive.placeholder(reservation) && sealed.length>60 && sealed.length<=TaskerDrive.LIMIT);
        String file=reservation.substring(8)+".slp";
        byte[] bytes=exchange(file,sealed);
        if (!java.util.Arrays.equals(bytes,sealed))
            throw new TaskerDrive.Unavailable("Automate returned a different file · originals retained");
        // The flow already performed the first download. Consume it once in
        // PhoneArchive.send, which re-authenticates and compares all rows.
        justUploaded=file;
        firstRead=bytes;
        return file;
    }
    @Override byte[] download(String file,String expected) throws IOException {
        if (!file.endsWith(".slp")) throw new TaskerDrive.Unavailable(
                "An earlier Tasker file needs its original profile for verification");
        byte[] bytes=firstRead!=null && file.equals(justUploaded)?firstRead:exchange(file,null);
        firstRead=null;
        justUploaded=null;
        require(expected==null || DriveBackup.hash(bytes).equals(expected));
        return bytes;
    }
}
