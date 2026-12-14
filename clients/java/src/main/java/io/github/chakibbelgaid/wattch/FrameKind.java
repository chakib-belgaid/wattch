package io.github.chakibbelgaid.wattch;

/** Wire frame kinds of protocol v0.4 (u16 on the wire). */
enum FrameKind {
    HELLO_REQUEST(1),
    HELLO_RESPONSE(2),
    START_CAPTURE(3),
    STOP_CAPTURE(4),
    START_CAPTURE_ACK(5),
    STOP_CAPTURE_ACK(6),
    RECORD_EVENT(7),
    RECORD_EVENT_ACK(8),
    RAW_SAMPLE_BATCH(10),
    EVENT_BATCH(11),
    ERROR(255);

    private final int code;

    FrameKind(int code) {
        this.code = code;
    }

    int code() {
        return code;
    }

    /** The kind for a wire code, or {@code null} when the code is unknown. */
    static FrameKind fromCode(int code) {
        for (FrameKind kind : values()) {
            if (kind.code == code) {
                return kind;
            }
        }
        return null;
    }

    /** Event kinds were added in wire minor 2. */
    boolean requiresEventWireVersion() {
        return this == RECORD_EVENT || this == RECORD_EVENT_ACK || this == EVENT_BATCH;
    }
}
