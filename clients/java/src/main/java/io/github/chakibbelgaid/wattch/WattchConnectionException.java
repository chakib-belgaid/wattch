package io.github.chakibbelgaid.wattch;

/** The daemon socket could not be reached, timed out, or the connection dropped. */
public class WattchConnectionException extends WattchException {
    private static final long serialVersionUID = 1L;

    public WattchConnectionException(String message) {
        super(message);
    }

    public WattchConnectionException(String message, Throwable cause) {
        super(message, cause);
    }
}
