package local.straplab.phone;

/** An explicit choice for one foreground recording, including its reconnects. */
enum RecordingMode {
    STANDARD("local.straplab.phone.STANDARD"),
    CONTROLS("local.straplab.phone.CONTROLS");

    final String action;

    RecordingMode(String action) { this.action = action; }

    static RecordingMode fromAction(String action) {
        for (RecordingMode mode : values()) {
            if (mode.action.equals(action)) return mode;
        }
        return null;
    }

    // Both the initial connection and the shutdown drain come through here.
    // A previous session's pending stop does not grant this session consent.
    boolean allowsCommand(int operation) {
        return this == CONTROLS && (operation == 3 || operation == -3
                || operation == 63 || operation == -63 || operation == 7 || operation == 26);
    }
}
