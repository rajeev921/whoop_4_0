package local.straplab.phone;

import java.io.BufferedInputStream;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.List;
import java.util.zip.GZIPInputStream;
import javax.crypto.Cipher;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;
import org.json.JSONArray;
import org.json.JSONException;

/** The Android and Mac archives use the same authenticated, ordered v1 records. */
final class PhoneProof {
    static void require(boolean valid) throws IOException {
        if (!valid) throw new IOException("Private archive check failed");
    }
    final List<PixelSync.Frame> frames = new ArrayList<>();
    final long first;
    long last, newest;

    PhoneProof(String source, byte[] key, byte[] body, long first, long last, long since)
            throws IOException, GeneralSecurityException, JSONException {
        require(source.matches("[0-9a-f]{32}") && key.length==32 && body.length>60 &&
                body.length<=5*1024*1024 && first>0 && last>=first && last-first<8192 && since>0);
        require(source.equals(new String(body,0,32,StandardCharsets.US_ASCII)));
        this.first=first;
        Cipher aes=Cipher.getInstance("AES/GCM/NoPadding");
        aes.init(Cipher.DECRYPT_MODE,new SecretKeySpec(key,"AES"),new GCMParameterSpec(128,body,32,12));
        byte[] packed=aes.doFinal(body,44,body.length-44);
        try (InputStream input=new BufferedInputStream(
                new GZIPInputStream(new ByteArrayInputStream(packed)),16384)) {
            String prefix="{\"v\":1,\"source\":\""+source+"\",\"rows\":[";
            for (int i=0;i<prefix.length();i++) require(input.read()==prefix.charAt(i));
            int total=prefix.length();
            for (long seq=first; seq<=last; seq++) {
                if (seq>first) require(input.read()==',');
                ByteArrayOutputStream row=new ByteArrayOutputStream();
                int c;
                do {
                    c=input.read();
                    require(c>=32 && c<127 && row.size()<3000);
                    row.write(c);
                } while (c!=']');
                total+=row.size()+1;
                require(total<=24*1024*1024+256);
                String encoded=row.toString("US-ASCII");
                JSONArray fields=new JSONArray(encoded);
                require(fields.length()==4 && fields.getLong(0)==seq);
                long ms=fields.getLong(1);
                require(ms>=since);
                PixelSync.Frame frame=new PixelSync.Frame(seq,ms,fields.getString(2),
                        Base64.getDecoder().decode(fields.getString(3)));
                require(frame.raw.length<=1928+4 && frame.json().equals(encoded));
                frames.add(frame);
                newest=Math.max(newest,ms);
                this.last=seq;
            }
            require(input.read()==']' && input.read()=='}' && input.read()==-1);
        }
    }

    // allowMissing is only valid on the second readback of an already
    // committed proof, when Mac cleanup or an interrupted page may precede us.
    void compare(List<PixelSync.Frame> local, long from, long to, boolean allowMissing) throws IOException {
        require(from>=first && to<=last && from<=to);
        long prev=from-1;
        for (PixelSync.Frame f : local) {
            require(f.seq>prev && f.seq<=to);
            PixelSync.Frame original=frames.get((int)(f.seq-first));
            require(original.time==f.time && original.channel.equals(f.channel)
                    && Arrays.equals(original.raw,f.raw));
            prev=f.seq;
        }
        require(allowMissing || local.size()==to-from+1);
    }
}
