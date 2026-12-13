package io.github.chakibbelgaid.wattch;

import java.util.Objects;

/** The daemon's acknowledgement of a RecordEvent; carries the same event as its EventBatch. */
public record RecordEventAck(Event event) {
    public RecordEventAck {
        Objects.requireNonNull(event, "event");
    }
}
