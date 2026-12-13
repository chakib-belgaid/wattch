package io.github.chakibbelgaid.wattch;

import java.util.List;
import java.util.Objects;

/**
 * The daemon's acceptance of a StartCapture.
 *
 * @param eventReads true only when the daemon granted event reads; not granting is not an error
 * @param dynamicSources per-capture sources (protocol 0.4 cgroup telemetry); their ids are
 *     also in {@code acceptedSourceIds}
 */
public record StartCaptureAck(
        String runId,
        List<Long> acceptedSourceIds,
        boolean eventReads,
        List<SourceDescriptor> dynamicSources) {

    public StartCaptureAck {
        Objects.requireNonNull(runId, "runId");
        acceptedSourceIds = List.copyOf(acceptedSourceIds);
        dynamicSources = List.copyOf(dynamicSources);
    }
}
