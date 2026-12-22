package local.straplab.phone;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import org.json.JSONException;
import org.json.JSONObject;

/** Exercise the actual Android wire and restore code without Google or a device. */
public final class PhoneDriveTest {
    private static final String SOURCE="a".repeat(32);
    private static final byte[] KEY=new byte[32];
    private interface Attempt { void run() throws Exception; }
    private static void reject(Attempt task) throws Exception {
        try { task.run(); throw new AssertionError("Should have been rejected"); }
        catch (IOException | GeneralSecurityException | JSONException expected) { }
    }
    private static void check(boolean ok) { if (!ok) throw new AssertionError(); }
    private static byte[] bytes(String s) { return s.getBytes(StandardCharsets.UTF_8); }
    private static PixelSync.Frame frame(long seq) {
        return new PixelSync.Frame(seq,1700000000000L+seq,"hr",new byte[]{22,70,0,4});
    }
    static final class Transport implements PhoneDrive.Transport {
        byte[] body;
        int posts,reads;
        boolean shared,drop,alter;
        String folder="{\"id\":\"rootChild\",\"name\":\"Strap Lab Pixel Backups\",\"parents\":[\"root\"],"
                +"\"ownedByMe\":true,\"shared\":false,\"trashed\":false,"
                +"\"mimeType\":\"application/vnd.google-apps.folder\"}";
        String metadata() throws IOException {
            return "{\"id\":\"fixed\",\"name\":\""+PhoneDrive.name("fixed")+"\","
                +"\"parents\":[\"rootChild\"],\"ownedByMe\":true,\"shared\":"+shared+",\"trashed\":false,"
                +"\"mimeType\":\"application/octet-stream\",\"size\":\""+body.length+"\","
                +"\"sha256Checksum\":\""+DriveBackup.hash(body)+"\"}";
        }
        public byte[] call(String path,byte[] request,String type,int limit) throws IOException {
            if (path.startsWith("/drive/v3/about?"))
                return bytes("{\"user\":{\"permissionId\":\"p\",\"emailAddress\":\"fixture@example.invalid\"}}");
            if (path.startsWith("/drive/v3/files?spaces=")) return bytes("{\"files\":["+folder+"]}");
            if (path.startsWith("/drive/v3/files/generateIds?")) return bytes("{\"ids\":[\"fixed\"]}");
            if (path.startsWith("/upload/drive/v3/files?uploadType=multipart")) {
                posts++;
                check(type.startsWith("multipart/related; boundary="));
                String wire=new String(request,StandardCharsets.ISO_8859_1);
                int start=wire.indexOf("application/octet-stream\r\n\r\n")+"application/octet-stream\r\n\r\n".length();
                check(start>30 && wire.contains("\"id\":\"fixed\""));
                body=Arrays.copyOfRange(request,start,wire.lastIndexOf("\r\n--"));
                if (drop) throw new IOException("lost POST response");
                return bytes(metadata());
            }
            if (path.equals("/drive/v3/files/fixed?alt=media")) {
                reads++;
                byte[] copy=body.clone();
                if (alter) copy[44]^=1;
                return copy;
            }
            if (path.startsWith("/drive/v3/files/fixed?fields=")) return bytes(metadata());
            throw new AssertionError("Unexpected network operation");
        }
    }

    private static void proof() throws Exception {
        List<PixelSync.Frame> rows=new ArrayList<>();
        for (int i=1;i<=8192;i++) rows.add(frame(i));
        DriveBackup.Chunk part=DriveBackup.seal(SOURCE,KEY,0,
                (limit,skip)->rows.subList((int)skip,(int)skip+limit));
        check(part.count==8192 && part.through==8192);
        Transport wire=new Transport();
        PhoneDrive drive=new PhoneDrive(wire);
        reject(()->drive.account("a".repeat(64)));
        check(drive.account(DriveBackup.hash(bytes("straplab-owner-v1:p"))).endsWith(".invalid"));
        String folder=drive.folder("");
        reject(()->drive.folder("different"));
        String one=wire.folder;
        wire.folder=one+","+one;
        reject(()->drive.folder(""));
        wire.folder=one.replace("false","true");
        reject(()->drive.folder(""));
        wire.folder=one;
        String file=drive.allocate();
        wire.drop=true;
        reject(()->drive.upload(folder,file,part.body));
        byte[] data=drive.download(folder,file,null);
        check(Arrays.equals(data,part.body) && wire.posts==1 && wire.reads==1);
        String expected=DriveBackup.hash(data);
        PhoneProof p=new PhoneProof(SOURCE,KEY,data,1,8192,1);
        p.compare(rows,1,8192,false);
        reject(()->p.compare(rows.subList(1,8192),1,8192,false));
        p.compare(rows.subList(128,8192),1,8192,true);
        reject(()->p.compare(List.of(new PixelSync.Frame(1,frame(1).time,"hr",new byte[]{0})),1,1,true));
        reject(()->new PhoneProof(SOURCE,KEY,data,2,8192,1));
        reject(()->new PhoneProof(SOURCE,KEY,data,1,8192,frame(2).time));
        reject(()->new PhoneProof("b".repeat(32),KEY,data,1,8192,1));
        data[44]^=1;
        reject(()->new PhoneProof(SOURCE,KEY,data,1,8192,1));
        wire.shared=true;
        reject(()->drive.download(folder,file,expected));
        check(wire.reads==1);
        wire.shared=false;
        wire.alter=true;
        reject(()->drive.download(folder,file,expected));
        wire.alter=false;
        reject(()->drive.download(folder,file,"0".repeat(64)));
        check(Arrays.equals(drive.download(folder,file,expected),part.body));
        check(wire.posts==1 && wire.reads==3);
        wire.drop=false;
        drive.upload(folder,file,part.body);
        for (int code : new int[]{403,429}) {
            DriveBackup.UploadFailure held=new DriveBackup.UploadFailure(code,
                    "{\"error\":{\"errors\":[{\"reason\":\"userRateLimitExceeded\"}]}}","300");
            check(held.reason==DriveBackup.Reason.RATE && held.after==300);
        }
    }
    private static void catchup() throws Exception {
        PixelSync.Request req=new PixelSync.Request(SOURCE,"live",0,0,List.of(),List.of(),false,
                null,null,null,88,true,frame(94));
        JSONObject msg=new JSONObject(new String(req.body,StandardCharsets.UTF_8));
        check(msg.getJSONArray("rows").length()==0 && msg.getJSONArray("liveProof").getInt(0)==94);
        String reply="{\"v\":1,\"role\":\"pixel\",\"after\":0,\"rows\":[],\"more\":false,\"verified\":0,\"ack\":";
        check(!new PixelSync.Reply(req,reply+"0}",94).more);
        check(new PixelSync.Reply(req,reply+"88}",94).more);
        reject(()->new PixelSync.Reply(req,reply+"89}",94));
        reject(()->new PixelSync.Reply(new PixelSync.Request(SOURCE,"live",0,0,List.of()),reply+"1}",94));
    }
    public static void main(String[] args) throws Exception {
        proof();
        catchup();
        System.out.println("Independent Drive restore, failure isolation and bounded gap recovery passed");
    }
}
