package local.straplab.phone;

/** The Mac client produces "offline" only after a bounded reply timeout. */
final class RecorderRole {
    private String role = "wait";

    void update(String next) {
        if ("pixel".equals(next) || "mac".equals(next)
                || "wait".equals(next) || "offline".equals(next)) role = next;
    }

    boolean canAcquire() { return "pixel".equals(role) || "offline".equals(role); }
    boolean standby() { return "mac".equals(role); }

    // Rejoining Wi-Fi while already live must not tear down the working link
    // while the Mac checks if its own GATT session has already been released.
    boolean keepLive(boolean live) { return live && !standby(); }
}
