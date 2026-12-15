package io.github.chakibbelgaid.wattch;

import java.io.IOException;
import java.net.StandardProtocolFamily;
import java.net.UnixDomainSocketAddress;
import java.nio.channels.SelectionKey;
import java.nio.channels.Selector;
import java.nio.channels.SocketChannel;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.locks.Condition;
import java.util.concurrent.locks.ReentrantLock;
import java.util.function.Predicate;
import java.util.stream.Collectors;

/**
 * One connection to a Wattch daemon over a Unix socket (protocol v0.4).
 *
 * <p>A single named daemon reader thread owns the socket for the life of the
 * connection. It validates every frame against the protocol's stream
 * invariants, delivers raw and event batches to the capture's
 * {@link CaptureListener}, and hands acknowledgements to the waiting control
 * call. Control calls wait at most {@link #CONTROL_TIMEOUT} (StopCapture:
 * {@link #STOP_GRACE}); on a timeout the connection is closed rather than
 * left in an unknown state. Any protocol violation, daemon error during a
 * capture, or listener exception is fatal for the connection. A daemon
 * error answering StartCapture is not: the connection stays usable.
 *
 * <pre>{@code
 * try (WattchClient client = WattchClient.connect(Path.of("/tmp/wattch-testd.sock"))) {
 *     client.sources().forEach(s -> System.out.println(s.sourcePath()));
 *     List<RawSampleBatch> batches = client.capture(Duration.ofSeconds(1), CaptureOptions.everyMillis(50));
 * }
 * }</pre>
 */
public final class WattchClient implements AutoCloseable {
    /** Live protocol version; the daemon must share its major.minor. */
    public static final String PROTOCOL_VERSION = "0.4.0";
    /** Version sent in HelloRequest.client_version. */
    public static final String CLIENT_VERSION = "0.6.0";
    public static final String DEFAULT_CLIENT_NAME = "jwattch";
    /** Root-owned runtime socket, the highest-priority discovery candidate. */
    public static final Path RUN_WATTCH_SOCKET = Path.of("/run/wattch/wattch-powerd.sock");
    public static final Duration CONTROL_TIMEOUT = Duration.ofSeconds(5);
    public static final Duration STOP_GRACE = Duration.ofSeconds(5);

    static final int MAX_RUN_ID_BYTES = 256;
    static final int CAPTURE_BATCH_SLACK = 64;
    private static final long U32_MAX = 0xFFFF_FFFFL;

    private final Path socketPath;
    private final SocketChannel channel;
    private final Duration controlTimeout;
    private final Thread reader;
    /** Serializes control requests: one write-and-wait at a time. */
    private final ReentrantLock controlLock = new ReentrantLock();
    /** Guards all connection and capture state below. */
    private final ReentrantLock lock = new ReentrantLock();
    private final Condition changed = lock.newCondition();

    private volatile HelloResponse hello;
    private boolean closed;
    private Throwable failure;
    private PendingStart pendingStart;
    private StartCaptureAck startAck;
    private ErrorMessage startRejection;
    private StopCaptureAck stopAck;
    private final Map<String, RecordEventAck> eventAcks = new HashMap<>();

    private String activeRunId;
    private Set<Long> acceptedSourceIds = Set.of();
    private List<SourceDescriptor> dynamicSources = List.of();
    private CaptureListener listener;
    private Long lastBatchSequenceNo;
    private Long lastEventBatchSequenceNo;
    private Long lastEventMonotonicNs;
    private final Map<Long, long[]> samplePositions = new HashMap<>();
    private final Map<String, Event> eventsById = new HashMap<>();
    private long batchesSeen;
    private long samplesSeen;

    private record PendingStart(
            String runId, Set<Long> acceptedExpected, Set<Long> advertised, CaptureListener listener) {}

    private WattchClient(Path socketPath, SocketChannel channel, Duration controlTimeout) {
        this.socketPath = socketPath;
        this.channel = channel;
        this.controlTimeout = controlTimeout;
        this.reader = new Thread(this::readLoop, "jwattch-reader[" + socketPath + "]");
        this.reader.setDaemon(true);
    }

    // -- socket discovery --------------------------------------------------------

    /**
     * Candidate wattch-powerd socket paths, in priority order:
     * {@code /run/wattch/wattch-powerd.sock}, then
     * {@code $XDG_RUNTIME_DIR/wattch/wattch-powerd.sock} when that variable is set.
     * Predictable paths in attacker-writable {@code /tmp} are never probed.
     */
    public static List<Path> defaultSocketCandidates() {
        return defaultSocketCandidates(System.getenv("XDG_RUNTIME_DIR"));
    }

    static List<Path> defaultSocketCandidates(String xdgRuntimeDir) {
        List<Path> candidates = new ArrayList<>();
        candidates.add(RUN_WATTCH_SOCKET);
        if (xdgRuntimeDir != null && !xdgRuntimeDir.isEmpty()) {
            candidates.add(Path.of(xdgRuntimeDir, "wattch", "wattch-powerd.sock"));
        }
        return List.copyOf(candidates);
    }

    /** The first existing candidate, or the highest-priority one when none exists. */
    public static Path defaultSocketPath() {
        return firstExisting(defaultSocketCandidates(), Files::exists);
    }

    static Path firstExisting(List<Path> candidates, Predicate<Path> exists) {
        for (Path candidate : candidates) {
            if (exists.test(candidate)) {
                return candidate;
            }
        }
        return candidates.get(0);
    }

    // -- connect -----------------------------------------------------------------

    /** Connects to the auto-detected daemon socket and performs the Hello handshake. */
    public static WattchClient connect() {
        return connect(null, DEFAULT_CLIENT_NAME);
    }

    /** Connects to {@code socketPath} ({@code null} auto-detects) and performs the Hello handshake. */
    public static WattchClient connect(Path socketPath) {
        return connect(socketPath, DEFAULT_CLIENT_NAME);
    }

    /**
     * Connects and performs the Hello handshake.
     *
     * @param socketPath daemon socket, or {@code null} to auto-detect
     * @param clientName sent as HelloRequest.client_name
     * @throws WattchConnectionException if the socket cannot be reached or the daemon is silent
     * @throws WattchProtocolException if the daemon's HelloResponse is invalid or incompatible
     * @throws WattchDaemonException if the daemon rejects the handshake
     */
    public static WattchClient connect(Path socketPath, String clientName) {
        return connect(socketPath, clientName, CONTROL_TIMEOUT);
    }

    static WattchClient connect(Path socketPath, String clientName, Duration controlTimeout) {
        Objects.requireNonNull(clientName, "clientName");
        Objects.requireNonNull(controlTimeout, "controlTimeout");
        List<Path> candidates = null;
        Path path = socketPath;
        if (path == null) {
            // Remember the candidates so a failure reports every path probed.
            candidates = defaultSocketCandidates();
            path = firstExisting(candidates, Files::exists);
        }
        SocketChannel channel = openChannel(path, candidates, controlTimeout);
        WattchClient client = new WattchClient(path, channel, controlTimeout);
        try {
            client.handshake(clientName);
        } catch (RuntimeException | Error e) {
            client.close();
            throw e;
        }
        return client;
    }

    private static SocketChannel openChannel(Path path, List<Path> candidates, Duration timeout) {
        String detail = "failed to connect to wattch daemon at " + path;
        if (candidates != null) {
            detail += " (auto-detected; tried "
                    + candidates.stream().map(Path::toString).collect(Collectors.joining(", "))
                    + ")";
        }
        SocketChannel channel = null;
        try {
            channel = SocketChannel.open(StandardProtocolFamily.UNIX);
            channel.configureBlocking(false);
            if (!channel.connect(UnixDomainSocketAddress.of(path))) {
                try (Selector selector = Selector.open()) {
                    channel.register(selector, SelectionKey.OP_CONNECT);
                    if (selector.select(Math.max(1, timeout.toMillis())) == 0 || !channel.finishConnect()) {
                        throw new IOException("connect timed out after " + timeout.toMillis() + " ms");
                    }
                }
            }
            channel.configureBlocking(true);
            return channel;
        } catch (IOException | RuntimeException e) {
            if (channel != null) {
                try {
                    channel.close();
                } catch (IOException ignored) {
                    // already failing
                }
            }
            String reason = e.getMessage() != null ? e.getMessage() : e.toString();
            throw new WattchConnectionException(detail + ": " + reason, e);
        }
    }

    private void handshake(String clientName) {
        reader.start();
        controlLock.lock();
        try {
            write(FrameKind.HELLO_REQUEST, Messages.encodeHelloRequest(clientName, CLIENT_VERSION));
            long deadline = deadlineAfter(controlTimeout);
            lock.lock();
            try {
                while (hello == null) {
                    if (!awaitChangeLocked(deadline, "HelloResponse")) {
                        throw abortLocked(new WattchConnectionException(
                                "daemon did not answer the Hello handshake within "
                                        + controlTimeout.toMillis() + " ms"));
                    }
                }
            } finally {
                lock.unlock();
            }
        } finally {
            controlLock.unlock();
        }
    }

    // -- introspection -----------------------------------------------------------

    public Path socketPath() {
        return socketPath;
    }

    public HelloResponse hello() {
        return hello;
    }

    /** Static HelloResponse sources, plus the active capture's dynamic sources. */
    public List<SourceDescriptor> sources() {
        lock.lock();
        try {
            List<SourceDescriptor> all = new ArrayList<>(hello.sources());
            all.addAll(dynamicSources);
            return List.copyOf(all);
        } finally {
            lock.unlock();
        }
    }

    public Optional<SourceDescriptor> sourceById(long sourceId) {
        return sources().stream().filter(s -> s.localSourceId() == sourceId).findFirst();
    }

    public String nodeId() {
        return hello.nodeId();
    }

    public String protocolVersion() {
        return hello.protocolVersion();
    }

    public String clockInstanceId() {
        return hello.clockInstanceId();
    }

    /** False once closed by the caller or by a fatal connection failure. */
    public boolean isOpen() {
        lock.lock();
        try {
            return !closed;
        } finally {
            lock.unlock();
        }
    }

    // -- capture -----------------------------------------------------------------

    /**
     * Starts a capture whose validated batches go to {@code listener}.
     *
     * <p>{@code options.intervalMs() == 0} selects milestone-only capture and
     * always requests event reads. Check {@link StartCaptureAck#eventReads()}:
     * a daemon may decline event reads, and that is not an error.
     *
     * @throws WattchDaemonException if the daemon rejects the request (the connection stays usable)
     */
    public StartCaptureAck startCapture(String runId, CaptureOptions options, CaptureListener listener) {
        Objects.requireNonNull(options, "options");
        Objects.requireNonNull(listener, "listener");
        validateRunId(runId);
        List<Long> requested = options.sourceIds();
        controlLock.lock();
        try {
            lock.lock();
            try {
                throwIfUnusableLocked();
                if (activeRunId != null) {
                    throw new WattchProtocolException("a capture is already active on this connection");
                }
                if (options.intervalMs() < 0) {
                    throw new WattchProtocolException("interval_ms must be an unsigned 64-bit integer");
                }
                for (long sourceId : requested) {
                    if (sourceId < 0 || sourceId > U32_MAX) {
                        throw new WattchProtocolException("source_id must be an unsigned 32-bit integer");
                    }
                }
                if (new HashSet<>(requested).size() != requested.size()) {
                    throw new WattchProtocolException("source_ids must not contain duplicates");
                }
                Set<Long> advertised = hello.sources().stream()
                        .map(SourceDescriptor::localSourceId)
                        .collect(Collectors.toUnmodifiableSet());
                Set<Long> acceptedExpected = requested.isEmpty() ? advertised : Set.copyOf(requested);
                Set<Long> unknown = new TreeSet<>(acceptedExpected);
                unknown.removeAll(advertised);
                if (!unknown.isEmpty()) {
                    throw new WattchProtocolException("unknown source ids requested: " + unknown);
                }
                pendingStart = new PendingStart(runId, acceptedExpected, advertised, listener);
                startAck = null;
                startRejection = null;
                stopAck = null;
            } finally {
                lock.unlock();
            }
            boolean eventReads = options.eventReads() || options.intervalMs() == 0;
            write(FrameKind.START_CAPTURE, Messages.encodeStartCapture(
                    runId, options.intervalMs(), requested, eventReads, options.cgroupPath().orElse(null)));
            long deadline = deadlineAfter(controlTimeout);
            lock.lock();
            try {
                while (startAck == null && startRejection == null) {
                    if (!awaitChangeLocked(deadline, "StartCaptureAck")) {
                        throw abortLocked(new WattchConnectionException(
                                "daemon did not acknowledge StartCapture within "
                                        + controlTimeout.toMillis() + " ms"));
                    }
                }
                if (startRejection != null) {
                    ErrorMessage error = startRejection;
                    startRejection = null;
                    throw new WattchDaemonException(error.code(), error.message());
                }
                StartCaptureAck ack = startAck;
                startAck = null;
                return ack;
            } finally {
                lock.unlock();
            }
        } finally {
            controlLock.unlock();
        }
    }

    /**
     * Asks the daemon to stamp one marker in its monotonic clock.
     *
     * <p>The daemon emits the authoritative singleton EventBatch (delivered to
     * the listener) before this acknowledgement. With event reads granted, the
     * event's read batch is delivered to the listener before this returns.
     */
    public RecordEventAck recordEvent(String runId, String eventId, String kind, Map<String, String> labels) {
        Map<String, String> requestedLabels = labels == null ? Map.of() : labels;
        validateRecordEvent(runId, eventId, kind, requestedLabels);
        RecordEventAck ack;
        controlLock.lock();
        try {
            lock.lock();
            try {
                throwIfUnusableLocked();
                if (!runId.equals(activeRunId)) {
                    throw new WattchProtocolException("cannot record event for run " + quote(runId)
                            + "; active run is " + quote(activeRunId));
                }
            } finally {
                lock.unlock();
            }
            write(FrameKind.RECORD_EVENT, Messages.encodeRecordEvent(runId, eventId, kind, requestedLabels));
            long deadline = deadlineAfter(controlTimeout);
            lock.lock();
            try {
                while (!eventAcks.containsKey(eventId)) {
                    if (!awaitChangeLocked(deadline, "RecordEventAck")) {
                        throw abortLocked(new WattchProtocolException(
                                "daemon did not acknowledge event " + quote(eventId) + " before the deadline"));
                    }
                }
                ack = eventAcks.remove(eventId);
            } finally {
                lock.unlock();
            }
        } finally {
            controlLock.unlock();
        }
        Event event = ack.event();
        if (!event.runId().equals(runId)
                || !event.eventId().equals(eventId)
                || !event.kind().equals(kind)
                || !event.labels().equals(requestedLabels)) {
            throw new WattchProtocolException("RecordEventAck does not match the requested event fields");
        }
        return ack;
    }

    /**
     * Requests stop and waits (at most {@link #STOP_GRACE}) for the ack; every
     * in-flight batch is delivered to the listener before this returns.
     */
    public StopCaptureAck stopCapture(String runId) {
        Objects.requireNonNull(runId, "runId");
        controlLock.lock();
        try {
            lock.lock();
            try {
                throwIfUnusableLocked();
                if (activeRunId == null && stopAck != null && stopAck.runId().equals(runId)) {
                    // The daemon already ended this capture on its own.
                    StopCaptureAck ack = stopAck;
                    stopAck = null;
                    return ack;
                }
                if (!runId.equals(activeRunId)) {
                    throw new WattchProtocolException("cannot stop run " + quote(runId)
                            + "; active run is " + quote(activeRunId));
                }
                stopAck = null;
            } finally {
                lock.unlock();
            }
            write(FrameKind.STOP_CAPTURE, Messages.encodeStopCapture(runId));
            long deadline = deadlineAfter(STOP_GRACE);
            lock.lock();
            try {
                while (stopAck == null) {
                    if (!awaitChangeLocked(deadline, "StopCaptureAck")) {
                        throw abortLocked(new WattchProtocolException(
                                "daemon did not acknowledge StopCapture before the deadline"));
                    }
                }
                StopCaptureAck ack = stopAck;
                stopAck = null;
                return ack;
            } finally {
                lock.unlock();
            }
        } finally {
            controlLock.unlock();
        }
    }

    /** Captures every source at 50 ms for roughly {@code duration} and returns all batches. */
    public List<RawSampleBatch> capture(Duration duration) {
        return capture(duration, CaptureOptions.defaults());
    }

    /**
     * Captures for roughly {@code duration} and returns every batch, including
     * the ones drained after the stop request.
     *
     * @throws IllegalArgumentException if {@code duration} is negative or the interval is not positive
     */
    public List<RawSampleBatch> capture(Duration duration, CaptureOptions options) {
        Objects.requireNonNull(duration, "duration");
        Objects.requireNonNull(options, "options");
        if (duration.isNegative()) {
            throw new IllegalArgumentException("duration must be non-negative");
        }
        if (options.intervalMs() <= 0) {
            throw new IllegalArgumentException("interval_ms must be positive");
        }
        String runId = "jwattch-" + epochNanos();
        long expectedBatches = Math.max(1, (duration.toMillis() + options.intervalMs() - 1) / options.intervalMs());
        long maxBatches = expectedBatches + CAPTURE_BATCH_SLACK;
        long hardLimit = maxBatches + CAPTURE_BATCH_SLACK;
        List<RawSampleBatch> batches = new ArrayList<>();
        AtomicBoolean enough = new AtomicBoolean();
        startCapture(runId, options, CaptureListener.ofRawBatches(batch -> {
            batches.add(batch);
            if (batches.size() >= maxBatches && !enough.getAndSet(true)) {
                lock.lock();
                try {
                    changed.signalAll();
                } finally {
                    lock.unlock();
                }
            }
            if (batches.size() > hardLimit) {
                throw new WattchProtocolException("daemon exceeded capture batch limit " + hardLimit);
            }
        }));
        // Wait on the connection's own condition, not a private latch: a reader
        // failure or close() signals it too, and ends the capture at once.
        long deadline = System.nanoTime() + duration.toNanos();
        boolean interrupted = false;
        lock.lock();
        try {
            while (!enough.get()) {
                throwIfUnusableLocked();
                long remaining = deadline - System.nanoTime();
                if (remaining <= 0) {
                    break;
                }
                try {
                    changed.awaitNanos(remaining);
                } catch (InterruptedException e) {
                    interrupted = true;
                    break;
                }
            }
        } finally {
            lock.unlock();
        }
        try {
            stopCapture(runId);
        } finally {
            if (interrupted) {
                Thread.currentThread().interrupt();
            }
        }
        if (interrupted) {
            throw new WattchException("interrupted during capture " + quote(runId));
        }
        // stopCapture's handoff under the lock orders every listener call before this read.
        lock.lock();
        try {
            return List.copyOf(batches);
        } finally {
            lock.unlock();
        }
    }

    // -- lifecycle -----------------------------------------------------------------

    /** Closes the socket and stops the reader thread. Idempotent. */
    @Override
    public void close() {
        lock.lock();
        try {
            closed = true;
            changed.signalAll();
        } finally {
            lock.unlock();
        }
        closeChannelQuietly();
        if (Thread.currentThread() != reader) {
            try {
                reader.join(controlTimeout.toMillis());
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }
        lock.lock();
        try {
            clearCaptureLocked();
        } finally {
            lock.unlock();
        }
    }

    // -- reader thread -------------------------------------------------------------

    private void readLoop() {
        try {
            while (true) {
                Frames.Frame frame = Frames.read(channel);
                dispatch(frame.kind(), Messages.decode(frame.kind(), frame.payload()));
            }
        } catch (Throwable error) {
            lock.lock();
            try {
                if (!closed) {
                    failure = error;
                    closed = true;
                }
                changed.signalAll();
            } finally {
                lock.unlock();
            }
            closeChannelQuietly();
        }
    }

    private void dispatch(FrameKind kind, Object message) {
        CaptureListener target;
        lock.lock();
        try {
            if (message instanceof ErrorMessage) {
                ErrorMessage error = (ErrorMessage) message;
                if (pendingStart != null && activeRunId == null) {
                    // StartCapture was rejected; the session stays alive.
                    pendingStart = null;
                    startRejection = error;
                    changed.signalAll();
                    return;
                }
                throw new WattchDaemonException(error.code(), error.message());
            }
            if (hello == null) {
                if (!(message instanceof HelloResponse)) {
                    throw new WattchProtocolException("unexpected " + kind + ", expected HelloResponse");
                }
                validateHello((HelloResponse) message);
                hello = (HelloResponse) message;
                changed.signalAll();
                return;
            }
            if (pendingStart != null && activeRunId == null) {
                if (!(message instanceof StartCaptureAck)) {
                    throw new WattchProtocolException("unexpected " + kind + ", expected StartCaptureAck");
                }
                activateCaptureLocked((StartCaptureAck) message);
                changed.signalAll();
                return;
            }
            if (message instanceof RawSampleBatch) {
                validateBatchLocked((RawSampleBatch) message);
            } else if (message instanceof EventBatch) {
                validateEventBatchLocked((EventBatch) message);
            } else if (message instanceof RecordEventAck) {
                RecordEventAck ack = (RecordEventAck) message;
                validateEventAckLocked(ack);
                eventAcks.put(ack.event().eventId(), ack);
                changed.signalAll();
                return;
            } else if (message instanceof StopCaptureAck) {
                StopCaptureAck ack = (StopCaptureAck) message;
                validateStopAckLocked(ack);
                clearCaptureLocked();
                stopAck = ack;
                changed.signalAll();
                return;
            } else {
                throw new WattchProtocolException("unexpected " + kind
                        + (activeRunId == null ? " outside a capture" : " during capture"));
            }
            target = listener;
        } finally {
            lock.unlock();
        }
        // Listeners run outside the lock, in stream order, on this thread.
        try {
            if (message instanceof RawSampleBatch) {
                target.onRawBatch((RawSampleBatch) message);
            } else {
                target.onEventBatch((EventBatch) message);
            }
        } catch (RuntimeException | Error e) {
            throw new WattchException("capture listener failed: " + e, e);
        }
    }

    // -- stream validation (ported from pywattch client.py) --------------------------

    static boolean compatibleProtocolVersion(String daemonVersion) {
        String[] daemon = daemonVersion.split("\\.", -1);
        String[] client = PROTOCOL_VERSION.split("\\.", -1);
        return daemon.length >= 2 && daemon[0].equals(client[0]) && daemon[1].equals(client[1]);
    }

    static void validateHello(HelloResponse hello) {
        if (!compatibleProtocolVersion(hello.protocolVersion())) {
            throw new WattchProtocolException("daemon protocol " + quote(hello.protocolVersion())
                    + " is not compatible with client protocol " + quote(PROTOCOL_VERSION));
        }
        if (ProtocolText.isBlank(hello.nodeId())) {
            throw new WattchProtocolException("HelloResponse node_id must not be empty");
        }
        if (ProtocolText.isBlank(hello.clockInstanceId())) {
            throw new WattchProtocolException("HelloResponse clock_instance_id must not be empty in protocol v0.2");
        }
        Set<Long> ids = new HashSet<>();
        Set<String> uids = new HashSet<>();
        for (SourceDescriptor source : hello.sources()) {
            Map<String, String> requiredText = new LinkedHashMap<>();
            requiredText.put("source_uid", source.sourceUid());
            requiredText.put("node_id", source.nodeId());
            requiredText.put("backend", source.backend());
            requiredText.put("kind", source.kind());
            requiredText.put("unit", source.unit());
            requiredText.put("temporality", source.temporality());
            requiredText.put("evidence_class", source.evidenceClass());
            requiredText.put("source_path", source.sourcePath());
            requiredText.put("clock_domain", source.clockDomain());
            requiredText.put("sampling_mode", source.samplingMode());
            for (Map.Entry<String, String> field : requiredText.entrySet()) {
                if (ProtocolText.isBlank(field.getValue())) {
                    throw new WattchProtocolException(
                            "source descriptor field " + field.getKey() + " must be a non-empty string");
                }
            }
            if (!ids.add(source.localSourceId())) {
                throw new WattchProtocolException("duplicate local source id " + source.localSourceId());
            }
            if (!uids.add(source.sourceUid())) {
                throw new WattchProtocolException("duplicate source uid " + quote(source.sourceUid()));
            }
            if (!source.nodeId().equals(hello.nodeId())) {
                throw new WattchProtocolException("source " + quote(source.sourceUid()) + " belongs to node "
                        + quote(source.nodeId()) + ", not " + quote(hello.nodeId()));
            }
        }
    }

    static void validateRunId(String runId) {
        if (runId == null) {
            throw new WattchProtocolException("run_id must be a string");
        }
        if (ProtocolText.isBlank(runId)) {
            throw new WattchProtocolException("run_id must not be empty");
        }
        if (ProtocolText.utf8Length(runId, "run_id") > MAX_RUN_ID_BYTES) {
            throw new WattchProtocolException("run_id exceeds 256 UTF-8 bytes");
        }
        if (ProtocolText.containsControl(runId)) {
            throw new WattchProtocolException("run_id must not contain control characters");
        }
    }

    static void validateRecordEvent(String runId, String eventId, String kind, Map<String, String> labels) {
        validateRunId(runId);
        validateEventText(eventId, "event_id", 256);
        validateEventText(kind, "event kind", 256);
        if (labels == null) {
            return;
        }
        if (labels.size() > 64) {
            throw new WattchProtocolException("event labels exceed 64 entries");
        }
        for (Map.Entry<String, String> label : labels.entrySet()) {
            validateEventText(label.getKey(), "event label key", 128);
            String value = label.getValue();
            if (value == null) {
                throw new WattchProtocolException("event label values must be strings");
            }
            if (ProtocolText.utf8Length(value, "event label value") > 1024) {
                throw new WattchProtocolException("event label value exceeds 1024 UTF-8 bytes");
            }
            if (ProtocolText.containsControl(value)) {
                throw new WattchProtocolException("event label value must not contain control characters");
            }
        }
    }

    private static void validateEventText(String value, String field, int limit) {
        if (value == null || ProtocolText.isBlank(value)) {
            throw new WattchProtocolException(field + " must not be empty");
        }
        if (ProtocolText.utf8Length(value, field) > limit) {
            throw new WattchProtocolException(field + " exceeds " + limit + " UTF-8 bytes");
        }
        if (ProtocolText.containsControl(value)) {
            throw new WattchProtocolException(field + " must not contain control characters");
        }
    }

    private void activateCaptureLocked(StartCaptureAck ack) {
        PendingStart pending = pendingStart;
        List<Long> dynamicIds = ack.dynamicSources().stream()
                .map(SourceDescriptor::localSourceId)
                .collect(Collectors.toList());
        if (new HashSet<>(dynamicIds).size() != dynamicIds.size()) {
            throw new WattchProtocolException("StartCaptureAck dynamic_sources has duplicate ids");
        }
        if (dynamicIds.stream().anyMatch(pending.advertised()::contains)) {
            throw new WattchProtocolException("StartCaptureAck dynamic_sources overlaps static HelloResponse sources");
        }
        if (!ack.runId().equals(pending.runId())) {
            throw new WattchProtocolException("StartCaptureAck run_id " + quote(ack.runId())
                    + " does not match " + quote(pending.runId()));
        }
        Set<Long> accepted = new HashSet<>(ack.acceptedSourceIds());
        Set<Long> expectedWithDynamic = new HashSet<>(pending.acceptedExpected());
        expectedWithDynamic.addAll(dynamicIds);
        if (accepted.size() != ack.acceptedSourceIds().size() || !accepted.equals(expectedWithDynamic)) {
            throw new WattchProtocolException(
                    "StartCaptureAck accepted_source_ids do not match the requested source set");
        }
        clearCaptureLocked();
        activeRunId = pending.runId();
        acceptedSourceIds = Set.copyOf(accepted);
        dynamicSources = ack.dynamicSources();
        listener = pending.listener();
        pendingStart = null;
        startAck = ack;
    }

    private void validateBatchLocked(RawSampleBatch batch) {
        if (activeRunId == null) {
            throw new WattchProtocolException("RawSampleBatch arrived without an active capture");
        }
        if (!batch.runId().equals(activeRunId)) {
            throw new WattchProtocolException("batch run_id " + quote(batch.runId())
                    + " does not match " + quote(activeRunId));
        }
        if (!batch.nodeId().equals(hello.nodeId())) {
            throw new WattchProtocolException("batch node_id " + quote(batch.nodeId())
                    + " does not match " + quote(hello.nodeId()));
        }
        if (lastBatchSequenceNo != null && batch.batchSequenceNo() <= lastBatchSequenceNo) {
            throw new WattchProtocolException("batch sequence replay or reordering detected");
        }
        if (batch.samples().size() > acceptedSourceIds.size()) {
            throw new WattchProtocolException("batch contains more samples than accepted sources");
        }
        Set<Long> seen = new HashSet<>();
        for (RawSample sample : batch.samples()) {
            if (!acceptedSourceIds.contains(sample.sourceId())) {
                throw new WattchProtocolException("sample references unaccepted source id " + sample.sourceId());
            }
            if (!seen.add(sample.sourceId())) {
                throw new WattchProtocolException("batch repeats source id " + sample.sourceId());
            }
            long[] previous = samplePositions.get(sample.sourceId());
            if (previous != null) {
                if (sample.sequenceNo() <= previous[0]) {
                    throw new WattchProtocolException(
                            "source " + sample.sourceId() + " sequence replay or reordering detected");
                }
                if (sample.monotonicNs() < previous[1]) {
                    throw new WattchProtocolException(
                            "source " + sample.sourceId() + " monotonic timestamp regressed");
                }
            }
        }
        for (RawSample sample : batch.samples()) {
            samplePositions.put(sample.sourceId(), new long[] {sample.sequenceNo(), sample.monotonicNs()});
        }
        lastBatchSequenceNo = batch.batchSequenceNo();
        batchesSeen++;
        samplesSeen += batch.samples().size();
    }

    private void validateEventBatchLocked(EventBatch batch) {
        if (activeRunId == null) {
            throw new WattchProtocolException("EventBatch arrived without an active capture");
        }
        if (!batch.runId().equals(activeRunId)) {
            throw new WattchProtocolException("event batch run_id " + quote(batch.runId())
                    + " does not match " + quote(activeRunId));
        }
        if (!batch.nodeId().equals(hello.nodeId())) {
            throw new WattchProtocolException("event batch node_id " + quote(batch.nodeId())
                    + " does not match " + quote(hello.nodeId()));
        }
        if (lastEventBatchSequenceNo != null && batch.batchSequenceNo() <= lastEventBatchSequenceNo) {
            throw new WattchProtocolException("event batch sequence replay or reordering detected");
        }
        List<Event> staged = new ArrayList<>();
        Set<String> seenInBatch = new HashSet<>();
        Long lastMonotonicNs = lastEventMonotonicNs;
        for (Event event : batch.events()) {
            validateRecordEvent(event.runId(), event.eventId(), event.kind(), event.labels());
            if (!event.runId().equals(batch.runId()) || !event.nodeId().equals(batch.nodeId())) {
                throw new WattchProtocolException("event identity does not match its EventBatch envelope");
            }
            if (event.read().isPresent()) {
                EventRead read = event.read().get();
                if (!(event.monotonicNs() <= read.readStartNs() && read.readStartNs() <= read.readEndNs())) {
                    throw new WattchProtocolException("event read stamps out of order: expected "
                            + "monotonic_ns <= read_start_ns <= read_end_ns");
                }
            }
            if (eventsById.containsKey(event.eventId()) || seenInBatch.contains(event.eventId())) {
                throw new WattchProtocolException(
                        "duplicate event_id " + quote(event.eventId()) + " in capture stream");
            }
            if (lastMonotonicNs != null && event.monotonicNs() < lastMonotonicNs) {
                throw new WattchProtocolException("event monotonic timestamp regressed");
            }
            seenInBatch.add(event.eventId());
            staged.add(event);
            lastMonotonicNs = event.monotonicNs();
        }
        lastEventBatchSequenceNo = batch.batchSequenceNo();
        lastEventMonotonicNs = lastMonotonicNs;
        for (Event event : staged) {
            eventsById.put(event.eventId(), event);
        }
    }

    private void validateEventAckLocked(RecordEventAck ack) {
        Event authoritative = eventsById.get(ack.event().eventId());
        if (authoritative == null) {
            throw new WattchProtocolException("RecordEventAck arrived before its authoritative EventBatch");
        }
        if (!ack.event().equals(authoritative)) {
            throw new WattchProtocolException("RecordEventAck event does not match its authoritative EventBatch");
        }
    }

    private void validateStopAckLocked(StopCaptureAck ack) {
        if (!ack.runId().equals(activeRunId)) {
            throw new WattchProtocolException("StopCaptureAck run_id " + quote(ack.runId())
                    + " does not match " + quote(activeRunId));
        }
        if (ack.batchesSent() != batchesSeen || ack.samplesSent() != samplesSeen) {
            throw new WattchProtocolException(
                    "StopCaptureAck counts do not match the batches observed by the client");
        }
    }

    private void clearCaptureLocked() {
        activeRunId = null;
        acceptedSourceIds = Set.of();
        dynamicSources = List.of();
        listener = null;
        lastBatchSequenceNo = null;
        lastEventBatchSequenceNo = null;
        lastEventMonotonicNs = null;
        samplePositions.clear();
        eventsById.clear();
        eventAcks.clear();
        batchesSeen = 0;
        samplesSeen = 0;
    }

    // -- internals -------------------------------------------------------------------

    private void write(FrameKind kind, byte[] payload) {
        try {
            Frames.write(channel, kind, payload);
        } catch (WattchConnectionException e) {
            lock.lock();
            try {
                throwIfUnusableLocked();
                throw abortLocked(e);
            } finally {
                lock.unlock();
            }
        }
    }

    /**
     * Waits for a state change; false when the deadline passed. Throws if the
     * connection died. Callers re-check their own condition before calling
     * again, so a result that arrived before a later failure is still returned.
     */
    private boolean awaitChangeLocked(long deadlineNanos, String awaited) {
        throwIfUnusableLocked();
        long remaining = deadlineNanos - System.nanoTime();
        if (remaining <= 0) {
            return false;
        }
        try {
            changed.awaitNanos(remaining);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new WattchException("interrupted while waiting for " + awaited, e);
        }
        return true;
    }

    private void throwIfUnusableLocked() {
        if (failure != null) {
            throw relay(failure);
        }
        if (closed) {
            throw new WattchConnectionException("connection to " + socketPath + " is closed");
        }
    }

    /** Marks the connection failed with {@code error}, closes the socket, and returns the error. */
    private WattchException abortLocked(WattchException error) {
        if (failure == null && !closed) {
            failure = error;
        }
        closed = true;
        changed.signalAll();
        closeChannelQuietly();
        return error;
    }

    /** A fresh exception of the same type for a caller thread, keeping the reader's as cause. */
    private static WattchException relay(Throwable error) {
        if (error instanceof WattchDaemonException) {
            WattchDaemonException daemon = (WattchDaemonException) error;
            return new WattchDaemonException(daemon.code(), daemon.daemonMessage(), daemon);
        }
        if (error instanceof WattchProtocolException) {
            return new WattchProtocolException(error.getMessage(), error);
        }
        if (error instanceof WattchConnectionException) {
            return new WattchConnectionException(error.getMessage(), error);
        }
        if (error instanceof WattchException) {
            return new WattchException(error.getMessage(), error);
        }
        return new WattchException("connection reader failed: " + error, error);
    }

    private void closeChannelQuietly() {
        try {
            channel.close();
        } catch (IOException ignored) {
            // closing is best effort
        }
    }

    private static long deadlineAfter(Duration timeout) {
        return System.nanoTime() + timeout.toNanos();
    }

    static long epochNanos() {
        Instant now = Instant.now();
        return now.getEpochSecond() * 1_000_000_000L + now.getNano();
    }

    private static String quote(String value) {
        return value == null ? "null" : "'" + value + "'";
    }
}
