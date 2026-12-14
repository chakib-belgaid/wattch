package io.github.chakibbelgaid.wattch;

/**
 * The daemon answered with an Error frame.
 *
 * <p>{@link #code()} is the protocol error code (for example {@code 3} for
 * {@code UNKNOWN_SOURCE_ID}); {@link #daemonMessage()} is the daemon's text.
 */
public class WattchDaemonException extends WattchException {
    private static final long serialVersionUID = 1L;

    private final long code;
    private final String daemonMessage;

    public WattchDaemonException(long code, String daemonMessage) {
        this(code, daemonMessage, null);
    }

    public WattchDaemonException(long code, String daemonMessage, Throwable cause) {
        super("daemon error " + code + ": " + daemonMessage, cause);
        this.code = code;
        this.daemonMessage = daemonMessage;
    }

    /** Protocol error code (u32 on the wire). */
    public long code() {
        return code;
    }

    /** Message text sent by the daemon. */
    public String daemonMessage() {
        return daemonMessage;
    }
}
