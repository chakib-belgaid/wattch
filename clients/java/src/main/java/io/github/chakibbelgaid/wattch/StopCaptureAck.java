package io.github.chakibbelgaid.wattch;

import java.util.Objects;

/** The daemon's final counts for a capture; the client checks them against what it observed. */
public record StopCaptureAck(String runId, long batchesSent, long samplesSent) {
    public StopCaptureAck {
        Objects.requireNonNull(runId, "runId");
    }
}
