package io.github.chakibbelgaid.wattch;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.OptionalDouble;
import java.util.OptionalLong;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/** Socket discovery and the pure stream-validation rules of the client. */
class ClientValidationTest {

    // -- socket discovery ----------------------------------------------------------------

    @Test
    void firstExistingPicksTheFirstPathThatExistsAndShortCircuits() {
        List<Path> probed = new ArrayList<>();
        Path picked = WattchClient.firstExisting(List.of(Path.of("a"), Path.of("b"), Path.of("c")), path -> {
            probed.add(path);
            return path.equals(Path.of("b"));
        });
        assertEquals(Path.of("b"), picked);
        assertEquals(List.of(Path.of("a"), Path.of("b")), probed);
    }

    @Test
    void firstExistingFallsBackToTheFirstCandidate() {
        assertEquals(Path.of("a"), WattchClient.firstExisting(List.of(Path.of("a"), Path.of("b")), path -> false));
    }

    @Test
    void candidatesUseOnlyTrustedRuntimeDirectories() {
        assertEquals(List.of(WattchClient.RUN_WATTCH_SOCKET, Path.of("/run/user/501/wattch/wattch-powerd.sock")),
                WattchClient.defaultSocketCandidates("/run/user/501"));
        assertEquals(List.of(WattchClient.RUN_WATTCH_SOCKET), WattchClient.defaultSocketCandidates(null));
        assertEquals(List.of(WattchClient.RUN_WATTCH_SOCKET), WattchClient.defaultSocketCandidates(""));
        assertEquals(Path.of("/run/wattch/wattch-powerd.sock"), WattchClient.RUN_WATTCH_SOCKET);
    }

    @Test
    void autoDetectedConnectFailureListsEveryProbedPath() {
        List<Path> candidates = WattchClient.defaultSocketCandidates();
        Assumptions.assumeTrue(candidates.stream().noneMatch(Files::exists), "a real daemon socket exists here");
        WattchConnectionException e = assertThrows(WattchConnectionException.class, WattchClient::connect);
        assertTrue(e.getMessage().startsWith(
                "failed to connect to wattch daemon at " + WattchClient.RUN_WATTCH_SOCKET + " (auto-detected; tried "
                        + WattchClient.RUN_WATTCH_SOCKET), e.getMessage());
        for (Path candidate : candidates) {
            assertTrue(e.getMessage().contains(candidate.toString()), e.getMessage());
        }
    }

    @Test
    void explicitConnectFailureNamesOnlyThatPath(@TempDir Path dir) {
        Path missing = dir.resolve("missing.sock");
        WattchConnectionException e =
                assertThrows(WattchConnectionException.class, () -> WattchClient.connect(missing));
        assertTrue(e.getMessage().startsWith("failed to connect to wattch daemon at " + missing + ": "), e.getMessage());
        assertFalse(e.getMessage().contains("auto-detected"));
    }

    // -- protocol compatibility and Hello ----------------------------------------------------

    @Test
    void compatibilityIsSameMajorMinor() {
        assertTrue(WattchClient.compatibleProtocolVersion("0.4.0"));
        assertTrue(WattchClient.compatibleProtocolVersion("0.4.7"));
        assertTrue(WattchClient.compatibleProtocolVersion("0.4"));
        assertFalse(WattchClient.compatibleProtocolVersion("0.3.0"));
        assertFalse(WattchClient.compatibleProtocolVersion("1.4.0"));
        assertFalse(WattchClient.compatibleProtocolVersion("0"));
        assertFalse(WattchClient.compatibleProtocolVersion(""));
    }

    static SourceDescriptor source(long id, String uid, String node) {
        return new SourceDescriptor(id, uid, node, "b", "CPU_PACKAGE_ENERGY", "JOULE", "CUMULATIVE",
                "RAW_HARDWARE_COUNTER", "p/" + id, "monotonic", "SYNTHETIC", Optional.empty(),
                OptionalLong.empty(), OptionalDouble.empty(), OptionalDouble.empty(), Map.of());
    }

    private static HelloResponse hello(String protocol, String node, String clock, List<SourceDescriptor> sources) {
        return new HelloResponse("d", "1", protocol, node, sources, clock);
    }

    private static String helloError(HelloResponse hello) {
        return assertThrows(WattchProtocolException.class, () -> WattchClient.validateHello(hello)).getMessage();
    }

    @Test
    void validateHelloEnforcesInvariants() {
        assertDoesNotThrow(() -> WattchClient.validateHello(
                hello("0.4.0", "n", "c", List.of(source(1, "u1", "n"), source(2, "u2", "n")))));
        assertEquals("daemon protocol '0.3.0' is not compatible with client protocol '0.4.0'",
                helloError(hello("0.3.0", "n", "c", List.of())));
        assertEquals("HelloResponse node_id must not be empty", helloError(hello("0.4.0", " ", "c", List.of())));
        assertEquals("HelloResponse clock_instance_id must not be empty in protocol v0.2",
                helloError(hello("0.4.0", "n", "", List.of())));
        assertEquals("duplicate local source id 1",
                helloError(hello("0.4.0", "n", "c", List.of(source(1, "u1", "n"), source(1, "u2", "n")))));
        assertEquals("duplicate source uid 'u1'",
                helloError(hello("0.4.0", "n", "c", List.of(source(1, "u1", "n"), source(2, "u1", "n")))));
        assertEquals("source 'u1' belongs to node 'other', not 'n'",
                helloError(hello("0.4.0", "n", "c", List.of(source(1, "u1", "other")))));
        SourceDescriptor blankPath = new SourceDescriptor(1, "u1", "n", "b", "K", "JOULE", "CUMULATIVE", "E", " ",
                "monotonic", "S", Optional.empty(), OptionalLong.empty(), OptionalDouble.empty(),
                OptionalDouble.empty(), Map.of());
        assertEquals("source descriptor field source_path must be a non-empty string",
                helloError(hello("0.4.0", "n", "c", List.of(blankPath))));
    }

    // -- run ids and events ------------------------------------------------------------------

    private static String runIdError(String runId) {
        return assertThrows(WattchProtocolException.class, () -> WattchClient.validateRunId(runId)).getMessage();
    }

    @Test
    void runIdBounds() {
        assertDoesNotThrow(() -> WattchClient.validateRunId("run-1"));
        assertDoesNotThrow(() -> WattchClient.validateRunId("é".repeat(128))); // 256 UTF-8 bytes
        assertEquals("run_id exceeds 256 UTF-8 bytes", runIdError("é".repeat(128) + "x"));
        assertEquals("run_id must not be empty", runIdError(""));
        assertEquals("run_id must not be empty", runIdError(" \t "));
        assertEquals("run_id must not contain control characters", runIdError("run\n1"));
        assertEquals("run_id must not contain control characters", runIdError("run\u007f"));
        assertEquals("run_id must be valid UTF-8", runIdError("run\uD800"));
        assertEquals("run_id must be a string", runIdError(null));
    }

    private static String eventError(String eventId, String kind, Map<String, String> labels) {
        return assertThrows(WattchProtocolException.class,
                () -> WattchClient.validateRecordEvent("run", eventId, kind, labels)).getMessage();
    }

    @Test
    void recordEventBounds() {
        assertDoesNotThrow(() -> WattchClient.validateRecordEvent("run", "e1", "MILESTONE", Map.of("tag", "")));
        assertEquals("event_id must not be empty", eventError("", "K", Map.of()));
        assertEquals("event_id exceeds 256 UTF-8 bytes", eventError("e".repeat(257), "K", Map.of()));
        assertEquals("event kind must not contain control characters", eventError("e", "K\u0085", Map.of()));
        assertEquals("event label key exceeds 128 UTF-8 bytes", eventError("e", "K", Map.of("k".repeat(129), "v")));
        assertEquals("event label value exceeds 1024 UTF-8 bytes", eventError("e", "K", Map.of("k", "v".repeat(1025))));
        assertEquals("event label value must not contain control characters",
                eventError("e", "K", Map.of("k", "a\u0000")));
        Map<String, String> many = new HashMap<>();
        for (int i = 0; i < 65; i++) {
            many.put("k" + i, "v");
        }
        assertEquals("event labels exceed 64 entries", eventError("e", "K", many));
        Map<String, String> nullValue = new HashMap<>();
        nullValue.put("k", null);
        assertEquals("event label values must be strings", eventError("e", "K", nullValue));
    }

    @Test
    void captureOptionsAreImmutableValues() {
        CaptureOptions options = CaptureOptions.everyMillis(10).withSourceIds(1, 2).withEventReads(true)
                .withCgroupPath("/wattch.slice/leaf");
        assertEquals(10, options.intervalMs());
        assertEquals(List.of(1L, 2L), options.sourceIds());
        assertTrue(options.eventReads());
        assertEquals(Optional.of("/wattch.slice/leaf"), options.cgroupPath());
        assertEquals(CaptureOptions.DEFAULT_INTERVAL_MS, CaptureOptions.defaults().intervalMs());
        assertThrows(UnsupportedOperationException.class, () -> options.sourceIds().add(3L));
    }

    @Test
    void meterConfigValidatesUnits() {
        MeterConfig defaults = MeterConfig.defaults();
        assertEquals(java.time.Duration.ofMillis(10), defaults.interval());
        assertEquals(java.time.Duration.ofSeconds(5), defaults.firstSampleTimeout());
        assertTrue(MeterConfig.builder().milestoneOnly().build().milestoneOnly());
        assertThrows(IllegalArgumentException.class,
                () -> MeterConfig.builder().interval(java.time.Duration.ofNanos(1_500_000)).build());
        assertThrows(IllegalArgumentException.class,
                () -> MeterConfig.builder().interval(java.time.Duration.ofMillis(-1)).build());
        assertThrows(IllegalArgumentException.class,
                () -> MeterConfig.builder().firstSampleTimeout(java.time.Duration.ZERO).build());
        MeterConfig custom = MeterConfig.builder().socketPath("/tmp/x.sock").sourceIds(3, 1).build();
        assertEquals(Optional.of(Path.of("/tmp/x.sock")), custom.socketPath());
        assertEquals(List.of(3L, 1L), custom.sourceIds());
        assertEquals(custom, custom.toBuilder().build());
    }
}
