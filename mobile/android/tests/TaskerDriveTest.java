package local.straplab.phone;

import java.io.IOException;
import java.util.Arrays;
import java.util.Random;

public final class TaskerDriveTest {
    private static final String OWNER = "e".repeat(64), ID = "opaque_file_id-123456";
    private interface Attempt { void run() throws Exception; }
    private static void reject(Attempt task) throws Exception {
        try { task.run(); throw new AssertionError("Should reject"); }
        catch (IOException expected) { }
    }
    private static void check(boolean ok) { if (!ok) throw new AssertionError(); }

    private static void dispatch() throws Exception {
        int[] sent={0};
        TaskerDrive.Request late=new TaskerDrive.Request(OWNER,ID,null);
        late.dispatch(()->{
            if (++sent[0]==1) return;
            check(late.take(OWNER) && !late.take(OWNER));
            late.write(late.ticket,0,new byte[64]);
            late.finish(late.ticket,null,null,0);
        },1,1);
        check(sent[0]==2 && late.failure==null);
        for (String stage : new String[]{"did not start","does not match","reading","file ID","download"}) {
            sent[0]=0;
            TaskerDrive.Request job=new TaskerDrive.Request(OWNER,ID,
                    stage.equals("download")?null:new byte[75]);
            try {
                job.dispatch(()->{
                    sent[0]++;
                    if (stage.equals("did not start")) return;
                    if (stage.equals("does not match")) { check(!job.take("invalid")); return; }
                    check(job.take(OWNER));
                    if (stage.equals("file ID")) job.read(job.ticket,0);
                },1,1);
                throw new AssertionError("Expected bounded timeout");
            } catch (TaskerDrive.Unavailable e) {
                check(e.getMessage().contains(stage));
                check(sent[0]==(stage.equals("did not start")?2:1));
            } finally { job.cancel(); }
            check(!job.take(OWNER));
            reject(()->job.finish(job.ticket,ID,null,0));
        }
        TaskerDrive.Request failed=new TaskerDrive.Request(OWNER,ID,null);
        check(failed.take(OWNER));
        failed.finish(failed.ticket,null,"unrecognized private message",0);
        check(failed.failure instanceof TaskerDrive.Unavailable &&
                !failed.failure.getMessage().contains("private"));
        check(((DriveBackup.UploadFailure)TaskerDrive.error("unknown",2000)).after==2000);
    }

    public static void main(String[] args) throws Exception {
        dispatch();
        check(!TaskerDrive.caller(null) && !TaskerDrive.caller("other.app"));
        check(TaskerDrive.caller("net.dinglisch.android.taskerm"));
        byte[] body=new byte[TaskerDrive.PAGE*2+131];
        new Random(4).nextBytes(body);
        TaskerDrive.Request first=new TaskerDrive.Request(OWNER,"object",body);
        reject(()->first.read(first.ticket,0));
        check(!first.take("a".repeat(64)));
        check(first.take(OWNER) && !first.take(OWNER));
        reject(()->first.read("old",0));
        reject(()->first.read(first.ticket,1));
        reject(()->first.finish(first.ticket,ID,null,0));
        first.cancel();
        reject(()->first.read(first.ticket,0));
        TaskerDrive drive=new TaskerDrive(()->{
            TaskerDrive.Request job=TaskerDrive.pending();
            check(job.take(OWNER));
            String t=job.ticket;
            if (job.out!=null) {
                check(job.file.matches("[a-f0-9]{32}\\.slp"));
                for (int p=0;p<body.length;p+=TaskerDrive.PAGE) {
                    byte[] piece=job.read(t,p);
                    check(Arrays.equals(piece,Arrays.copyOfRange(body,p,Math.min(body.length,p+TaskerDrive.PAGE))));
                }
                job.finish(t,ID,null,0);
            } else {
                check(ID.equals(job.file));
                for (int p=0;p<body.length;p+=TaskerDrive.PAGE)
                    job.write(t,p,Arrays.copyOfRange(body,p,Math.min(body.length,p+TaskerDrive.PAGE)));
                job.finish(t,null,null,0);
            }
        });
        reject(()->drive.bind(OWNER,"unexpected"));
        drive.bind(OWNER,"");
        reject(()->drive.upload("wrong",body));
        check(ID.equals(drive.upload(drive.allocate(),body)));
        check(TaskerDrive.pending()==null);
        check(Arrays.equals(body,drive.download(ID,DriveBackup.hash(body))));
        reject(()->drive.download(ID,"wrong"));
        reject(()->drive.download("../unsafe",null));
        TaskerDrive.Request incoming=new TaskerDrive.Request(OWNER,ID,null);
        String t=incoming.ticket;
        check(incoming.take(OWNER));
        reject(()->incoming.write(t,0,body));
        reject(()->incoming.write(t,2,new byte[60]));
        reject(()->incoming.finish(t,null,null,0));
        incoming.write(t,0,new byte[64]);
        reject(()->incoming.write(t,0,new byte[64]));
        incoming.finish(t,null,null,0);
        reject(()->incoming.finish(t,null,null,0));
        reject(()->incoming.write(t,64,new byte[64]));
        DriveBackup.UploadFailure fault=(DriveBackup.UploadFailure)TaskerDrive.error("rate",2400);
        check(fault.reason==DriveBackup.Reason.RATE && fault.after==2400);
        check(DriveBackup.taskerDelay(fault.reason,0,fault.after)==2400);
        long[] waits={300,600,1200,2400,3600,3600};
        for (int i=0;i<waits.length;i++) check(DriveBackup.taskerDelay(fault.reason,i,0)==waits[i]);
        check(DriveBackup.taskerDelay(DriveBackup.Reason.LOCAL,0,0)>=900);
        check(DriveBackup.remainingHold(3000,400)==2600);
        for (String issue : new String[]{"access","storage","daily","service"}) {
            DriveBackup.UploadFailure other=(DriveBackup.UploadFailure)TaskerDrive.error(issue,0);
            check(other.reason.name().equalsIgnoreCase(issue));
        }
        System.out.println("Tasker caller, tickets, pages, tamper, stale replies and retry holds passed");
    }
}
