package io.github.chakibbelgaid.wattch;

import java.nio.file.Path;
import java.time.Duration;
import java.util.Arrays;
import java.util.Collection;
import java.util.List;
import java.util.Objects;
import java.util.Optional;
import java.util.stream.Collectors;

/**
 * Configuration shared by {@link EnergyMeter}, {@link EnergyContext} and the {@link Energy} helpers.
 *
 * @param socketPath daemon socket; empty auto-detects ({@code /run/wattch}, then {@code $XDG_RUNTIME_DIR})
 * @param interval periodic sampling interval, a whole number of milliseconds;
 *     {@link Duration#ZERO} selects milestone-only capture
 * @param sourceIds u32 source ids to capture; empty captures every source
 * @param firstSampleTimeout how long {@link EnergyMeter#start} waits for the first sample
 */
public record MeterConfig(
        Optional<Path> socketPath, Duration interval, List<Long> sourceIds, Duration firstSampleTimeout) {

    public static final Duration DEFAULT_INTERVAL = Duration.ofMillis(10);
    public static final Duration DEFAULT_FIRST_SAMPLE_TIMEOUT = Duration.ofSeconds(5);

    public MeterConfig {
        Objects.requireNonNull(socketPath, "socketPath");
        Objects.requireNonNull(interval, "interval");
        Objects.requireNonNull(firstSampleTimeout, "firstSampleTimeout");
        if (interval.isNegative()) {
            throw new IllegalArgumentException("interval must not be negative");
        }
        if (interval.getNano() % 1_000_000 != 0) {
            throw new IllegalArgumentException(
                    "interval must be a whole number of milliseconds (the protocol carries interval_ms)");
        }
        if (firstSampleTimeout.isNegative() || firstSampleTimeout.isZero()) {
            throw new IllegalArgumentException("firstSampleTimeout must be positive");
        }
        sourceIds = List.copyOf(sourceIds);
    }

    /** Auto-detected socket, 10 ms interval, every source, 5 s first-sample timeout. */
    public static MeterConfig defaults() {
        return new MeterConfig(Optional.empty(), DEFAULT_INTERVAL, List.of(), DEFAULT_FIRST_SAMPLE_TIMEOUT);
    }

    public static Builder builder() {
        return new Builder();
    }

    public Builder toBuilder() {
        return new Builder()
                .socketPath(socketPath.orElse(null))
                .interval(interval)
                .sourceIds(sourceIds)
                .firstSampleTimeout(firstSampleTimeout);
    }

    /** True for interval zero: reads only at start, each record, and stop. */
    public boolean milestoneOnly() {
        return interval.isZero();
    }

    /** Builder for {@link MeterConfig}; unset fields keep their defaults. */
    public static final class Builder {
        private Path socketPath;
        private Duration interval = DEFAULT_INTERVAL;
        private List<Long> sourceIds = List.of();
        private Duration firstSampleTimeout = DEFAULT_FIRST_SAMPLE_TIMEOUT;

        private Builder() {}

        /** Daemon socket; {@code null} auto-detects. */
        public Builder socketPath(Path path) {
            this.socketPath = path;
            return this;
        }

        public Builder socketPath(String path) {
            return socketPath(path == null ? null : Path.of(path));
        }

        /** Periodic interval (whole milliseconds); zero selects milestone-only capture. */
        public Builder interval(Duration value) {
            this.interval = Objects.requireNonNull(value, "interval");
            return this;
        }

        /** Same as {@code interval(Duration.ZERO)}. */
        public Builder milestoneOnly() {
            return interval(Duration.ZERO);
        }

        public Builder sourceIds(long... ids) {
            this.sourceIds = Arrays.stream(ids).boxed().collect(Collectors.toList());
            return this;
        }

        public Builder sourceIds(Collection<Long> ids) {
            this.sourceIds = List.copyOf(ids);
            return this;
        }

        public Builder firstSampleTimeout(Duration value) {
            this.firstSampleTimeout = Objects.requireNonNull(value, "firstSampleTimeout");
            return this;
        }

        public MeterConfig build() {
            return new MeterConfig(Optional.ofNullable(socketPath), interval, sourceIds, firstSampleTimeout);
        }
    }
}
