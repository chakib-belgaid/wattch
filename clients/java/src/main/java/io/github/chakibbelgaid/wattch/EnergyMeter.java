package io.github.chakibbelgaid.wattch;

import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.locks.Condition;
import java.util.concurrent.locks.ReentrantLock;
import java.util.stream.Collectors;

/**
 * Measures the energy of tagged code phases through a Wattch daemon.
 *
 * <pre>{@code
 * EnergyMeter meter = EnergyMeter.builder().interval(Duration.ofMillis(10)).build();
 * try (meter) {
 *     meter.start("setup");
 *     loadData();
 *     meter.record("compute");
 *     compute();
 * }                                   // close() stops the meter
 * for (EnergySample sample : meter.trace()) {
 *     System.out.println(sample.tag() + " " + sample.totalJoules());
 * }
 * }</pre>
 *
 * <p>Semantics, as pywattch: each marker ({@code start}/{@code record}/{@code stop})
 * snapshots the most recent daemon sample, so phase boundaries are quantized to
 * the sampling interval; {@code stop} waits for one fresh sample so the last
 * phase covers all work before it. Cumulative energy counters become
 * wrap-corrected joule deltas; point-in-time {@code INSTANT} power sources
 * (WATT/MILLIWATT) are integrated with the trapezoidal rule as they stream in
 * and reported separately as estimates. With a zero interval (milestone-only,
 * protocol ADR 0003) the daemon reads only at start, each {@code record}
 * (a {@code MILESTONE} event with an event read), and stop.
 *
 * <p>Lifecycle methods are synchronized; a meter measures one run at a time.
 */
public final class EnergyMeter implements AutoCloseable {
    public static final String DEFAULT_TAG = "start";
    static final String RUN_ID_PREFIX = "jwattch-meter-";
    private static final String STOP_TAG = "__stop__";
    private static final long FIRST_SAMPLE_POLL_NS = 10_000_000L;

    private final MeterConfig config;

    // Lifecycle state, guarded by this.
    private WattchClient client;
    private String runId = "";
    private boolean milestoneOnly;
    private long milestoneSeq;
    private StopCaptureAck stopAck;
    private EnergyTrace trace;

    // Sample state, guarded by lock: written by the connection's reader thread.
    private final ReentrantLock lock = new ReentrantLock();
    private final Condition sampled = lock.newCondition();
    private Map<Long, SourceDescriptor> sources = Map.of();
    private final Map<Long, Double> latest = new HashMap<>();
    private final Map<Long, Long> latestWraps = new HashMap<>();
    private final Map<Long, Integer> discontinuityCounts = new HashMap<>();
    private final Set<Long> latestDiscontinuous = new HashSet<>();
    private long latestNs;
    private boolean sawBatch;
    private RuntimeException ingestError;
    private final Map<Long, EnergyAccounting.PowerPoint> instantLast = new HashMap<>();
    private final Map<Long, Double> instantJoules = new LinkedHashMap<>();
    private final List<Marker> markers = new ArrayList<>();

    private record Marker(
            String tag,
            long wallNanos,
            Map<Long, Double> cumulative,
            long monotonicNs,
            Map<Long, Double> instantJoules,
            Map<Long, Long> wrapCounts,
            Map<Long, Integer> discontinuityCounts,
            Set<Long> wrapDiscontinuous) {}

    /** A meter with {@link MeterConfig#defaults()}. */
    public EnergyMeter() {
        this(MeterConfig.defaults());
    }

    public EnergyMeter(MeterConfig config) {
        this.config = Objects.requireNonNull(config, "config");
    }

    public static Builder builder() {
        return new Builder();
    }

    public MeterConfig config() {
        return config;
    }

    // -- lifecycle -------------------------------------------------------------------

    /** Starts measuring with the tag {@value #DEFAULT_TAG}. */
    public void start() {
        start(DEFAULT_TAG);
    }

    /**
     * Connects, starts a capture, waits for the first sample, and opens the phase {@code tag}.
     *
     * @throws WattchException if already started or no sample arrives within the first-sample timeout
     */
    public synchronized void start(String tag) {
        Objects.requireNonNull(tag, "tag");
        if (client != null) {
            throw new WattchException("meter already started");
        }
        trace = null;
        stopAck = null;
        milestoneOnly = config.milestoneOnly();
        milestoneSeq = 0;
        runId = RUN_ID_PREFIX + WattchClient.epochNanos();

        WattchClient connected = WattchClient.connect(
                config.socketPath().orElse(null), WattchClient.DEFAULT_CLIENT_NAME);
        try {
            Map<Long, SourceDescriptor> byId = new LinkedHashMap<>();
            for (SourceDescriptor source : connected.sources()) {
                byId.put(source.localSourceId(), source);
            }
            lock.lock();
            try {
                markers.clear();
                latest.clear();
                latestWraps.clear();
                discontinuityCounts.clear();
                latestDiscontinuous.clear();
                latestNs = 0;
                sawBatch = false;
                ingestError = null;
                instantLast.clear();
                instantJoules.clear();
                sources = Collections.unmodifiableMap(byId);
                for (SourceDescriptor source : byId.values()) {
                    if (EnergyAccounting.isInstantPower(source)) {
                        instantJoules.put(source.localSourceId(), 0.0);
                    }
                }
            } finally {
                lock.unlock();
            }
            CaptureOptions options = new CaptureOptions(
                    config.interval().toMillis(), config.sourceIds(), milestoneOnly, Optional.empty());
            connected.startCapture(runId, options, CaptureListener.ofRawBatches(this::onBatch));
        } catch (RuntimeException | Error e) {
            connected.close();
            throw e;
        }
        client = connected;

        boolean gotFirstBatch = awaitFirstBatch(connected);
        RuntimeException readerError = takeIngestError();
        if (!gotFirstBatch || readerError != null) {
            client = null;
            try {
                if (!gotFirstBatch && !connected.isOpen()) {
                    connected.stopCapture(runId); // raises the connection's failure
                }
            } finally {
                connected.close();
            }
            if (readerError != null) {
                throw new WattchException("capture reader failed: " + readerError, readerError);
            }
            throw new WattchException("no samples from daemon within "
                    + PyFormat.repr(config.firstSampleTimeout().toNanos() / 1e9) + "s");
        }
        mark(tag);
    }

    /**
     * Closes the current phase and opens the phase {@code tag}. In milestone-only
     * mode this sends a {@code MILESTONE} event (labels {@code {tag: <tag>}}) so
     * the daemon reads its sources at this instant.
     */
    public synchronized void record(String tag) {
        Objects.requireNonNull(tag, "tag");
        if (client == null) {
            throw new WattchException("meter is not running");
        }
        if (milestoneOnly) {
            milestoneSeq++;
            client.recordEvent(runId, "milestone-" + milestoneSeq, "MILESTONE", Map.of("tag", tag));
        }
        mark(tag);
    }

    /** Closes the last phase, stops the capture, and closes the socket. Idempotent. */
    public synchronized void stop() {
        if (client == null) {
            return;
        }
        WattchClient active = client;
        if (milestoneOnly) {
            try {
                stopAck = active.stopCapture(runId);
            } finally {
                active.close();
                client = null;
            }
            rethrowIngestError();
            mark(STOP_TAG);
            return;
        }
        // Wait for one sample taken after this instant so the final marker covers
        // all work done before stop(). Without this, phases shorter than the
        // sampling interval would report 0 J; with it they may include up to one
        // extra interval of idle energy instead.
        waitForFreshSample(active);
        mark(STOP_TAG);
        try {
            stopAck = active.stopCapture(runId);
        } finally {
            active.close();
            client = null;
        }
        rethrowIngestError();
    }

    /** Same as {@link #stop()}, for try-with-resources. */
    @Override
    public void close() {
        stop();
    }

    // -- results -----------------------------------------------------------------------

    /**
     * The phases of the last run.
     *
     * @throws WattchException while the meter is running
     */
    public synchronized EnergyTrace trace() {
        if (client != null) {
            throw new WattchException("stop the meter before reading the trace");
        }
        if (trace == null) {
            trace = buildTrace();
        }
        return trace;
    }

    /** Energy domains (cumulative energy source paths) of the connected daemon. */
    public List<String> domains() {
        lock.lock();
        try {
            return domainsOf(sources.values());
        } finally {
            lock.unlock();
        }
    }

    /** The daemon's final counts for the last run, once stopped. */
    public synchronized Optional<StopCaptureAck> stopAck() {
        return Optional.ofNullable(stopAck);
    }

    public synchronized boolean isRunning() {
        return client != null;
    }

    /** Energy domains (cumulative energy source paths) among {@code sources}. */
    public static List<String> domainsOf(Collection<SourceDescriptor> sources) {
        return sources.stream()
                .filter(EnergyAccounting::isCumulativeEnergy)
                .map(SourceDescriptor::sourcePath)
                .collect(Collectors.toUnmodifiableList());
    }

    // -- internals -----------------------------------------------------------------------

    private boolean awaitFirstBatch(WattchClient connected) {
        long deadline = System.nanoTime() + config.firstSampleTimeout().toNanos();
        lock.lock();
        try {
            while (!sawBatch) {
                long remaining = deadline - System.nanoTime();
                if (remaining <= 0 || !connected.isOpen()) {
                    return false;
                }
                try {
                    // Short slices so a failed connection ends the wait early.
                    sampled.awaitNanos(Math.min(remaining, FIRST_SAMPLE_POLL_NS));
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    return false;
                }
            }
            return true;
        } finally {
            lock.unlock();
        }
    }

    private void waitForFreshSample(WattchClient connected) {
        long intervalNs = config.interval().toNanos();
        long deadline = System.nanoTime() + Math.max(3 * intervalNs, Duration.ofMillis(100).toNanos());
        lock.lock();
        try {
            long seenNs = latestNs;
            while (latestNs <= seenNs) {
                long remaining = deadline - System.nanoTime();
                if (remaining <= 0 || !connected.isOpen()) {
                    return;
                }
                try {
                    // Short slices so a failed connection ends the wait early.
                    sampled.awaitNanos(Math.min(remaining, FIRST_SAMPLE_POLL_NS));
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    return;
                }
            }
        } finally {
            lock.unlock();
        }
    }

    private RuntimeException takeIngestError() {
        lock.lock();
        try {
            RuntimeException error = ingestError;
            ingestError = null;
            return error;
        } finally {
            lock.unlock();
        }
    }

    private void rethrowIngestError() {
        RuntimeException error = takeIngestError();
        if (error != null) {
            throw new WattchException("capture reader failed: " + error, error);
        }
    }

    /** Runs on the connection's reader thread. */
    private void onBatch(RawSampleBatch batch) {
        lock.lock();
        try {
            try {
                ingestLocked(batch);
            } catch (RuntimeException e) {
                if (ingestError == null) {
                    ingestError = e;
                }
            }
            sawBatch = true;
            sampled.signalAll();
        } finally {
            lock.unlock();
        }
    }

    private void ingestLocked(RawSampleBatch batch) {
        for (RawSample sample : batch.samples()) {
            long sourceId = sample.sourceId();
            SourceDescriptor source = sources.get(sourceId);
            if (source == null) {
                throw new WattchException("daemon sent sample for unknown source id " + sourceId);
            }
            double value = sample.numericValue();
            latest.put(sourceId, value);
            if (sample.wrapCount().isPresent()) {
                latestWraps.put(sourceId, sample.wrapCount().getAsLong());
            }
            if (sample.wrapDiscontinuous()) {
                latestDiscontinuous.add(sourceId);
                discontinuityCounts.merge(sourceId, 1, Integer::sum);
            } else {
                latestDiscontinuous.remove(sourceId);
            }
            latestNs = Math.max(latestNs, sample.monotonicNs());
            Double integrated = instantJoules.get(sourceId);
            if (integrated != null) {
                double watts = value * EnergyAccounting.POWER_UNIT_TO_WATTS.get(source.unit());
                EnergyAccounting.PowerPoint previous = instantLast.get(sourceId);
                if (previous != null) {
                    instantJoules.put(sourceId, integrated + EnergyAccounting.trapezoid(
                            previous.monotonicNs(), previous.watts(), sample.monotonicNs(), watts));
                }
                instantLast.put(sourceId, new EnergyAccounting.PowerPoint(sample.monotonicNs(), watts));
            }
        }
    }

    private void mark(String tag) {
        lock.lock();
        try {
            markers.add(new Marker(
                    tag,
                    System.nanoTime(),
                    Map.copyOf(latest),
                    latestNs,
                    Map.copyOf(instantJoules),
                    Map.copyOf(latestWraps),
                    Map.copyOf(discontinuityCounts),
                    Set.copyOf(latestDiscontinuous)));
        } finally {
            lock.unlock();
        }
    }

    private EnergyTrace buildTrace() {
        lock.lock();
        try {
            // Pick top-level domains among the captured sources only: a parent the
            // caller did not request must not hide its captured children. An empty
            // source list captures every source.
            List<SourceDescriptor> captured = sources.values().stream()
                    .filter(s -> config.sourceIds().isEmpty() || config.sourceIds().contains(s.localSourceId()))
                    .collect(Collectors.toList());
            List<String> topLevelDomains = EnergyAccounting.selectTopLevelCumulativeDomains(captured);
            List<EnergySample> samples = new ArrayList<>();
            for (int i = 0; i + 1 < markers.size(); i++) {
                Marker begin = markers.get(i);
                Marker end = markers.get(i + 1);
                Map<String, Double> energy = new LinkedHashMap<>();
                for (SourceDescriptor source : sources.values()) {
                    if (!"CUMULATIVE".equals(source.temporality())) {
                        continue;
                    }
                    Double scale = EnergyAccounting.ENERGY_UNIT_TO_JOULES.get(source.unit());
                    if (scale == null) {
                        continue;
                    }
                    long id = source.localSourceId();
                    Double startValue = begin.cumulative().get(id);
                    Double endValue = end.cumulative().get(id);
                    if (startValue == null || endValue == null) {
                        continue;
                    }
                    boolean discontinuous = end.wrapDiscontinuous().contains(id)
                            || end.discontinuityCounts().getOrDefault(id, 0)
                                    > begin.discontinuityCounts().getOrDefault(id, 0);
                    double delta = EnergyAccounting.cumulativeDelta(
                            startValue,
                            endValue,
                            source.maxValue(),
                            begin.wrapCounts().get(id),
                            end.wrapCounts().get(id),
                            discontinuous);
                    energy.put(source.sourcePath(), delta * scale);
                }

                Map<String, Double> estimated = new LinkedHashMap<>();
                for (long id : instantJoules.keySet()) {
                    SourceDescriptor source = sources.get(id);
                    double beginJoules = begin.instantJoules().getOrDefault(id, 0.0);
                    double endJoules = end.instantJoules().getOrDefault(id, beginJoules);
                    if (endJoules > beginJoules) {
                        estimated.put(source.sourcePath(), endJoules - beginJoules);
                    }
                }

                samples.add(new EnergySample(
                        begin.tag(),
                        (end.wallNanos() - begin.wallNanos()) / 1e9,
                        energy,
                        estimated,
                        Optional.of(topLevelDomains)));
            }
            return new EnergyTrace(samples);
        } finally {
            lock.unlock();
        }
    }

    /** Builds an {@link EnergyMeter}; the same settings as {@link MeterConfig.Builder}. */
    public static final class Builder {
        private final MeterConfig.Builder config = MeterConfig.builder();

        private Builder() {}

        /** Daemon socket; {@code null} auto-detects. */
        public Builder socketPath(Path path) {
            config.socketPath(path);
            return this;
        }

        public Builder socketPath(String path) {
            config.socketPath(path);
            return this;
        }

        /** Periodic interval (whole milliseconds, default 10 ms); zero selects milestone-only capture. */
        public Builder interval(Duration interval) {
            config.interval(interval);
            return this;
        }

        public Builder milestoneOnly() {
            config.milestoneOnly();
            return this;
        }

        public Builder sourceIds(long... ids) {
            config.sourceIds(ids);
            return this;
        }

        public Builder sourceIds(Collection<Long> ids) {
            config.sourceIds(ids);
            return this;
        }

        public Builder firstSampleTimeout(Duration timeout) {
            config.firstSampleTimeout(timeout);
            return this;
        }

        public EnergyMeter build() {
            return new EnergyMeter(config.build());
        }
    }
}
