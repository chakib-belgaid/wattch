package io.github.chakibbelgaid.wattch;

import java.util.Arrays;
import java.util.List;
import java.util.Objects;
import java.util.Optional;
import java.util.stream.Collectors;

/**
 * StartCapture parameters for {@link WattchClient#startCapture}.
 *
 * <p>{@code intervalMs == 0} selects milestone-only capture (the client then
 * always requests event reads). An empty {@code sourceIds} captures every
 * advertised source. Values are checked by the client when the capture starts.
 *
 * @param intervalMs periodic read interval in milliseconds (u64 on the wire)
 * @param sourceIds u32 source ids to capture; empty means all
 * @param eventReads ask the daemon to read its sources at each event
 * @param cgroupPath optional cgroup v2 leaf for per-capture telemetry (protocol 0.4)
 */
public record CaptureOptions(
        long intervalMs, List<Long> sourceIds, boolean eventReads, Optional<String> cgroupPath) {

    /** pywattch's default periodic interval for raw captures. */
    public static final long DEFAULT_INTERVAL_MS = 50;

    public CaptureOptions {
        sourceIds = List.copyOf(sourceIds);
        Objects.requireNonNull(cgroupPath, "cgroupPath");
    }

    /** 50 ms periodic capture of every source, no event reads, no cgroup. */
    public static CaptureOptions defaults() {
        return new CaptureOptions(DEFAULT_INTERVAL_MS, List.of(), false, Optional.empty());
    }

    /** Periodic capture of every source at {@code intervalMs}. */
    public static CaptureOptions everyMillis(long intervalMs) {
        return defaults().withIntervalMs(intervalMs);
    }

    public CaptureOptions withIntervalMs(long newIntervalMs) {
        return new CaptureOptions(newIntervalMs, sourceIds, eventReads, cgroupPath);
    }

    public CaptureOptions withSourceIds(List<Long> newSourceIds) {
        return new CaptureOptions(intervalMs, newSourceIds, eventReads, cgroupPath);
    }

    public CaptureOptions withSourceIds(long... newSourceIds) {
        return withSourceIds(Arrays.stream(newSourceIds).boxed().collect(Collectors.toList()));
    }

    public CaptureOptions withEventReads(boolean newEventReads) {
        return new CaptureOptions(intervalMs, sourceIds, newEventReads, cgroupPath);
    }

    public CaptureOptions withCgroupPath(String newCgroupPath) {
        return new CaptureOptions(intervalMs, sourceIds, eventReads, Optional.of(newCgroupPath));
    }
}
