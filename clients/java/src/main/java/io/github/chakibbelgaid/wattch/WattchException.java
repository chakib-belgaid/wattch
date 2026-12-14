package io.github.chakibbelgaid.wattch;

/** Base class for every error raised by the Wattch Java client. */
public class WattchException extends RuntimeException {
    private static final long serialVersionUID = 1L;

    public WattchException(String message) {
        super(message);
    }

    public WattchException(String message, Throwable cause) {
        super(message, cause);
    }
}
