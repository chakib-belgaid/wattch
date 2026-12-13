package io.github.chakibbelgaid.wattch;

import java.util.Collections;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.OptionalDouble;
import java.util.OptionalLong;
import java.util.TreeMap;

/**
 * What a source's raw values mean. Samples refer to it by {@link #localSourceId()} only.
 *
 * <p>Closed protocol concepts ({@code kind}, {@code unit}, {@code temporality},
 * {@code evidenceClass}, {@code samplingMode}) are kept as the daemon's
 * upper-case strings, as in pywattch, so a newer daemon's values pass through.
 *
 * @param localSourceId u32 source id, unique within one daemon connection
 * @param labels extension labels, sorted by key
 */
public record SourceDescriptor(
        long localSourceId,
        String sourceUid,
        String nodeId,
        String backend,
        String kind,
        String unit,
        String temporality,
        String evidenceClass,
        String sourcePath,
        String clockDomain,
        String samplingMode,
        Optional<String> parentSourceUid,
        OptionalLong nominalPeriodNs,
        OptionalDouble maxValue,
        OptionalDouble resolution,
        Map<String, String> labels) {

    public SourceDescriptor {
        Objects.requireNonNull(sourceUid, "sourceUid");
        Objects.requireNonNull(nodeId, "nodeId");
        Objects.requireNonNull(backend, "backend");
        Objects.requireNonNull(kind, "kind");
        Objects.requireNonNull(unit, "unit");
        Objects.requireNonNull(temporality, "temporality");
        Objects.requireNonNull(evidenceClass, "evidenceClass");
        Objects.requireNonNull(sourcePath, "sourcePath");
        Objects.requireNonNull(clockDomain, "clockDomain");
        Objects.requireNonNull(samplingMode, "samplingMode");
        Objects.requireNonNull(parentSourceUid, "parentSourceUid");
        Objects.requireNonNull(nominalPeriodNs, "nominalPeriodNs");
        Objects.requireNonNull(maxValue, "maxValue");
        Objects.requireNonNull(resolution, "resolution");
        labels = Collections.unmodifiableMap(new TreeMap<>(Objects.requireNonNull(labels, "labels")));
    }
}
