package io.github.chakibbelgaid.wattch;

/** A frame, message, or stream violated protocol v0.4. */
public class WattchProtocolException extends WattchException {
    private static final long serialVersionUID = 1L;

    public WattchProtocolException(String message) {
        super(message);
    }

    public WattchProtocolException(String message, Throwable cause) {
        super(message, cause);
    }
}
