package io.github.chakibbelgaid.wattch;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.OptionalDouble;
import java.util.OptionalLong;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

class MessagesTest {

    static final String DESCRIPTOR = "{\"local_source_id\":1,\"source_uid\":\"fake://n/cpu/package/0/energy\","
            + "\"node_id\":\"n\",\"backend\":\"fake\",\"kind\":\"CPU_PACKAGE_ENERGY\",\"unit\":\"MICROJOULE\","
            + "\"temporality\":\"CUMULATIVE\",\"evidence_class\":\"RAW_HARDWARE_COUNTER\","
            + "\"source_path\":\"cpu/package/0/energy\",\"parent_source_uid\":null,\"clock_domain\":\"monotonic\","
            + "\"sampling_mode\":\"SYNTHETIC\",\"nominal_period_ns\":10000000,\"max_value\":1000000,"
            + "\"resolution\":1e-06,\"labels\":{\"domain\":\"package\"}}";

    private static Object decode(FrameKind kind, String json) {
        return Messages.decode(kind, json.getBytes(StandardCharsets.UTF_8));
    }

    private static String malformed(FrameKind kind, String json) {
        return assertThrows(WattchProtocolException.class, () -> decode(kind, json)).getMessage();
    }

    @Test
    void decodesHelloResponseWithDescriptor() {
        HelloResponse hello = (HelloResponse) decode(FrameKind.HELLO_RESPONSE,
                "{\"daemon_name\":\"d\",\"daemon_version\":\"1\",\"protocol_version\":\"0.4.0\",\"node_id\":\"n\","
                        + "\"clock_instance_id\":\"c\",\"sources\":[" + DESCRIPTOR + "],\"future_field\":[1]}");
        assertEquals("c", hello.clockInstanceId());
        SourceDescriptor source = hello.sources().get(0);
        assertEquals(1, source.localSourceId());
        assertEquals("cpu/package/0/energy", source.sourcePath());
        assertEquals(Optional.empty(), source.parentSourceUid());
        assertEquals(OptionalLong.of(10_000_000), source.nominalPeriodNs());
        assertEquals(OptionalDouble.of(1_000_000.0), source.maxValue()); // a JSON integer is a valid f64
        assertEquals(OptionalDouble.of(1e-6), source.resolution());
        assertEquals(Map.of("domain", "package"), source.labels());
    }

    @Test
    void legacyHelloDefaultsClockIdentityToEmpty() {
        HelloResponse hello = (HelloResponse) decode(FrameKind.HELLO_RESPONSE,
                "{\"daemon_name\":\"d\",\"daemon_version\":\"0.1.0\",\"protocol_version\":\"0.1.0\","
                        + "\"node_id\":\"n\",\"sources\":[]}");
        assertEquals("", hello.clockInstanceId());
        assertEquals(List.of(), hello.sources());
    }

    @Test
    void descriptorOptionalFieldsMayBeAbsent() {
        SourceDescriptor source = Messages.sourceDescriptor(asObject("{\"local_source_id\":10,"
                + "\"source_uid\":\"u\",\"node_id\":\"n\",\"backend\":\"b\",\"kind\":\"OTHER\",\"unit\":\"NANOSECOND\","
                + "\"temporality\":\"CUMULATIVE\",\"evidence_class\":\"RAW_OS_COUNTER\",\"source_path\":\"p\","
                + "\"clock_domain\":\"monotonic\",\"sampling_mode\":\"POLLING\"}"));
        assertEquals(OptionalLong.empty(), source.nominalPeriodNs());
        assertEquals(OptionalDouble.empty(), source.maxValue());
        assertEquals(Map.of(), source.labels());
    }

    @Test
    void startCaptureAckDefaultsAndDynamicSources() {
        StartCaptureAck plain = (StartCaptureAck) decode(FrameKind.START_CAPTURE_ACK,
                "{\"run_id\":\"run-1\",\"accepted_source_ids\":[1]}");
        assertFalse(plain.eventReads());
        assertEquals(List.of(), plain.dynamicSources());

        StartCaptureAck granted = (StartCaptureAck) decode(FrameKind.START_CAPTURE_ACK,
                "{\"run_id\":\"run-1\",\"accepted_source_ids\":[1,10],\"event_reads\":true,"
                        + "\"dynamic_sources\":[" + DESCRIPTOR.replace("\"local_source_id\":1", "\"local_source_id\":10")
                        + "]}");
        assertTrue(granted.eventReads());
        assertEquals(List.of(1L, 10L), granted.acceptedSourceIds());
        assertEquals(10, granted.dynamicSources().get(0).localSourceId());

        StartCaptureAck nullDynamic = (StartCaptureAck) decode(FrameKind.START_CAPTURE_ACK,
                "{\"run_id\":\"r\",\"accepted_source_ids\":[],\"dynamic_sources\":null}");
        assertEquals(List.of(), nullDynamic.dynamicSources());
    }

    @ParameterizedTest
    @ValueSource(strings = {"\"false\"", "1", "null"})
    void startCaptureAckRejectsNonBoolEventReads(String value) {
        String message = malformed(FrameKind.START_CAPTURE_ACK,
                "{\"run_id\":\"r\",\"accepted_source_ids\":[1],\"event_reads\":" + value + "}");
        assertTrue(message.contains("event_reads must be a bool"), message);
        assertTrue(message.startsWith("malformed START_CAPTURE_ACK payload"), message);
    }

    @Test
    void decodesRawSampleShapes() {
        RawSampleBatch batch = (RawSampleBatch) decode(FrameKind.RAW_SAMPLE_BATCH,
                "{\"run_id\":\"r\",\"node_id\":\"n\",\"batch_sequence_no\":0,\"samples\":["
                        + "{\"source_id\":7,\"sequence_no\":9,\"monotonic_ns\":99,\"value\":{\"type\":\"f64\",\"value\":12.5}},"
                        + "{\"source_id\":8,\"sequence_no\":1,\"monotonic_ns\":99,\"value\":{\"type\":\"i64\",\"value\":-3},"
                        + "\"wrap_count\":4,\"wrap_discontinuous\":true},"
                        + "{\"source_id\":9,\"sequence_no\":1,\"monotonic_ns\":99,\"value\":{\"type\":\"bytes\",\"value\":[0,255]}},"
                        + "{\"source_id\":10,\"sequence_no\":1,\"monotonic_ns\":99,\"value\":{\"type\":\"f64\",\"value\":3},"
                        + "\"wrap_count\":null}]}");
        List<RawSample> samples = batch.samples();
        assertEquals(new RawSample(7, 9, 99, new RawValue.F64(12.5), OptionalLong.empty(), false), samples.get(0));
        assertEquals(new RawSample(8, 1, 99, new RawValue.I64(-3), OptionalLong.of(4), true), samples.get(1));
        assertArrayEquals(new byte[] {0, (byte) 255}, ((RawValue.Bytes) samples.get(2).value()).value());
        assertThrows(WattchProtocolException.class, () -> samples.get(2).numericValue());
        assertEquals(3.0, samples.get(3).numericValue());
        assertEquals(OptionalLong.empty(), samples.get(3).wrapCount());
    }

    @Test
    void decodesEventsWithAndWithoutRead() {
        String event = "{\"event_id\":\"e\",\"run_id\":\"run-1\",\"node_id\":\"n\",\"monotonic_ns\":42,"
                + "\"kind\":\"TARGET_SPAWN\",\"labels\":{\"program\":\"p1\"}";
        EventBatch batch = (EventBatch) decode(FrameKind.EVENT_BATCH,
                "{\"run_id\":\"run-1\",\"node_id\":\"n\",\"batch_sequence_no\":3,\"events\":["
                        + event + ",\"read\":{\"batch_sequence_no\":7,\"read_start_ns\":100,\"read_end_ns\":130}}]}");
        Event withRead = batch.events().get(0);
        assertEquals(Optional.of(new EventRead(7, 100, 130)), withRead.read());
        assertEquals(Map.of("program", "p1"), withRead.labels());

        RecordEventAck noRead = (RecordEventAck) decode(FrameKind.RECORD_EVENT_ACK, "{\"event\":" + event + "}}");
        assertEquals(Optional.empty(), noRead.event().read());
        RecordEventAck nullRead = (RecordEventAck) decode(FrameKind.RECORD_EVENT_ACK,
                "{\"event\":" + event + ",\"read\":null}}");
        assertEquals(noRead, nullRead);
    }

    @Test
    void decodesStopAckAndError() {
        assertEquals(new StopCaptureAck("r", 3, 18),
                decode(FrameKind.STOP_CAPTURE_ACK, "{\"run_id\":\"r\",\"batches_sent\":3,\"samples_sent\":18}"));
        assertEquals(new ErrorMessage(3, "unknown source id 9"),
                decode(FrameKind.ERROR, "{\"code\":3,\"message\":\"unknown source id 9\"}"));
    }

    @Test
    void rejectsMalformedPayloads() {
        assertTrue(malformed(FrameKind.STOP_CAPTURE_ACK, "{not json").startsWith("invalid JSON payload for STOP_CAPTURE_ACK"));
        assertTrue(malformed(FrameKind.STOP_CAPTURE_ACK, "[]").contains("must be an object"));
        assertTrue(malformed(FrameKind.STOP_CAPTURE_ACK, "{\"run_id\":\"r\",\"batches_sent\":3}")
                .contains("missing field \"samples_sent\""));
        assertTrue(malformed(FrameKind.STOP_CAPTURE_ACK, "{\"run_id\":\"r\",\"batches_sent\":-1,\"samples_sent\":0}")
                .contains("unsigned 64-bit"));
        assertTrue(malformed(FrameKind.STOP_CAPTURE_ACK, "{\"run_id\":\"r\",\"batches_sent\":1.0,\"samples_sent\":0}")
                .contains("unsigned 64-bit"));
        assertTrue(malformed(FrameKind.STOP_CAPTURE_ACK,
                "{\"run_id\":\"r\",\"batches_sent\":18446744073709551615,\"samples_sent\":0}")
                .contains("Java long range"));
        assertTrue(malformed(FrameKind.STOP_CAPTURE_ACK, "{\"run_id\":null,\"batches_sent\":1,\"samples_sent\":0}")
                .contains("must not be null"));
        assertTrue(malformed(FrameKind.STOP_CAPTURE_ACK, "{\"run_id\":5,\"batches_sent\":1,\"samples_sent\":0}")
                .contains("run_id must be a string"));
        assertTrue(malformed(FrameKind.START_CAPTURE_ACK, "{\"run_id\":\"r\",\"accepted_source_ids\":[4294967296]}")
                .contains("unsigned 32-bit"));
        assertTrue(malformed(FrameKind.START_CAPTURE_ACK, "{\"run_id\":\"r\",\"accepted_source_ids\":[true]}")
                .contains("unsigned 32-bit"));
        assertTrue(malformed(FrameKind.ERROR, "{\"code\":\"3\",\"message\":\"m\"}").contains("unsigned 32-bit"));
        assertTrue(malformed(FrameKind.HELLO_RESPONSE, "{\"daemon_name\":\"d\",\"daemon_version\":\"1\","
                + "\"protocol_version\":\"0.4.0\",\"node_id\":\"n\",\"clock_instance_id\":\"c\","
                + "\"sources\":[" + DESCRIPTOR.replace("{\"domain\":\"package\"}", "{\"domain\":1}") + "]}")
                .contains("labels values must be strings"));
    }

    @Test
    void rejectsMalformedRawValues() {
        String prefix = "{\"run_id\":\"r\",\"node_id\":\"n\",\"batch_sequence_no\":0,\"samples\":[{\"source_id\":1,"
                + "\"sequence_no\":0,\"monotonic_ns\":0,";
        assertTrue(malformed(FrameKind.RAW_SAMPLE_BATCH, prefix + "\"value\":{\"type\":\"u8\",\"value\":1}}]}")
                .contains("unknown raw value type"));
        assertTrue(malformed(FrameKind.RAW_SAMPLE_BATCH,
                prefix + "\"value\":{\"type\":\"i64\",\"value\":9223372036854775808}}]}").contains("outside i64 range"));
        assertTrue(malformed(FrameKind.RAW_SAMPLE_BATCH, prefix + "\"value\":{\"type\":\"i64\",\"value\":1.5}}]}")
                .contains("must be an integer"));
        assertTrue(malformed(FrameKind.RAW_SAMPLE_BATCH, prefix + "\"value\":{\"type\":\"f64\",\"value\":\"1\"}}]}")
                .contains("must be a number"));
        assertTrue(malformed(FrameKind.RAW_SAMPLE_BATCH, prefix + "\"value\":{\"type\":\"f64\"}}]}")
                .contains("missing field \"value\""));
        assertTrue(malformed(FrameKind.RAW_SAMPLE_BATCH, prefix + "\"value\":{\"type\":\"bytes\",\"value\":[256]}}]}")
                .contains("0..255"));
        assertTrue(malformed(FrameKind.RAW_SAMPLE_BATCH,
                prefix + "\"value\":{\"type\":\"i64\",\"value\":1},\"wrap_discontinuous\":null}]}")
                .contains("wrap_discontinuous must be a bool"));
        assertTrue(malformed(FrameKind.RAW_SAMPLE_BATCH,
                prefix + "\"value\":{\"type\":\"i64\",\"value\":1},\"wrap_count\":-1}]}").contains("unsigned 64-bit"));
    }

    @Test
    void rejectsClientToDaemonKinds() {
        for (FrameKind kind : List.of(FrameKind.HELLO_REQUEST, FrameKind.START_CAPTURE, FrameKind.STOP_CAPTURE,
                FrameKind.RECORD_EVENT)) {
            assertTrue(malformed(kind, "{}").contains("for a client"));
        }
    }

    @Test
    void encodesRequestsWithPythonFieldRules() {
        assertEquals(Map.of("client_name", "jwattch", "client_version", "0.1.0", "protocol_version", "0.4.0"),
                parse(Messages.encodeHelloRequest("jwattch", "0.1.0")));
        assertEquals("{\"run_id\":\"run-1\",\"interval_ms\":10,\"source_ids\":[1]}",
                new String(Messages.encodeStartCapture("run-1", 10, List.of(1L), false, null), StandardCharsets.UTF_8));
        assertEquals("{\"run_id\":\"run-1\",\"interval_ms\":10,\"source_ids\":[1],\"event_reads\":true}",
                new String(Messages.encodeStartCapture("run-1", 10, List.of(1L), true, null), StandardCharsets.UTF_8));
        assertEquals(Map.of("run_id", "run-1", "interval_ms", 0L, "source_ids", List.of(), "event_reads", true,
                        "cgroup_path", "/wattch.slice/leaf"),
                parse(Messages.encodeStartCapture("run-1", 0, List.of(), true, "/wattch.slice/leaf")));
        assertEquals("{\"run_id\":\"r\"}", new String(Messages.encodeStopCapture("r"), StandardCharsets.UTF_8));
        // Compact with sorted keys, labels included, as pywattch's encode_record_event.
        assertEquals("{\"event_id\":\"target-spawn\",\"kind\":\"TARGET_SPAWN\",\"labels\":{\"a\":\"1\",\"program\":\"p1\"},"
                        + "\"run_id\":\"run-1\"}",
                new String(Messages.encodeRecordEvent("run-1", "target-spawn", "TARGET_SPAWN",
                        Map.of("program", "p1", "a", "1")), StandardCharsets.UTF_8));
    }

    private static Object parse(byte[] json) {
        return Json.parse(json);
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> asObject(String json) {
        return (Map<String, Object>) Json.parse(json);
    }
}
