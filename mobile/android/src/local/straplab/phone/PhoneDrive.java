package local.straplab.phone;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/** Private Drive REST transport. No update, delete, redirect or sharing operation. */
final class PhoneDrive {
    static final String TITLE = "Strap Lab Pixel Backups";
    private static final String FOLDER = "application/vnd.google-apps.folder";
    private static final String BINARY = "application/octet-stream";
    private static final String FIELDS = "id,name,parents,ownedByMe,shared,trashed,mimeType,sha256Checksum,size";
    private static final String FILES = "/drive/v3/files";
    private static final int MAX_BYTES = 5 * 1024 * 1024;
    interface Transport {
        byte[] call(String path, byte[] request, String type, int limit) throws IOException;
    }
    private final Transport wire;

    PhoneDrive(Transport transport) { wire = transport; }

    static Transport google(String token) {
        if (token == null || !token.matches("[!-~]+")) throw new IllegalArgumentException();
        return (path, body, type, limit) -> {
            HttpsURLConnection http = (HttpsURLConnection) new URL("https://www.googleapis.com"+path).openConnection();
            try {
                http.setInstanceFollowRedirects(false);
                http.setUseCaches(false);
                http.setConnectTimeout(15000);
                http.setReadTimeout(60000);
                http.setRequestProperty("Authorization","Bearer "+token);
                if (body != null) {
                    http.setRequestMethod("POST");
                    http.setDoOutput(true);
                    http.setRequestProperty("Content-Type",type);
                    http.setFixedLengthStreamingMode(body.length);
                    try (OutputStream out = http.getOutputStream()) { out.write(body); }
                    catch (IOException early) { if (http.getResponseCode()<400) throw early; }
                }
                int code = http.getResponseCode();
                if (code != 200 && code != 201) {
                    String error = "";
                    if (http.getErrorStream()!=null) {
                        try { error=MacClient.read(http.getErrorStream(),8192); }
                        catch (IOException ignored) { }
                    }
                    throw new DriveBackup.UploadFailure(code,error,http.getHeaderField("Retry-After"));
                }
                try (InputStream input = http.getInputStream()) {
                    ByteArrayOutputStream result = new ByteArrayOutputStream();
                    byte[] buf = new byte[16384];
                    for (int n; (n=input.read(buf))!=-1;) {
                        require(result.size()+n <= limit);
                        result.write(buf,0,n);
                    }
                    return result.toByteArray();
                }
            } finally { http.disconnect(); }
        };
    }

    static void require(boolean valid) throws IOException {
        if (!valid) throw new IOException("Private Drive check failed");
    }

    private static String id(String value) throws IOException {
        require(value!=null && value.matches("[a-zA-Z0-9_-]{1,256}"));
        return value;
    }

    private static byte[] bytes(String value) { return value.getBytes(StandardCharsets.UTF_8); }

    private JSONObject json(String path, byte[] body, String type) throws IOException, JSONException {
        return new JSONObject(new String(wire.call(path,body,type,65536),StandardCharsets.UTF_8));
    }

    private JSONObject get(String path) throws IOException, JSONException { return json(path,null,null); }

    static final class WrongAccount extends IOException { }

    String account(String stamp) throws IOException, JSONException {
        JSONObject user = get("/drive/v3/about?fields=user(permissionId,emailAddress)").getJSONObject("user");
        String owner = id(user.getString("permissionId"));
        if (!DriveBackup.hash(bytes("straplab-owner-v1:"+owner)).equals(stamp)) throw new WrongAccount();
        String email = user.getString("emailAddress");
        require(email.contains("@") && email.length()<=320);
        return email;
    }

    static String privateItem(JSONObject item, String name, String parent, String type)
            throws IOException, JSONException {
        JSONArray parents=item.getJSONArray("parents");
        require(Boolean.TRUE.equals(item.get("ownedByMe")) && Boolean.FALSE.equals(item.get("shared"))
                && Boolean.FALSE.equals(item.get("trashed")) && name.equals(item.get("name"))
                && type.equals(item.get("mimeType")) && parents.length()==1
                && (parent==null || parent.equals(parents.get(0))));
        return id(item.getString("id"));
    }

    String folder(String saved) throws IOException, JSONException {
        String q="'root' in parents and name='"+TITLE+"' and trashed=false";
        JSONObject list=get(FILES+"?spaces=drive&corpora=user&pageSize=2&q="+URLEncoder.encode(q,"UTF-8")
                +"&fields=incompleteSearch,nextPageToken,files("+FIELDS+")");
        JSONArray files=list.getJSONArray("files");
        require(!list.optBoolean("incompleteSearch",false) && !list.has("nextPageToken") && files.length()<2);
        if (files.length()==0) {
            require(saved.isEmpty());
            String unique=allocate();
            JSONObject meta=new JSONObject().put("name",TITLE).put("mimeType",FOLDER).put("id",unique);
            JSONObject created=json(FILES+"?fields="+FIELDS,bytes(meta.toString()),"application/json");
            require(unique.equals(privateItem(created,TITLE,null,FOLDER)));
            return unique;
        }
        String found=privateItem(files.getJSONObject(0),TITLE,null,FOLDER);
        require(saved.isEmpty() || saved.equals(found));
        return found;
    }

    String allocate() throws IOException, JSONException {
        return id(get(FILES+"/generateIds?count=1&space=drive").getJSONArray("ids").getString(0));
    }

    static String name(String file) throws IOException {
        return DriveBackup.hash(bytes(id(file))).substring(0,32)+".slp";
    }

    void upload(String parent,String file,byte[] encrypted) throws IOException, JSONException {
        require(encrypted.length>60 && encrypted.length<=MAX_BYTES);
        String boundary="strap-"+UUID.randomUUID();
        JSONObject meta = new JSONObject().put("id",id(file)).put("name",name(file))
                .put("parents",new JSONArray().put(id(parent))).put("mimeType",BINARY);
        ByteArrayOutputStream body = new ByteArrayOutputStream();
        body.write(bytes("--"+boundary+"\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
                +meta+"\r\n--"+boundary+"\r\nContent-Type: "+BINARY+"\r\n\r\n"));
        body.write(encrypted);
        body.write(bytes("\r\n--"+boundary+"--\r\n"));
        JSONObject item=json("/upload/drive/v3/files?uploadType=multipart&fields="+FIELDS,
                body.toByteArray(),"multipart/related; boundary="+boundary);
        require(file.equals(privateItem(item,name(file),parent,BINARY))
                && DriveBackup.hash(encrypted).equals(item.getString("sha256Checksum"))
                && item.getLong("size")==encrypted.length);
    }

    byte[] download(String parent, String file, String expected) throws IOException, JSONException {
        String path=FILES+"/"+id(file);
        JSONObject meta=get(path+"?fields="+FIELDS);
        require(file.equals(privateItem(meta,name(file),id(parent),BINARY)));
        String digest=meta.getString("sha256Checksum");
        require(expected==null || digest.equals(expected));
        byte[] wireBytes=wire.call(path+"?alt=media",null,null,MAX_BYTES);
        require(wireBytes.length==meta.getLong("size") && digest.equals(DriveBackup.hash(wireBytes)));
        return wireBytes;
    }
}
