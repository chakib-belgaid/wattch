package io.github.chakibbelgaid.wattch;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;

/** Client and meter behaviour against a deterministic in-process daemon. */
class FakeDaemonTest {

    static long liveReaderThreads(Path socketPath) {
        String name = "jwattch-reader[" + socketPath + "]";
        return Thread.getAllStackTraces().keySet().stream()
                .filter(t -> t.isAlive() && t.getName().equals(name))
                .count();
    }

    private static MeterConfig.Builder config(FakeDaemon daemon) {
        return MeterConfig.builder().socketPath(daemon.socketPath);
    }

    private static void sleep(long millis) throws InterruptedException {
        Thread.sleep(millis);
    }

    // -- connection and stream failures ---------------------------------------------------------

    @Test
    void silentDaemonCannotHangConnect() throws Exception {
        try (FakeDaemon daemon = new FakeDaemon(FakeDaemon.Behavior.SILENT)) {
            long started = System.nanoTime();
            WattchConnectionException e = assertThrows(WattchConnectionException.class,
                    () -> WattchClient.connect(daemon.socketPath, "test", Duration.ofMillis(300)));
            assertTrue(e.getMessage().contains("did not answer the Hello handshake"), e.getMessage());
            assertTrue(System.nanoTime() - started < TimeUnit.SECONDS.toNanos(3));
            assertEquals(0, liveReaderThreads(daemon.socketPath));
        }
    }

    @Test
    void helloErrorBecomesTypedDaemonException() throws Exception {
        try (FakeDaemon daemon = new FakeDaemon(FakeDaemon.Behavior.HELLO_ERROR)) {
            WattchDaemonException e =
                    assertThrows(WattchDaemonException.class, () -> WattchClient.connect(daemon.socketPath));
            assertEquals(2, e.code());
            assertEquals("unsupported protocol version", e.daemonMessage());
            assertEquals("daemon error 2: unsupported protocol version", e.getMessage());
        }
    }

    @Test
    void helloAndSourcesAreExposed() throws Exception {
        try (FakeDaemon daemon = new FakeDaemon(); WattchClient client = WattchClient.connect(daemon.socketPath)) {
            assertEquals("fake-daemon", client.hello().daemonName());
            assertEquals("fake-node", client.nodeId());
            assertEquals("0.4.0", client.protocolVersion());
            assertEquals("fake-clock-instance", client.clockInstanceId());
            assertEquals(3, client.sources().size());
            assertEquals("gpu/0/power", client.sourceById(3).orElseThrow().sourcePath());
            assertTrue(client.sourceById(42).isEmpty());
            assertTrue(client.isOpen());
        }
    }

    @Test
    void daemonRejectionOfStartKeepsConnectionUsable() throws Exception {
        try (FakeDaemon daemon = new FakeDaemon(FakeDaemon.Behavior.REJECT_FIRST_START);
                WattchClient client = WattchClient.connect(daemon.socketPath)) {
            WattchDaemonException rejected = assertThrows(WattchDaemonException.class,
                    () -> client.startCapture("run-1", CaptureOptions.everyMillis(5), CaptureListener.ignoring()));
            assertEquals(7, rejected.code());
            assertTrue(client.isOpen());
            List<RawSampleBatch> batches = client.capture(Duration.ofMillis(30), CaptureOptions.everyMillis(5));
            assertFalse(batches.isEmpty());
            assertTrue(batches.stream().allMatch(b -> b.samples().size() == 3));
        }
    }

    @Test
    void clientSideRequestChecks() throws Exception {
        try (FakeDaemon daemon = new FakeDaemon(); WattchClient client = WattchClient.connect(daemon.socketPath)) {
            CaptureListener ignore = CaptureListener.ignoring();
            assertEquals("unknown source ids requested: [9]", assertThrows(WattchProtocolException.class,
                    () -> client.startCapture("r", CaptureOptions.everyMillis(5).withSourceIds(1, 9), ignore))
                    .getMessage());
            assertEquals("source_ids must not contain duplicates", assertThrows(WattchProtocolException.class,
                    () -> client.startCapture("r", CaptureOptions.everyMillis(5).withSourceIds(1, 1), ignore))
                    .getMessage());
            assertThrows(WattchProtocolException.class,
                    () -> client.startCapture("r", CaptureOptions.everyMillis(-1), ignore));
            assertThrows(WattchProtocolException.class,
                    () -> client.startCapture("r", CaptureOptions.everyMillis(5).withSourceIds(1L << 32), ignore));
            assertThrows(WattchProtocolException.class, () -> client.stopCapture("r"));
            assertThrows(WattchProtocolException.class, () -> client.recordEvent("r", "e", "K", Map.of()));
            assertThrows(IllegalArgumentException.class, () -> client.capture(Duration.ofMillis(10),
                    CaptureOptions.everyMillis(0)));

            client.startCapture("r", CaptureOptions.everyMillis(5), ignore);
            assertEquals("a capture is already active on this connection", assertThrows(WattchProtocolException.class,
                    () -> client.startCapture("r2", CaptureOptions.everyMillis(5), ignore)).getMessage());
            assertTrue(assertThrows(WattchProtocolException.class,
                    () -> client.recordEvent("other", "e", "K", Map.of())).getMessage()
                    .startsWith("cannot record event for run 'other'; active run is 'r'"));
            StopCaptureAck ack = client.stopCapture("r");
            assertEquals("r", ack.runId());
            assertTrue(client.isOpen());
        }
    }

    @Test
    void protocolViolationMidCaptureClosesTheConnection() throws Exception {
        try (FakeDaemon daemon = new FakeDaemon(FakeDaemon.Behavior.BAD_BATCH)) {
            WattchClient client = WattchClient.connect(daemon.socketPath);
            client.startCapture("run-bad", CaptureOptions.everyMillis(5), CaptureListener.ignoring());
            WattchProtocolException e =
                    assertThrows(WattchProtocolException.class, () -> client.stopCapture("run-bad"));
            assertEquals("sample references unaccepted source id 99", e.getMessage());
            assertFalse(client.isOpen());
            // Later calls keep reporting the original failure.
            assertThrows(WattchProtocolException.class,
                    () -> client.startCapture("again", CaptureOptions.everyMillis(5), CaptureListener.ignoring()));
            client.close();
            assertEquals(0, liveReaderThreads(daemon.socketPath));
        }
    }

    @Test
    void captureReturnsPromptlyWhenTheReaderFails() throws Exception {
        try (FakeDaemon daemon = new FakeDaemon(FakeDaemon.Behavior.BAD_BATCH);
                WattchClient client = WattchClient.connect(daemon.socketPath)) {
            long started = System.nanoTime();
            WattchProtocolException e = assertThrows(WattchProtocolException.class,
                    () -> client.capture(Duration.ofSeconds(3), CaptureOptions.everyMillis(5)));
            assertEquals("sample references unaccepted source id 99", e.getMessage());
            assertTrue(System.nanoTime() - started < TimeUnit.SECONDS.toNanos(1),
                    "capture waited out its duration after the reader failed");
        }
    }

    @Test
    void closeFromAnotherThreadEndsACapture() throws Exception {
        try (FakeDaemon daemon = new FakeDaemon(); WattchClient client = WattchClient.connect(daemon.socketPath)) {
            Thread closer = new Thread(() -> {
                try {
                    Thread.sleep(100);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                }
                client.close();
            });
            long started = System.nanoTime();
            closer.start();
            assertThrows(WattchConnectionException.class,
                    () -> client.capture(Duration.ofSeconds(3), CaptureOptions.everyMillis(5)));
            assertTrue(System.nanoTime() - started < TimeUnit.SECONDS.toNanos(1),
                    "capture waited out its duration after close()");
            closer.join();
        }
    }

    @Test
    void listenerExceptionEndsTheCapture() throws Exception {
        try (FakeDaemon daemon = new FakeDaemon(); WattchClient client = WattchClient.connect(daemon.socketPath)) {
            IllegalStateException boom = new IllegalStateException("boom");
            CountDownLatch called = new CountDownLatch(1);
            client.startCapture("run-l", CaptureOptions.everyMillis(5), CaptureListener.ofRawBatches(batch -> {
                called.countDown();
                throw boom;
            }));
            assertTrue(called.await(5, TimeUnit.SECONDS));
            WattchException e = assertThrows(WattchException.class, () -> client.stopCapture("run-l"));
            assertTrue(e.getMessage().startsWith("capture listener failed"), e.getMessage());
            Throwable root = e;
            while (root.getCause() != null) {
                root = root.getCause();
            }
            assertEquals(boom, root);
            assertFalse(client.isOpen());
        }
    }

    @Test
    void eventsAreValidatedAndDeliveredBeforeTheirAck() throws Exception {
        try (FakeDaemon daemon = new FakeDaemon(); WattchClient client = WattchClient.connect(daemon.socketPath)) {
            List<RawSampleBatch> raw = Collections.synchronizedList(new ArrayList<>());
            List<EventBatch> events = Collections.synchronizedList(new ArrayList<>());
            StartCaptureAck ack = client.startCapture("run-e", CaptureOptions.everyMillis(0), new CaptureListener() {
                @Override
                public void onRawBatch(RawSampleBatch batch) {
                    raw.add(batch);
                }

                @Override
                public void onEventBatch(EventBatch batch) {
                    events.add(batch);
                }
            });
            assertTrue(ack.eventReads()); // interval 0 always requests event reads
            RecordEventAck eventAck = client.recordEvent("run-e", "e1", "MILESTONE", Map.of("tag", "mid"));
            Event event = eventAck.event();
            assertEquals(Map.of("tag", "mid"), event.labels());
            EventRead read = event.read().orElseThrow();
            assertTrue(event.monotonicNs() <= read.readStartNs() && read.readStartNs() <= read.readEndNs());
            assertEquals(List.of(event), events.get(0).events());
            assertTrue(raw.stream().anyMatch(b -> b.batchSequenceNo() == read.batchSequenceNo()));
            StopCaptureAck stop = client.stopCapture("run-e");
            assertEquals(3, stop.batchesSent()); // opening, event read, closing
        }
    }

    // -- meter ---------------------------------------------------------------------------------

    @Test
    void meterStopReturnsPromptlyWhenTheDaemonIsGone() throws Exception {
        EnergyMeter meter;
        try (FakeDaemon daemon = new FakeDaemon()) {
            meter = new EnergyMeter(config(daemon).interval(Duration.ofSeconds(1)).build());
            meter.start("phase1");
        } // closing the fake daemon drops the meter's connection
        long started = System.nanoTime();
        assertThrows(WattchException.class, meter::stop);
        assertTrue(System.nanoTime() - started < TimeUnit.SECONDS.toNanos(1),
                "stop() waited out the fresh-sample timeout after the connection died");
    }

    @Test
    void periodicMeterTracesTagsWithoutDoubleCounting() throws Exception {
        try (FakeDaemon daemon = new FakeDaemon()) {
            EnergyMeter meter = new EnergyMeter(config(daemon).interval(Duration.ofMillis(5)).build());
            meter.start("phase1");
            sleep(50);
            meter.record("phase2");
            sleep(50);
            meter.stop();

            EnergyTrace trace = meter.trace();
            assertEquals(List.of("phase1", "phase2"), trace.samples().stream().map(EnergySample::tag).toList());
            for (EnergySample sample : trace) {
                assertTrue(sample.durationSeconds() > 0.02);
                double packageJoules = sample.energy().get("cpu/package/0/energy");
                assertTrue(packageJoules > 0);
                assertTrue(sample.energy().get("cpu/package/0/dram/energy") > 0);
                // GPU instant power (10 W constant) integrates to roughly 10 W x duration.
                assertTrue(sample.estimatedEnergy().get("gpu/0/power") > 0);
                // DRAM is a child of package: not double counted.
                assertEquals(packageJoules, sample.totalJoules());
            }
            assertEquals(trace.samples().stream().mapToDouble(EnergySample::totalJoules).sum(), trace.totalJoules(),
                    1e-12);
            assertEquals(List.of("cpu/package/0/energy", "cpu/package/0/dram/energy"), meter.domains());
            assertNotNull(meter.stopAck().orElseThrow());
            assertEquals(0, liveReaderThreads(daemon.socketPath));
        }
    }

    @Test
    void meterMisuseIsExplicit() throws Exception {
        try (FakeDaemon daemon = new FakeDaemon()) {
            EnergyMeter meter = EnergyMeter.builder().socketPath(daemon.socketPath).interval(Duration.ofMillis(5))
                    .build();
            assertEquals("meter is not running", assertThrows(WattchException.class, () -> meter.record("x"))
                    .getMessage());
            meter.stop(); // not started: no-op
            meter.start();
            try {
                assertEquals("meter already started", assertThrows(WattchException.class, meter::start).getMessage());
                assertEquals("stop the meter before reading the trace",
                        assertThrows(WattchException.class, meter::trace).getMessage());
                assertTrue(meter.isRunning());
            } finally {
                meter.close();
            }
            meter.close(); // idempotent
            assertFalse(meter.isRunning());
            assertEquals(EnergyMeter.DEFAULT_TAG, meter.trace().get(0).tag());
        }
    }

    @Test
    void firstSampleTimeoutFailsAndCloses() throws Exception {
        try (FakeDaemon daemon = new FakeDaemon(FakeDaemon.Behavior.NO_BATCHES)) {
            EnergyMeter meter = new EnergyMeter(config(daemon).firstSampleTimeout(Duration.ofMillis(200)).build());
            WattchException e = assertThrows(WattchException.class, meter::start);
            assertEquals("no samples from daemon within 0.2s", e.getMessage());
            assertFalse(meter.isRunning());
            assertEquals(0, liveReaderThreads(daemon.socketPath));
        }
    }

    @Test
    void meterSurfacesTheConnectionFailureAtStart() throws Exception {
        try (FakeDaemon daemon = new FakeDaemon(FakeDaemon.Behavior.BAD_BATCH)) {
            EnergyMeter meter = new EnergyMeter(config(daemon).build());
            WattchProtocolException e = assertThrows(WattchProtocolException.class, meter::start);
            assertEquals("sample references unaccepted source id 99", e.getMessage());
            assertFalse(meter.isRunning());
        }
    }

    @Test
    void milestoneOnlyMeterUsesExactBoundariesAndMultiWraps() throws Exception {
        // Three batches: start (tick 0), record("phase2") (tick 1), stop (tick 2).
        // Two hardware wraps between tick 0 and 1, none between 1 and 2.
        List<List<FakeDaemon.Reading>> readings = List.of(
                List.of(FakeDaemon.Reading.i64(1, 900_000).wrapCount(0)),
                List.of(FakeDaemon.Reading.i64(1, 100_000).wrapCount(2)),
                List.of(FakeDaemon.Reading.i64(1, 350_000).wrapCount(2)));
        try (FakeDaemon daemon = new FakeDaemon(FakeDaemon.Behavior.NORMAL, List.of(FakeDaemon.PACKAGE),
                tick -> readings.get(Math.min(tick, readings.size() - 1)))) {
            EnergyMeter meter = new EnergyMeter(config(daemon).milestoneOnly().build());
            meter.start("phase1");
            sleep(20);
            meter.record("phase2");
            sleep(20);
            meter.stop();
            EnergyTrace trace = meter.trace();
            assertEquals(2, trace.size());
            // phase1: (2 - 0) * 1_000_000 + (100_000 - 900_000) = 1_200_000 uJ = 1.2 J
            assertEquals("phase1", trace.get(0).tag());
            assertEquals(1.2, trace.get(0).totalJoules(), 1e-9);
            // phase2: (2 - 2) * 1_000_000 + (350_000 - 100_000) = 250_000 uJ = 0.25 J
            assertEquals("phase2", trace.get(1).tag());
            assertEquals(0.25, trace.get(1).totalJoules(), 1e-9);
            assertEquals(3, meter.stopAck().orElseThrow().batchesSent());
        }
    }

    @Test
    void millijouleGpuEnergyConvertsWithoutSummingPower() throws Exception {
        Map<String, Object> gpuEnergy = FakeDaemon.descriptor(1, "gpu/0/energy", "GPU_ENERGY", "MILLIJOULE",
                "CUMULATIVE", null, null, Map.of("gpu_index", "0"));
        Map<String, Object> gpuPower = FakeDaemon.descriptor(2, "gpu/0/power", "GPU_POWER", "MILLIWATT",
                "INSTANT", null, null, Map.of("gpu_index", "0"));
        List<List<FakeDaemon.Reading>> readings = List.of(
                List.of(FakeDaemon.Reading.i64(1, 10_000), FakeDaemon.Reading.i64(2, 150_000)),
                List.of(FakeDaemon.Reading.i64(1, 12_500), FakeDaemon.Reading.i64(2, 150_000)));
        try (FakeDaemon daemon = new FakeDaemon(FakeDaemon.Behavior.NORMAL, List.of(gpuEnergy, gpuPower),
                tick -> readings.get(Math.min(tick, readings.size() - 1)))) {
            EnergyMeter meter = new EnergyMeter(config(daemon).milestoneOnly().build());
            meter.start("infer");
            sleep(30);
            meter.stop();
            EnergySample sample = meter.trace().get(0);
            // 2500 mJ = 2.5 J from cumulative GPU_ENERGY; INSTANT power is not summed on top.
            assertEquals(2.5, sample.energy().get("gpu/0/energy"), 1e-12);
            assertEquals(2.5, sample.totalJoules(), 1e-12);
            // 150 W (150_000 mW) over the phase is an estimate, reported separately.
            assertTrue(sample.estimatedEnergy().get("gpu/0/power") > 0);
        }
    }

    @Test
    void gpuOnlyCaptureOnCpuAndGpuDaemonCountsTheGpu() throws Exception {
        Map<String, Object> cpu = FakeDaemon.descriptor(1, "powercap/intel-rapl/0/energy", "CPU_PACKAGE_ENERGY",
                "MICROJOULE", "CUMULATIVE", null, null, Map.of("driver_namespace", "intel-rapl"));
        Map<String, Object> gpu = FakeDaemon.descriptor(2, "gpu/0/energy", "GPU_ENERGY", "MILLIJOULE",
                "CUMULATIVE", null, null, Map.of("gpu_index", "0"));
        List<List<FakeDaemon.Reading>> readings = List.of(
                List.of(FakeDaemon.Reading.i64(1, 1_000_000), FakeDaemon.Reading.i64(2, 10_000)),
                List.of(FakeDaemon.Reading.i64(1, 4_000_000), FakeDaemon.Reading.i64(2, 12_500)));
        try (FakeDaemon daemon = new FakeDaemon(FakeDaemon.Behavior.NORMAL, List.of(cpu, gpu),
                tick -> readings.get(Math.min(tick, readings.size() - 1)))) {
            EnergyMeter meter = new EnergyMeter(config(daemon).milestoneOnly().sourceIds(2).build());
            meter.start("gpu-only");
            sleep(20);
            meter.stop();
            EnergySample sample = meter.trace().get(0);
            assertEquals(2.5, sample.energy().get("gpu/0/energy"), 1e-12);
            assertEquals(List.of("gpu/0/energy"), sample.topLevelDomains().orElseThrow());
            assertEquals(2.5, sample.totalJoules(), 1e-12);
        }
    }

    @Test
    void childOnlyCaptureCountsTheChild() throws Exception {
        try (FakeDaemon daemon = new FakeDaemon()) {
            EnergyMeter meter = new EnergyMeter(config(daemon).interval(Duration.ofMillis(5)).sourceIds(2).build());
            meter.start("dram-only");
            sleep(40);
            meter.stop();
            EnergySample sample = meter.trace().get(0);
            assertEquals(List.of("cpu/package/0/dram/energy"), List.copyOf(sample.energy().keySet()));
            assertTrue(sample.energy().get("cpu/package/0/dram/energy") > 0);
            assertEquals(sample.energy().get("cpu/package/0/dram/energy"), sample.totalJoules());
        }
    }

    @Test
    void discontinuousWrapFailsTheTrace() throws Exception {
        List<List<FakeDaemon.Reading>> readings = List.of(
                List.of(FakeDaemon.Reading.i64(1, 100)),
                List.of(new FakeDaemon.Reading(1, Map.of("type", "i64", "value", 200L),
                        Map.of("wrap_discontinuous", true))));
        try (FakeDaemon daemon = new FakeDaemon(FakeDaemon.Behavior.NORMAL, List.of(FakeDaemon.PACKAGE),
                tick -> readings.get(Math.min(tick, readings.size() - 1)))) {
            EnergyMeter meter = new EnergyMeter(config(daemon).milestoneOnly().build());
            meter.start();
            meter.stop();
            WattchException e = assertThrows(WattchException.class, meter::trace);
            assertTrue(e.getMessage().contains("discontinuity"), e.getMessage());
        }
    }
}
