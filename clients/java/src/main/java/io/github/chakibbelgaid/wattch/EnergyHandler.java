package io.github.chakibbelgaid.wattch;

/**
 * Receives the trace of a finished measurement, as pyJoules' handler concept.
 * Any lambda {@code trace -> ...} is a handler; see {@link PrintHandler} and {@link CsvHandler}.
 */
@FunctionalInterface
public interface EnergyHandler {
    void process(EnergyTrace trace);
}
