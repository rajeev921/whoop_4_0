package local.straplab.phone;

/** Monotonic time in ms. A high-rate interruption must not interrupt pulse. */
final class LiveGuard {
    static final long RETRY = 900_000;
    private final long started;
    private long updated, lastBurst, next;
    private double level;
    private boolean vendor;
    boolean supported;

    LiveGuard(long now, long cooldown) {
        started = now;
        next = now + Math.max(2_000, cooldown);
        level = -1;
    }

    boolean charge(long now, double percent, boolean fromVendor) {
        if (percent < 0 || percent > 100 || !Double.isFinite(percent)) return false;
        // Once the strap reports precise charge, a cached standard reading
        // (often 100%) must never extend its lifetime.
        if (vendor && !fromVendor) return false;
        if (fromVendor) vendor = true;
        level = percent;
        updated = now;
        return true;
    }

    void burst(long now) { lastBurst = now; }
    void pause(long now) { next = now + RETRY; }

    boolean allow(long now, boolean rawOn, boolean enoughSpace) {
        if (!supported || !enoughSpace || now - updated > 180_000) return false;
        if (rawOn) return level > 20 && now - lastBurst <= 25_000;
        return now >= next && level > 25 && (vendor || level != 100 || now - started >= 35_000);
    }
}
