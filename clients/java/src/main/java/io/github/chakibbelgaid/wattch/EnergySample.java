package io.github.chakibbelgaid.wattch;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;

/**
 * Energy attributed to one tagged phase.
 *
 * @param tag the phase tag (the tag of the marker that opened it)
 * @param durationSeconds wall-clock duration between the phase's markers
 * @param energy joules per energy domain (source path) from cumulative counters
 * @param estimatedEnergy joules per domain integrated from instant power sources (estimates)
 * @param topLevelDomains the non-overlapping cumulative domains summed by
 *     {@link #totalJoules()}, when topology is known
 */
public record EnergySample(
        String tag,
        double durationSeconds,
        Map<String, Double> energy,
        Map<String, Double> estimatedEnergy,
        Optional<List<String>> topLevelDomains) {

    public EnergySample {
        Objects.requireNonNull(tag, "tag");
        energy = Collections.unmodifiableMap(new LinkedHashMap<>(energy));
        estimatedEnergy = Collections.unmodifiableMap(new LinkedHashMap<>(estimatedEnergy));
        topLevelDomains = topLevelDomains.map(List::copyOf);
    }

    /** A sample without topology information: {@link #totalJoules()} sums every measured domain. */
    public EnergySample(String tag, double durationSeconds, Map<String, Double> energy,
            Map<String, Double> estimatedEnergy) {
        this(tag, durationSeconds, energy, estimatedEnergy, Optional.empty());
    }

    /**
     * Convenience total, as in pywattch: the top-level measured domains (nested
     * children such as RAPL core/dram under package are never double counted);
     * all measured domains when topology is unknown; and only when nothing was
     * measured, the instant-power estimates.
     */
    public double totalJoules() {
        double total = 0.0;
        if (!energy.isEmpty()) {
            if (topLevelDomains.isPresent()) {
                for (String domain : topLevelDomains.get()) {
                    Double joules = energy.get(domain);
                    if (joules != null) {
                        total += joules;
                    }
                }
                return total;
            }
            for (double joules : energy.values()) {
                total += joules;
            }
            return total;
        }
        for (double joules : estimatedEnergy.values()) {
            total += joules;
        }
        return total;
    }
}
