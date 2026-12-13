package io.github.chakibbelgaid.wattch;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.function.Function;
import java.util.function.Supplier;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

/**
 * Integration against the real Rust wattch-testd, ported from pywattch's
 * test_integration_testd.py, plus end-to-end checks of the higher-order API.
 */
class TestdIntegrationTest {
    private static final String PACKAGE = "cpu/package/0/energy";

    private Testd testd;

    @BeforeEach
    void startDaemon() throws Exception {
        testd = Testd.start();
    }

    @AfterEach
    void stopDaemon() throws Exception {
        if (testd != null) {
            testd.close();
        }
    }

    private MeterConfig.Builder config() {
        return MeterConfig.builder().socketPath(testd.socketPath);
    }

    private void assertNoReaderLeft() {
        assertEquals(0, FakeDaemonTest.liveReaderThreads(testd.socketPath));
    }

    @Test
    void javaClientSpeaksToRustDaemon() {
        try (WattchClient client = WattchClient.connect(testd.socketPath)) {
            assertEquals("wattch-testd", client.hello().daemonName());
            assertEquals(6, client.sources().size());
            List<RawSampleBatch> batches = client.capture(Duration.ofMillis(100), CaptureOptions.everyMillis(10));
            assertFalse(batches.isEmpty());
            assertTrue(batches.stream().allMatch(batch -> batch.samples().size() == 6));
        }
        assertNoReaderLeft();
    }

    @Test
    void connectionIsReusableAfterACapture() throws Exception {
        try (WattchClient client = WattchClient.connect(testd.socketPath)) {
            CountDownLatch first = new CountDownLatch(1);
            client.startCapture("run-early-stop", CaptureOptions.everyMillis(10),
                    CaptureListener.ofRawBatches(batch -> first.countDown()));
            assertTrue(first.await(5, TimeUnit.SECONDS));
            client.stopCapture("run-early-stop"); // stop mid-capture: drains in-flight batches

            List<RawSampleBatch> batches = client.capture(Duration.ofMillis(50), CaptureOptions.everyMillis(10));
            assertFalse(batches.isEmpty());
        }
    }

    @Test
    void periodicMeterAgainstRustDaemon() throws Exception {
        EnergyMeter meter = new EnergyMeter(config().interval(Duration.ofMillis(10)).build());
        try (meter) {
            meter.start();
            Thread.sleep(80);
        }
        EnergyTrace trace = meter.trace();
        assertEquals(1, trace.size());
        // The scenario's package counter ramps 0.42 J per tick, so energy is
        // strictly positive over any window.
        assertTrue(trace.get(0).energy().get(PACKAGE) > 0);
        // Core and DRAM are nested under package: the total is the package alone.
        assertEquals(trace.get(0).energy().get(PACKAGE), trace.get(0).totalJoules());
        assertTrue(trace.get(0).estimatedEnergy().get("gpu/0/power") > 0);
        assertNoReaderLeft();
    }

    @Test
    void eventReadsTieABatchToTheEvent() throws Exception {
        try (WattchClient client = WattchClient.connect(testd.socketPath)) {
            List<Long> seen = Collections.synchronizedList(new ArrayList<>());
            CountDownLatch opening = new CountDownLatch(1);
            // A long interval keeps periodic reads away from the event: an event
            // within the daemon's minimum read spacing (10 ms) of the capture's
            // previous read is stamped without a read.
            StartCaptureAck ack = client.startCapture("run-event-read",
                    CaptureOptions.everyMillis(1000).withEventReads(true),
                    CaptureListener.ofRawBatches(batch -> {
                        seen.add(batch.batchSequenceNo());
                        opening.countDown();
                    }));
            assertTrue(ack.eventReads());
            assertTrue(opening.await(5, TimeUnit.SECONDS));
            Thread.sleep(30); // past the 10 ms spacing after the opening read
            Event event = client.recordEvent("run-event-read", "e1", "TARGET_SPAWN", Map.of()).event();
            EventRead read = event.read().orElseThrow();
            assertTrue(read.readStartNs() <= read.readEndNs());
            // The read batch is written before the event's EventBatch, so the
            // listener has already seen it when recordEvent returns.
            assertTrue(seen.contains(read.batchSequenceNo()), seen + " lacks " + read.batchSequenceNo());
            client.stopCapture("run-event-read");
        }
    }

    @Test
    void milestoneOnlyMeterAgainstRustDaemon() throws Exception {
        EnergyMeter meter = EnergyMeter.builder().socketPath(testd.socketPath).milestoneOnly().build();
        try (meter) {
            meter.start();
            Thread.sleep(50);
            meter.record("mid");
            Thread.sleep(50);
        }
        EnergyTrace trace = meter.trace();
        assertEquals(List.of("start", "mid"), trace.samples().stream().map(EnergySample::tag).toList());
        assertTrue(trace.get(0).energy().get(PACKAGE) > 0);
        assertTrue(trace.get(1).energy().get(PACKAGE) > 0);
        assertEquals(3, meter.stopAck().orElseThrow().batchesSent());
        assertNoReaderLeft();
    }

    // -- higher-order API end to end --------------------------------------------------------------

    @Test
    void measureReturnsValueAndTrace() throws Exception {
        Measured<Integer> measured = Energy.measure(config().build(), "work", () -> {
            Thread.sleep(50); // a checked exception the signature lets through
            return 42;
        });
        assertEquals(42, measured.value());
        assertEquals(1, measured.trace().size());
        assertEquals("work", measured.trace().get(0).tag());
        assertTrue(measured.trace().get(0).energy().get(PACKAGE) > 0);
        assertTrue(measured.trace().totalJoules() > 0);

        EnergyTrace ran = Energy.run(config().milestoneOnly().build(), () -> Thread.sleep(20));
        assertEquals(EnergyMeter.DEFAULT_TAG, ran.get(0).tag());
        assertTrue(ran.get(0).energy().get(PACKAGE) > 0);
        assertNoReaderLeft();
    }

    @Test
    void measurePropagatesCheckedExceptionsAndClosesTheMeter() {
        IOException failure = new IOException("disk on fire");
        IOException thrown = assertThrows(IOException.class, () -> Energy.measure(config().build(), "failing", () -> {
            Thread.sleep(20);
            throw failure;
        }));
        assertSame(failure, thrown);
        assertEquals(0, thrown.getSuppressed().length);
        assertNoReaderLeft();
    }

    @Test
    void wrapMeasuresEveryCall() {
        List<EnergyTrace> traces = Collections.synchronizedList(new ArrayList<>());
        Function<Integer, Integer> square = Energy.wrap(config().build(), "square", traces::add, x -> {
            sleepQuietly(30);
            return x * x;
        });
        assertEquals(9, square.apply(3));
        assertEquals(16, square.apply(4));
        assertEquals(2, traces.size());
        for (EnergyTrace trace : traces) {
            assertEquals("square", trace.get(0).tag());
            assertTrue(trace.get(0).energy().get(PACKAGE) > 0);
        }

        ByteArrayOutputStream printed = new ByteArrayOutputStream();
        Supplier<String> hello = Energy.wrap(config().milestoneOnly().build(), "hello",
                new PrintHandler(new PrintStream(printed, true, StandardCharsets.UTF_8)), () -> "hi");
        assertEquals("hi", hello.get());
        String output = printed.toString(StandardCharsets.UTF_8);
        assertTrue(output.startsWith("hello: "), output);
        assertTrue(output.contains("  cpu/package/0/energy: "), output);
        assertTrue(output.contains("  gpu/0/power: "), output);
        assertNoReaderLeft();
    }

    @Test
    void wrapPropagatesFailuresAndStillReports() {
        List<EnergyTrace> traces = new ArrayList<>();
        IllegalStateException failure = new IllegalStateException("bad input");
        // A lambda that always throws also fits Supplier; type it so the Runnable overload is chosen.
        Runnable body = () -> {
            sleepQuietly(20);
            throw failure;
        };
        Runnable failing = Energy.wrap(config().build(), "failing", traces::add, body);
        assertSame(failure, assertThrows(IllegalStateException.class, failing::run));
        assertEquals(1, traces.size()); // as pywattch's decorator: the handler sees failed calls too
        assertEquals("failing", traces.get(0).get(0).tag());
        assertNoReaderLeft();
    }

    @Test
    void contextRecordsTagsAndCallsHandlerOnClose() throws Exception {
        List<EnergyTrace> traces = new ArrayList<>();
        try (EnergyContext ctx = EnergyContext.open(config().build(), "setup", traces::add)) {
            Thread.sleep(40);
            ctx.record("work");
            Thread.sleep(40);
            assertTrue(traces.isEmpty());
        }
        assertEquals(1, traces.size());
        assertEquals(List.of("setup", "work"), traces.get(0).samples().stream().map(EnergySample::tag).toList());
        assertTrue(traces.get(0).get(1).energy().get(PACKAGE) > 0);
        assertNoReaderLeft();
    }

    @Test
    void contextStopsAndReportsWhenTheBodyThrows() {
        List<EnergyTrace> traces = new ArrayList<>();
        IllegalStateException failure = new IllegalStateException("body failed");
        IllegalStateException thrown = assertThrows(IllegalStateException.class, () -> {
            try (EnergyContext ctx = EnergyContext.open(config().milestoneOnly().build(), "doomed", traces::add)) {
                ctx.record("later");
                throw failure;
            }
        });
        assertSame(failure, thrown);
        assertEquals(1, traces.size());
        assertEquals(List.of("doomed", "later"), traces.get(0).samples().stream().map(EnergySample::tag).toList());
        assertNoReaderLeft();
    }

    private static void sleepQuietly(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }
}
