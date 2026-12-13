package io.github.chakibbelgaid.wattch;

import java.util.List;
import java.util.Objects;

/** A batch of daemon-stamped events in the capture's event sequence space. */
public record EventBatch(String runId, String nodeId, long batchSequenceNo, List<Event> events) {
    public EventBatch {
        Objects.requireNonNull(runId, "runId");
        Objects.requireNonNull(nodeId, "nodeId");
        events = List.copyOf(events);
    }
}
