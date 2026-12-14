package io.github.chakibbelgaid.wattch;

import java.util.List;
import java.util.Objects;

/** A batch of raw samples in the capture's raw sequence space. */
public record RawSampleBatch(String runId, String nodeId, long batchSequenceNo, List<RawSample> samples) {
    public RawSampleBatch {
        Objects.requireNonNull(runId, "runId");
        Objects.requireNonNull(nodeId, "nodeId");
        samples = List.copyOf(samples);
    }
}
