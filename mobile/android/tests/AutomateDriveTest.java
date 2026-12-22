package local.straplab.phone;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.util.Arrays;
import java.util.Random;

public final class AutomateDriveTest {
    private static final String APP=AutomateDrive.APP, OWNER="c".repeat(64);
    private interface Attempt { void run() throws Exception; }
    private static void rejects(Attempt action) throws Exception {
        try { action.run(); throw new AssertionError("Should reject"); }
        catch (IOException expected) { }
    }
    private static void check(boolean ok) { if (!ok) throw new AssertionError(); }

    private static void grantLifecycle() throws Exception {
        int[] calls=new int[3];
        AutomateDrive.Link link=new AutomateDrive.Link() {
            public void open(AutomateDrive.Job j) throws IOException {
                calls[0]++;
                check(AutomateDrive.pending()==j);
                check(Arrays.equals(j.paths(),new String[]{"claim",j.ticket+"/mode",
                        j.ticket+(j.out==null?"/get":"/put")}));
                if (calls[0]==1) throw new IOException("incomplete grants");
            }
            public void send() {
                calls[1]++;
                AutomateDrive.Job j=AutomateDrive.pending();
                check(!j.progress().contains(OWNER) && !j.progress().contains(j.ticket));
                if (calls[0]==3) j.contacted();
            }
            public void close(AutomateDrive.Job j) {
                check(!j.matches(APP,OWNER,"claim"));
                calls[2]++;
            }
        };
        AutomateDrive drive=new AutomateDrive(link,1,1);
        drive.bind(OWNER,"");
        rejects(()->drive.upload(drive.allocate(),new byte[128]));
        check(calls[0]==1 && calls[1]==0 && calls[2]==1 && AutomateDrive.pending()==null);
        for (String phase:new String[]{"No flow response","did not read the first file"}) {
            try {
                drive.download("a".repeat(32)+".slp",null);
                throw new AssertionError();
            } catch (TaskerDrive.Unavailable absent) {
                check(absent.getMessage().contains(phase));
            }
        }
        check(calls[0]==3 && calls[1]==4 && calls[2]==3 && AutomateDrive.pending()==null);
    }

    public static void main(String[] args) throws Exception {
        grantLifecycle();
        check(DriveBackup.Mode.restore(false,false)==DriveBackup.Mode.MAC);
        check(DriveBackup.Mode.restore(true,false)==DriveBackup.Mode.TASKER);
        check(DriveBackup.Mode.restore(true,true)==DriveBackup.Mode.AUTOMATE);
        byte[] sealed=new byte[155555];
        new Random(41).nextBytes(sealed);
        rejects(()->AutomateDrive.read(null));
        rejects(()->AutomateDrive.read(new ByteArrayInputStream(new byte[1])));
        rejects(()->AutomateDrive.read(new ByteArrayInputStream(new byte[TaskerDrive.LIMIT+1])));
        for (boolean put:new boolean[]{true,false}) {
            AutomateDrive.Job j=new AutomateDrive.Job(OWNER,"object",put?sealed:null);
            String t=j.ticket;
            rejects(()->j.serve(null,OWNER,"claim"));
            rejects(()->j.serve("other.app",OWNER,"claim"));
            rejects(()->j.serve(APP,"wrong","claim"));
            rejects(()->j.serve(APP,OWNER,t+"/mode"));
            check(!j.receive(t,true));
            check(j.displayName("claim").equals(t) && j.serve(APP,OWNER,"claim").length==1);
            check(j.progress().contains("reading operation"));
            check(!j.receive(t,false));
            rejects(()->j.serve(APP,OWNER,"claim"));
            String path=t+(put?"/put":"/get");
            rejects(()->j.serve(APP,OWNER,path));
            check(j.serve(APP,OWNER,t+"/mode").length==1);
            check(j.progress().contains("preparing transfer"));
            check(j.displayName(t+"/mode").equals(put?"upload":"verify"));
            rejects(()->j.serve(APP,OWNER,t+"/mode"));
            rejects(()->j.serve(APP,OWNER,t+(put?"/get":"/put")));
            rejects(()->j.serve(APP,OWNER,"stale"+path));
            check(j.displayName(path).equals("object"));
            check(Arrays.equals(j.serve(APP,OWNER,path),put?sealed:new byte[1]));
            check(j.progress().contains(put?"upload":"fresh Drive download"));
            rejects(()->j.serve(APP,OWNER,path));
            check(!j.receive("stale",true) && j.receive(t,false) && !j.receive(t,false));
            j.cancel();
            check(!j.matches(APP,OWNER,"claim"));
        }
        int[] wakes={0};
        AutomateDrive drive=new AutomateDrive(()->{
            if (++wakes[0]==1) return;
            AutomateDrive.Job j=AutomateDrive.pending();
            j.serve(APP,OWNER,"claim");
            j.serve(APP,OWNER,j.ticket+"/mode");
            boolean upload=wakes[0]==2;
            j.serve(APP,OWNER,j.ticket+(upload?"/put":"/get"));
            check(j.receive(j.ticket,false));
            byte[] copy=sealed.clone();
            if (wakes[0]>=4) copy[31]^=4;
            j.complete(AutomateDrive.read(new ByteArrayInputStream(copy)),null);
        },1,1);
        rejects(()->drive.bind("bad",""));
        drive.bind(OWNER,"");
        rejects(()->drive.upload("bad",sealed));
        String file=drive.upload(drive.allocate(),sealed), hash=DriveBackup.hash(sealed);
        check(file.matches("[a-f0-9]{32}\\.slp"));
        check(Arrays.equals(drive.download(file,hash),sealed) && wakes[0]==2);
        check(Arrays.equals(drive.download(file,hash),sealed) && wakes[0]==3);
        rejects(()->drive.download(file,hash));
        rejects(()->drive.upload(drive.allocate(),sealed));
        rejects(()->drive.download("../"+file,hash));
        check(wakes[0]==5 && AutomateDrive.pending()==null);
        int[] missing={0};
        AutomateDrive asleep=new AutomateDrive(()->missing[0]++,1,1);
        asleep.bind(OWNER,"");
        rejects(()->asleep.upload(asleep.allocate(),sealed));
        check(missing[0]==2 && AutomateDrive.pending()==null);
        DriveBackup.UploadFailure rate=(DriveBackup.UploadFailure)AutomateDrive.error(
                "HTTP 403 userRateLimitExceeded private@example.org Retry-After: 1500");
        check(rate.reason==DriveBackup.Reason.RATE && rate.after==1500);
        check(DriveBackup.taskerDelay(rate.reason,0,rate.after)==1500);
        check(((DriveBackup.UploadFailure)AutomateDrive.error("429")).reason==DriveBackup.Reason.RATE);
        check(((DriveBackup.UploadFailure)AutomateDrive.error("storageQuotaExceeded")).reason==DriveBackup.Reason.STORAGE);
        check(!AutomateDrive.error("private@example.org").getMessage().contains("private"));
        long[] waits={300,600,1200,2400,3600,3600};
        for (int i=0;i<waits.length;i++) check(DriveBackup.taskerDelay(rate.reason,i,0)==waits[i]);
        System.out.println("Automate grant lifetime, phases, one-shot reads, restore, caller isolation, missed wake and quota tests passed");
    }
}
