package io.github.chakibbelgaid.wattch;

import java.io.PrintStream;
import java.util.Map;
import java.util.Objects;
import java.util.TreeMap;

/**
 * Prints one line per tagged phase and one per domain, in pywattch's format:
 *
 * <pre>
 * compute: 512.3 ms, 4.210000 J
 *   cpu/package/0/energy: 4.210000 J
 *   gpu/0/power: 12.500000 J (estimated)
 * </pre>
 */
public final class PrintHandler implements EnergyHandler {
    private final PrintStream stream;

    /** Prints to {@link System#out} as it is when the handler is created. */
    public PrintHandler() {
        this(System.out);
    }

    public PrintHandler(PrintStream stream) {
        this.stream = Objects.requireNonNull(stream, "stream");
    }

    @Override
    public void process(EnergyTrace trace) {
        for (EnergySample sample : trace) {
            stream.println(sample.tag() + ": " + PyFormat.fixed(sample.durationSeconds() * 1000, 1) + " ms, "
                    + PyFormat.fixed(sample.totalJoules(), 6) + " J");
            for (Map.Entry<String, Double> domain : new TreeMap<>(sample.energy()).entrySet()) {
                stream.println("  " + domain.getKey() + ": " + PyFormat.fixed(domain.getValue(), 6) + " J");
            }
            for (Map.Entry<String, Double> domain : new TreeMap<>(sample.estimatedEnergy()).entrySet()) {
                stream.println("  " + domain.getKey() + ": " + PyFormat.fixed(domain.getValue(), 6)
                        + " J (estimated)");
            }
        }
    }
}
