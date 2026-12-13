package io.github.chakibbelgaid.wattch;

import java.util.Objects;
import java.util.function.Consumer;

/**
 * Receives validated capture data on the connection's reader thread.
 *
 * <p>Callbacks run in stream order on a single thread and must not block for
 * long or call back into the same {@link WattchClient}. An exception thrown
 * from a callback ends the capture: the connection is closed and the next
 * control call (record, stop) raises it.
 */
public interface CaptureListener {

    /** A raw batch that passed stream validation. */
    default void onRawBatch(RawSampleBatch batch) {}

    /** An event batch that passed stream validation. */
    default void onEventBatch(EventBatch batch) {}

    /** A listener for raw batches only. */
    static CaptureListener ofRawBatches(Consumer<RawSampleBatch> consumer) {
        Objects.requireNonNull(consumer, "consumer");
        return new CaptureListener() {
            @Override
            public void onRawBatch(RawSampleBatch batch) {
                consumer.accept(batch);
            }
        };
    }

    /** A listener that ignores all data. */
    static CaptureListener ignoring() {
        return new CaptureListener() {};
    }
}
