package io.github.chakibbelgaid.wattch;

import java.util.Objects;

/**
 * A scoped measurement for try-with-resources, as pyJoules' {@code EnergyContext}:
 * opening starts a meter, {@link #record} opens a new phase, and closing stops
 * the meter and passes the trace to the handler.
 *
 * <pre>{@code
 * try (EnergyContext ctx = EnergyContext.open("phase1", new PrintHandler())) {
 *     workOne();
 *     ctx.record("phase2");
 *     workTwo();
 * }
 * }</pre>
 *
 * <p>If the body throws, the meter is still stopped (its socket closed) and the
 * handler still runs; a failure while closing is attached to the body's
 * exception as suppressed, as usual for try-with-resources.
 */
public final class EnergyContext implements AutoCloseable {
    private final EnergyMeter meter;
    private final EnergyHandler handler;
    private boolean closed;

    private EnergyContext(EnergyMeter meter, EnergyHandler handler) {
        this.meter = meter;
        this.handler = handler;
    }

    /** Opens a context with default configuration and the tag {@value EnergyMeter#DEFAULT_TAG}. */
    public static EnergyContext open(EnergyHandler handler) {
        return open(MeterConfig.defaults(), EnergyMeter.DEFAULT_TAG, handler);
    }

    public static EnergyContext open(String tag, EnergyHandler handler) {
        return open(MeterConfig.defaults(), tag, handler);
    }

    /** Starts a meter with {@code config}; the first phase is {@code tag}. */
    public static EnergyContext open(MeterConfig config, String tag, EnergyHandler handler) {
        Objects.requireNonNull(config, "config");
        Objects.requireNonNull(tag, "tag");
        Objects.requireNonNull(handler, "handler");
        EnergyMeter meter = new EnergyMeter(config);
        meter.start(tag);
        return new EnergyContext(meter, handler);
    }

    /** Closes the current phase and opens {@code tag}. */
    public void record(String tag) {
        meter.record(tag);
    }

    public EnergyMeter meter() {
        return meter;
    }

    /** The trace, once closed. */
    public EnergyTrace trace() {
        return meter.trace();
    }

    /** Stops the meter and calls the handler with the trace. Idempotent. */
    @Override
    public synchronized void close() {
        if (closed) {
            return;
        }
        closed = true;
        meter.stop();
        handler.process(meter.trace());
    }
}
