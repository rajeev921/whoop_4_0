package local.straplab.phone;

import java.io.IOException;

/** Receipt policy is owned by PhoneArchive, independently of the transfer app. */
abstract class ArchiveTransport {
    abstract void bind(String owner, String folder) throws IOException;
    abstract String allocate();
    abstract String upload(String reservation, byte[] sealed) throws IOException;
    abstract byte[] download(String file, String hash) throws IOException;
}
