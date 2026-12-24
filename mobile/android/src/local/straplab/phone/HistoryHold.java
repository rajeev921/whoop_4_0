package local.straplab.phone;

import local.straplab.phone.RecorderStats.Count;

/** Tells a short retry from strap history that has really stopped. The reader
 * retries a batch that fails a check after 30 or 60 seconds, and the strap
 * keeps it. History has stopped only when the phone kept trying for ten
 * minutes, at least three tries failed a check and no batch was confirmed.
 * Display only, never an input to the recorder. */
final class HistoryHold {
    static final long AFTER = 600_000;
    // Longer than the five minutes the reader waits at most between ordinary
    // tries. After a longer break earlier failures say nothing about now.
    static final long BREAK = 420_000;
    static final int FAILURES = 3;

    private long since, last;
    private int failures;
    private String stopped = "";

    /** Call once when a history session ends, for whatever reason. */
    synchronized void ended(HistoryReader session, long now) {
        Count why = session.reason();
        if (session.advanced() || why == Count.CAUGHT_UP || now - last > BREAK) clear();
        last = now;
        // Newer pages than the checked range, after a saved batch: a normal end.
        if (session.retryDelay() == HistoryReader.CAUGHT_UP) return;
        if (why != Count.OTHER_INVALID && why != Count.HEAD_EXCEEDED
                && why != Count.UNVERIFIED && why != Count.RANGE_CHANGED) return;
        if (failures++ == 0) since = now;
        if (session.needsNewerMac()) stopped = "mac";
        else if (failures >= FAILURES && now - since >= AFTER)
            stopped = why == Count.RANGE_CHANGED ? "position" : "check";
    }

    /** The owner stopped recording, or the Mac changed what the phone may read. */
    synchronized void clear() {
        failures = 0;
        stopped = "";
    }

    /** Empty while history works or only retries, else what holds it. */
    synchronized String stopped() { return stopped; }
}
