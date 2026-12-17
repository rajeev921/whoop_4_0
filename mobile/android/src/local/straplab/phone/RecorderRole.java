package local.straplab.phone;

/** The Mac client produces "offline" only after a bounded reply timeout. */
final class RecorderRole {
    // The main looper owns transitions. The BLE looper also checks the grant
    // immediately before internal reconnection, including after a fallback.
    private volatile String role = "wait";
    private enum Reader { IDLE, HELD, DRAINING }
    private volatile Reader reader = Reader.IDLE;

    void update(String next) {
        if ("pixel".equals(next) || "mac".equals(next)
                || "wait".equals(next) || "offline".equals(next)) role = next;
    }

    boolean canAcquire() {
        String current = role;
        return "pixel".equals(current) || "offline".equals(current);
    }
    boolean standby() { return "mac".equals(role); }

    boolean claim() {
        if (reader != Reader.IDLE || !canAcquire()) return false;
        reader = Reader.HELD;
        return true;
    }

    boolean held() { return reader == Reader.HELD; }
    boolean canConnect() { return held() && canAcquire(); }
    boolean draining() { return reader == Reader.DRAINING; }

    // stop() posts work to another looper. Until the close callback arrives,
    // neither a second stop nor an early standby/reacquire is safe.
    boolean drain() {
        if (!held()) return false;
        reader = Reader.DRAINING;
        return true;
    }

    boolean released() {
        if (reader == Reader.IDLE) return false;
        reader = Reader.IDLE;
        return true;
    }

    // Rejoining Wi-Fi while already live must not tear down the working link
    // while the Mac checks if its own GATT session has already been released.
    boolean keepLive(boolean live) { return live && !standby(); }
}
