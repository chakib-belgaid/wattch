package io.github.chakibbelgaid.wattch;

import java.util.Objects;
import java.util.function.Function;
import java.util.function.Supplier;

/**
 * Higher-order energy measurement, the Java counterpart of pywattch's
 * {@code measure_energy} decorator.
 *
 * <pre>{@code
 * // Run once, get the value and the trace.
 * Measured<Model> trained = Energy.measure("train", () -> train(data));
 * double joules = trained.trace().totalJoules();
 *
 * // Measure every call; the handler receives each call's trace (default: PrintHandler).
 * Function<Batch, Result> infer = Energy.wrap(config, "infer", new CsvHandler("energy.csv"), model::infer);
 * }</pre>
 *
 * <p>Every helper starts a fresh {@link EnergyMeter} per call, so measured
 * calls must not overlap on one thread. Exceptions thrown by the work propagate
 * unchanged, checked ones included where the signature allows; the meter is
 * always stopped and its socket closed first, and a failure while stopping is
 * attached to the work's exception as suppressed. If the daemon cannot be
 * reached, the work is not run.
 */
public final class Energy {
    private Energy() {}

    // -- measure: run once, return value and trace ---------------------------------------

    public static <T, E extends Exception> Measured<T> measure(CheckedSupplier<T, E> work) throws E {
        return measure(MeterConfig.defaults(), EnergyMeter.DEFAULT_TAG, work);
    }

    public static <T, E extends Exception> Measured<T> measure(String tag, CheckedSupplier<T, E> work) throws E {
        return measure(MeterConfig.defaults(), tag, work);
    }

    public static <T, E extends Exception> Measured<T> measure(MeterConfig config, CheckedSupplier<T, E> work)
            throws E {
        return measure(config, EnergyMeter.DEFAULT_TAG, work);
    }

    /** Runs {@code work} once under a meter tagged {@code tag}. */
    public static <T, E extends Exception> Measured<T> measure(
            MeterConfig config, String tag, CheckedSupplier<T, E> work) throws E {
        Objects.requireNonNull(config, "config");
        Objects.requireNonNull(tag, "tag");
        Objects.requireNonNull(work, "work");
        EnergyMeter meter = new EnergyMeter(config);
        meter.start(tag);
        T value;
        try {
            value = work.get();
        } catch (Throwable failure) {
            try {
                meter.stop();
            } catch (RuntimeException | Error stopFailure) {
                failure.addSuppressed(stopFailure);
            }
            throw failure;
        }
        meter.stop();
        return new Measured<>(value, meter.trace());
    }

    // -- run: run once, return the trace ---------------------------------------------------

    public static <E extends Exception> EnergyTrace run(CheckedRunnable<E> work) throws E {
        return run(MeterConfig.defaults(), EnergyMeter.DEFAULT_TAG, work);
    }

    public static <E extends Exception> EnergyTrace run(String tag, CheckedRunnable<E> work) throws E {
        return run(MeterConfig.defaults(), tag, work);
    }

    public static <E extends Exception> EnergyTrace run(MeterConfig config, CheckedRunnable<E> work) throws E {
        return run(config, EnergyMeter.DEFAULT_TAG, work);
    }

    /** Runs {@code work} once under a meter tagged {@code tag} and returns its trace. */
    public static <E extends Exception> EnergyTrace run(MeterConfig config, String tag, CheckedRunnable<E> work)
            throws E {
        Objects.requireNonNull(work, "work");
        return Energy.<Void, E>measure(config, tag, () -> {
            work.run();
            return null;
        }).trace();
    }

    // -- wrap: measure every call, report to a handler -------------------------------------

    /** A supplier that measures each call and prints its trace with {@link PrintHandler}. */
    public static <T> Supplier<T> wrap(String tag, Supplier<T> function) {
        return wrap(MeterConfig.defaults(), tag, new PrintHandler(), function);
    }

    /** A supplier that measures each call under {@code config} and passes its trace to {@code handler}. */
    public static <T> Supplier<T> wrap(MeterConfig config, String tag, EnergyHandler handler, Supplier<T> function) {
        requireWrapArguments(config, tag, handler, function);
        return () -> invokeAndReport(config, tag, handler, function::get);
    }

    /** A function that measures each call and prints its trace with {@link PrintHandler}. */
    public static <T, R> Function<T, R> wrap(String tag, Function<T, R> function) {
        return wrap(MeterConfig.defaults(), tag, new PrintHandler(), function);
    }

    /** A function that measures each call under {@code config} and passes its trace to {@code handler}. */
    public static <T, R> Function<T, R> wrap(
            MeterConfig config, String tag, EnergyHandler handler, Function<T, R> function) {
        requireWrapArguments(config, tag, handler, function);
        return input -> invokeAndReport(config, tag, handler, () -> function.apply(input));
    }

    /** A runnable that measures each run and prints its trace with {@link PrintHandler}. */
    public static Runnable wrap(String tag, Runnable function) {
        return wrap(MeterConfig.defaults(), tag, new PrintHandler(), function);
    }

    /** A runnable that measures each run under {@code config} and passes its trace to {@code handler}. */
    public static Runnable wrap(MeterConfig config, String tag, EnergyHandler handler, Runnable function) {
        requireWrapArguments(config, tag, handler, function);
        return () -> invokeAndReport(config, tag, handler, () -> {
            function.run();
            return null;
        });
    }

    private static void requireWrapArguments(MeterConfig config, String tag, EnergyHandler handler, Object function) {
        Objects.requireNonNull(config, "config");
        Objects.requireNonNull(tag, "tag");
        Objects.requireNonNull(handler, "handler");
        Objects.requireNonNull(function, "function");
    }

    /**
     * As pywattch's decorator: stop and report even when the work throws, so the
     * handler also sees failed calls; the work's exception wins.
     */
    private static <T> T invokeAndReport(
            MeterConfig config, String tag, EnergyHandler handler, CheckedSupplier<T, RuntimeException> work) {
        EnergyMeter meter = new EnergyMeter(config);
        meter.start(tag);
        T value;
        try {
            value = work.get();
        } catch (Throwable failure) {
            try {
                meter.stop();
                handler.process(meter.trace());
            } catch (RuntimeException | Error reportFailure) {
                failure.addSuppressed(reportFailure);
            }
            throw failure;
        }
        meter.stop();
        handler.process(meter.trace());
        return value;
    }
}
