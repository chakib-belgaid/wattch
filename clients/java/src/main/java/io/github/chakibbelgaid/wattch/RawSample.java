package io.github.chakibbelgaid.wattch;

import java.util.Objects;
import java.util.OptionalLong;

/**
 * One hot-path sample: a source id, its sequence number, the daemon's
 * monotonic timestamp, and the raw value.
 *
 * @param wrapCount daemon-tracked wrap count of a bounded cumulative counter, when reported
 * @param wrapDiscontinuous true when the daemon's wrap guard may have missed wraps
 */
public record RawSample(
        long sourceId,
        long sequenceNo,
        long monotonicNs,
        RawValue value,
        OptionalLong wrapCount,
        boolean wrapDiscontinuous) {

    public RawSample {
        Objects.requireNonNull(value, "value");
        Objects.requireNonNull(wrapCount, "wrapCount");
    }

    /** Shorthand for {@code value().numericValue()}. */
    public double numericValue() {
        return value.numericValue();
    }
}
