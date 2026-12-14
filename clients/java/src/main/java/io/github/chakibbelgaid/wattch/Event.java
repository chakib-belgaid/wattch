package io.github.chakibbelgaid.wattch;

import java.util.Collections;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.TreeMap;

/**
 * A daemon-stamped event. {@code monotonicNs} is the daemon's receipt stamp;
 * {@code read} is present only when the daemon read its sources for this event.
 */
public record Event(
        String eventId,
        String runId,
        String nodeId,
        long monotonicNs,
        String kind,
        Map<String, String> labels,
        Optional<EventRead> read) {

    public Event {
        Objects.requireNonNull(eventId, "eventId");
        Objects.requireNonNull(runId, "runId");
        Objects.requireNonNull(nodeId, "nodeId");
        Objects.requireNonNull(kind, "kind");
        labels = Collections.unmodifiableMap(new TreeMap<>(Objects.requireNonNull(labels, "labels")));
        Objects.requireNonNull(read, "read");
    }
}
