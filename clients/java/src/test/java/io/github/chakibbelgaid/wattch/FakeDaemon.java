package io.github.chakibbelgaid.wattch;

import java.io.IOException;
import java.net.StandardProtocolFamily;
import java.net.UnixDomainSocketAddress;
import java.nio.channels.ServerSocketChannel;
import java.nio.channels.SocketChannel;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.function.IntFunction;
import java.util.function.Supplier;

/**
 * A minimal protocol v0.4 daemon for deterministic client tests, after
 * pywattch's {@code conftest.FakeDaemon}: periodic and milestone-only
 * captures, events with reads, and a few scripted misbehaviours.
 */
final class FakeDaemon implements AutoCloseable {

    enum Behavior {
        NORMAL,
        /** Accepts the connection, never answers Hello. */
        SILENT,
        /** Answers Hello with an Error frame. */
        HELLO_ERROR,
        /** Rejects the first StartCapture with an Error, then behaves. */
        REJECT_FIRST_START,
        /** Sends a batch for a source the client did not accept. */
        BAD_BATCH,
        /** Acknowledges StartCapture but never sends a batch. */
        NO_BATCHES
    }

    /** One sample a tick: source id, JSON value object, extra sample fields. */
    record Reading(long sourceId, Map<String, Object> value, Map<String, Object> extra) {
        static Reading i64(long sourceId, long value) {
            return new Reading(sourceId, Map.of("type", "i64", "value", value), Map.of());
        }

        static Reading f64(long sourceId, double value) {
            return new Reading(sourceId, Map.of("type", "f64", "value", value), Map.of());
        }

        Reading wrapCount(long count) {
            return new Reading(sourceId, value, Map.of("wrap_count", count));
        }
    }

    static Map<String, Object> descriptor(long id, String path, String kind, String unit, String temporality,
            String parentPath, Double maxValue, Map<String, String> labels) {
        Map<String, Object> d = new LinkedHashMap<>();
        d.put("local_source_id", id);
        d.put("source_uid", "fake://fake-node/" + path);
        d.put("node_id", "fake-node");
        d.put("backend", "fake");
        d.put("kind", kind);
        d.put("unit", unit);
        d.put("temporality", temporality);
        d.put("evidence_class", "RAW_HARDWARE_COUNTER");
        d.put("source_path", path);
        d.put("parent_source_uid", parentPath == null ? null : "fake://fake-node/" + parentPath);
        d.put("clock_domain", "monotonic");
        d.put("sampling_mode", "SYNTHETIC");
        d.put("nominal_period_ns", null);
        d.put("max_value", maxValue);
        d.put("resolution", null);
        d.put("labels", new LinkedHashMap<String, Object>(labels));
        return d;
    }

    static final Map<String, Object> PACKAGE = descriptor(1, "cpu/package/0/energy", "CPU_PACKAGE_ENERGY",
            "MICROJOULE", "CUMULATIVE", null, 1_000_000.0, Map.of());
    static final Map<String, Object> DRAM = descriptor(2, "cpu/package/0/dram/energy", "DRAM_ENERGY",
            "MICROJOULE", "CUMULATIVE", "cpu/package/0/energy", 1_000_000.0, Map.of());
    static final Map<String, Object> GPU_POWER = descriptor(3, "gpu/0/power", "GPU_POWER", "WATT", "INSTANT",
            null, null, Map.of());

    /** Package +1000 uJ/tick, DRAM +200 uJ/tick, GPU constant 10 W. */
    static List<Reading> defaultReadings(int tick) {
        return List.of(
                Reading.i64(1, 10_000 + 1_000L * tick),
                Reading.i64(2, 5_000 + 200L * tick),
                Reading.f64(3, 10.0));
    }

    private static final Frames.Frame DISCONNECTED = new Frames.Frame(FrameKind.ERROR, new byte[0]);

    final Path socketPath;
    private final Behavior behavior;
    private final List<Map<String, Object>> descriptors;
    private final IntFunction<List<Reading>> readings;
    private final ServerSocketChannel server;
    private final Thread acceptThread;
    private final List<SocketChannel> connections = Collections.synchronizedList(new ArrayList<>());
    private volatile boolean closed;
    private boolean startRejected;

    FakeDaemon() throws IOException {
        this(Behavior.NORMAL, List.of(PACKAGE, DRAM, GPU_POWER), FakeDaemon::defaultReadings);
    }

    FakeDaemon(Behavior behavior) throws IOException {
        this(behavior, List.of(PACKAGE, DRAM, GPU_POWER), FakeDaemon::defaultReadings);
    }

    FakeDaemon(Behavior behavior, List<Map<String, Object>> descriptors, IntFunction<List<Reading>> readings)
            throws IOException {
        this.behavior = behavior;
        this.descriptors = descriptors;
        this.readings = readings;
        this.socketPath = Path.of("/tmp", "jwattch-fake-" + ProcessHandle.current().pid() + "-"
                + UUID.randomUUID().toString().substring(0, 8) + ".sock");
        this.server = ServerSocketChannel.open(StandardProtocolFamily.UNIX);
        server.bind(UnixDomainSocketAddress.of(socketPath));
        this.acceptThread = new Thread(this::acceptLoop, "fake-daemon-accept");
        acceptThread.setDaemon(true);
        acceptThread.start();
    }

    @Override
    public void close() throws IOException {
        closed = true;
        server.close();
        synchronized (connections) {
            for (SocketChannel connection : connections) {
                connection.close();
            }
        }
        try {
            acceptThread.join(2000);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
        Files.deleteIfExists(socketPath);
    }

    private void acceptLoop() {
        while (!closed) {
            try {
                SocketChannel connection = server.accept();
                connections.add(connection);
                Thread handler = new Thread(() -> serve(connection), "fake-daemon-connection");
                handler.setDaemon(true);
                handler.start();
            } catch (IOException e) {
                return;
            }
        }
    }

    private static void send(SocketChannel connection, FrameKind kind, Object payload) {
        Frames.write(connection, kind, Json.writeUtf8(payload));
    }

    private static Map<String, Object> map(Object... keyValues) {
        Map<String, Object> result = new LinkedHashMap<>();
        for (int i = 0; i < keyValues.length; i += 2) {
            result.put((String) keyValues[i], keyValues[i + 1]);
        }
        return result;
    }

    @SuppressWarnings("unchecked")
    private void serve(SocketChannel connection) {
        try (connection) {
            Frames.read(connection); // HelloRequest
            if (behavior == Behavior.SILENT) {
                while (true) {
                    Frames.read(connection);
                }
            }
            if (behavior == Behavior.HELLO_ERROR) {
                send(connection, FrameKind.ERROR, map("code", 2L, "message", "unsupported protocol version"));
                return;
            }
            send(connection, FrameKind.HELLO_RESPONSE, map(
                    "daemon_name", "fake-daemon",
                    "daemon_version", "0.0.0",
                    "protocol_version", "0.4.0",
                    "node_id", "fake-node",
                    "clock_instance_id", "fake-clock-instance",
                    "sources", descriptors));

            BlockingQueue<Frames.Frame> control = new LinkedBlockingQueue<>();
            Thread controlReader = new Thread(() -> {
                try {
                    while (true) {
                        control.put(Frames.read(connection));
                    }
                } catch (RuntimeException | InterruptedException e) {
                    control.add(DISCONNECTED);
                }
            }, "fake-daemon-control");
            controlReader.setDaemon(true);
            controlReader.start();

            long startNs = System.nanoTime();
            int[] tick = {0};
            long[] batchSeq = {0};
            long eventBatchSeq = 0;
            while (true) {
                Frames.Frame frame = control.take();
                if (frame == DISCONNECTED) {
                    return;
                }
                if (frame.kind() != FrameKind.START_CAPTURE) {
                    send(connection, FrameKind.ERROR, map("code", 1L, "message", "unexpected " + frame.kind()));
                    continue;
                }
                Map<String, Object> request = (Map<String, Object>) Json.parse(frame.payload());
                if (behavior == Behavior.REJECT_FIRST_START && !startRejected) {
                    startRejected = true;
                    send(connection, FrameKind.ERROR, map("code", 7L, "message", "interval_ms below policy floor"));
                    continue;
                }
                String runId = (String) request.get("run_id");
                List<Object> requested = new ArrayList<>((List<Object>) request.get("source_ids"));
                if (requested.isEmpty()) {
                    for (Map<String, Object> d : descriptors) {
                        requested.add(d.get("local_source_id"));
                    }
                }
                long intervalMs = (Long) request.get("interval_ms");
                boolean milestone = intervalMs == 0;
                boolean eventReads = milestone || Boolean.TRUE.equals(request.get("event_reads"));
                Map<String, Object> ack = map("run_id", runId, "accepted_source_ids", requested);
                if (eventReads) {
                    ack.put("event_reads", true);
                }
                send(connection, FrameKind.START_CAPTURE_ACK, ack);
                if (behavior == Behavior.BAD_BATCH) {
                    send(connection, FrameKind.RAW_SAMPLE_BATCH, map("run_id", runId, "node_id", "fake-node",
                            "batch_sequence_no", 0L, "samples", List.of(map("source_id", 99L, "sequence_no", 0L,
                                    "monotonic_ns", 1L, "value", map("type", "i64", "value", 1L)))));
                }
                long[] counts = {0, 0}; // batches, samples
                Supplier<long[]> emit = () -> {
                    long readStart = System.nanoTime() - startNs;
                    List<Object> samples = new ArrayList<>();
                    for (Reading reading : readings.apply(tick[0])) {
                        if (!requested.contains(reading.sourceId())) {
                            continue;
                        }
                        Map<String, Object> sample = map("source_id", reading.sourceId(), "sequence_no",
                                (long) tick[0], "monotonic_ns", System.nanoTime() - startNs, "value", reading.value());
                        sample.putAll(reading.extra());
                        samples.add(sample);
                    }
                    tick[0]++;
                    long seq = batchSeq[0]++;
                    send(connection, FrameKind.RAW_SAMPLE_BATCH, map("run_id", runId, "node_id", "fake-node",
                            "batch_sequence_no", seq, "samples", samples));
                    counts[0]++;
                    counts[1] += samples.size();
                    return new long[] {seq, readStart, System.nanoTime() - startNs};
                };
                if (behavior == Behavior.NO_BATCHES) {
                    Frames.Frame stop = control.take();
                    if (stop == DISCONNECTED) {
                        return;
                    }
                    send(connection, FrameKind.STOP_CAPTURE_ACK, map("run_id", runId, "batches_sent", 0L,
                            "samples_sent", 0L));
                    continue;
                }
                while (true) {
                    if (!milestone || counts[0] == 0) {
                        emit.get();
                    }
                    Frames.Frame next = milestone
                            ? control.take()
                            : control.poll(Math.max(intervalMs, 1), TimeUnit.MILLISECONDS);
                    if (next == null) {
                        continue;
                    }
                    if (next == DISCONNECTED) {
                        return;
                    }
                    if (next.kind() == FrameKind.STOP_CAPTURE) {
                        if (milestone) {
                            emit.get();
                        }
                        send(connection, FrameKind.STOP_CAPTURE_ACK, map("run_id", runId,
                                "batches_sent", counts[0], "samples_sent", counts[1]));
                        break;
                    }
                    if (next.kind() == FrameKind.RECORD_EVENT) {
                        Map<String, Object> marker = (Map<String, Object>) Json.parse(next.payload());
                        long receipt = System.nanoTime() - startNs;
                        Map<String, Object> event = map("event_id", marker.get("event_id"), "run_id",
                                marker.get("run_id"), "node_id", "fake-node", "monotonic_ns", receipt,
                                "kind", marker.get("kind"), "labels", marker.get("labels"));
                        if (eventReads) {
                            long[] read = emit.get();
                            event.put("read", map("batch_sequence_no", read[0], "read_start_ns", read[1],
                                    "read_end_ns", read[2]));
                        }
                        send(connection, FrameKind.EVENT_BATCH, map("run_id", runId, "node_id", "fake-node",
                                "batch_sequence_no", eventBatchSeq++, "events", List.of(event)));
                        send(connection, FrameKind.RECORD_EVENT_ACK, map("event", event));
                    }
                }
            }
        } catch (RuntimeException | IOException | InterruptedException e) {
            // connection ends
        }
    }
}
