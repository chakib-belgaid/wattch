package io.github.chakibbelgaid.wattch;

import java.math.BigInteger;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.OptionalDouble;
import java.util.OptionalLong;
import java.util.TreeMap;

/**
 * Typed protocol v0.4 JSON payloads, mirroring messages.rs and pywattch's
 * {@code _messages.py}: same field names, same optional-field rules.
 *
 * <p>Decoding is typed and strict: u32/u64 fields must be non-negative JSON
 * integers (u64 values above {@link Long#MAX_VALUE} are rejected because the
 * client stores them as {@code long}), {@code i64} raw values must be JSON
 * integers in range, and {@code f64} values must be finite.
 */
final class Messages {
    private static final long U32_MAX = 0xFFFF_FFFFL;

    private Messages() {}

    // -- encoding (client -> daemon) -------------------------------------------

    static byte[] encodeHelloRequest(String clientName, String clientVersion) {
        Map<String, Object> request = new LinkedHashMap<>();
        request.put("client_name", clientName);
        request.put("client_version", clientVersion);
        request.put("protocol_version", WattchClient.PROTOCOL_VERSION);
        return Json.writeUtf8(request);
    }

    /** {@code event_reads} is written only when true and {@code cgroup_path} only when non-null. */
    static byte[] encodeStartCapture(
            String runId, long intervalMs, List<Long> sourceIds, boolean eventReads, String cgroupPath) {
        Map<String, Object> request = new LinkedHashMap<>();
        request.put("run_id", runId);
        request.put("interval_ms", intervalMs);
        request.put("source_ids", new ArrayList<Object>(sourceIds));
        if (eventReads) {
            request.put("event_reads", true);
        }
        if (cgroupPath != null) {
            request.put("cgroup_path", cgroupPath);
        }
        return Json.writeUtf8(request);
    }

    static byte[] encodeStopCapture(String runId) {
        Map<String, Object> request = new LinkedHashMap<>();
        request.put("run_id", runId);
        return Json.writeUtf8(request);
    }

    /** Compact with sorted keys, like pywattch's {@code encode_record_event}. */
    static byte[] encodeRecordEvent(String runId, String eventId, String kind, Map<String, String> labels) {
        Map<String, Object> request = new TreeMap<>();
        request.put("run_id", runId);
        request.put("event_id", eventId);
        request.put("kind", kind);
        request.put("labels", new TreeMap<String, Object>(labels));
        return Json.writeUtf8(request);
    }

    // -- decoding (daemon -> client) -------------------------------------------

    /**
     * Decodes the payload of a daemon-to-client frame into its record:
     * {@link HelloResponse}, {@link StartCaptureAck}, {@link StopCaptureAck},
     * {@link RecordEventAck}, {@link RawSampleBatch}, {@link EventBatch} or
     * {@link ErrorMessage}.
     */
    static Object decode(FrameKind kind, byte[] payload) {
        Object data;
        try {
            data = Json.parse(payload);
        } catch (Json.JsonException e) {
            throw new WattchProtocolException("invalid JSON payload for " + kind + ": " + e.getMessage(), e);
        }
        try {
            switch (kind) {
                case HELLO_RESPONSE:
                    return helloResponse(object(data, "payload"));
                case START_CAPTURE_ACK:
                    return startCaptureAck(object(data, "payload"));
                case STOP_CAPTURE_ACK:
                    return stopCaptureAck(object(data, "payload"));
                case RECORD_EVENT_ACK:
                    return new RecordEventAck(event(requireObject(object(data, "payload"), "event")));
                case RAW_SAMPLE_BATCH:
                    return rawSampleBatch(object(data, "payload"));
                case EVENT_BATCH:
                    return eventBatch(object(data, "payload"));
                case ERROR: {
                    Map<String, Object> error = object(data, "payload");
                    return new ErrorMessage(requireU32(error, "code"), requireString(error, "message"));
                }
                default:
                    break;
            }
        } catch (Json.JsonException e) {
            throw new WattchProtocolException("malformed " + kind + " payload: " + e.getMessage(), e);
        }
        throw new WattchProtocolException("unexpected frame kind " + kind + " for a client");
    }

    private static HelloResponse helloResponse(Map<String, Object> data) {
        List<SourceDescriptor> sources = new ArrayList<>();
        for (Object source : requireArray(data, "sources")) {
            sources.add(sourceDescriptor(object(source, "sources[]")));
        }
        // An absent clock_instance_id decodes as "" (legacy v0.1); the client rejects it.
        String clockInstanceId = data.containsKey("clock_instance_id")
                ? requireString(data, "clock_instance_id")
                : "";
        return new HelloResponse(
                requireString(data, "daemon_name"),
                requireString(data, "daemon_version"),
                requireString(data, "protocol_version"),
                requireString(data, "node_id"),
                sources,
                clockInstanceId);
    }

    static SourceDescriptor sourceDescriptor(Map<String, Object> data) {
        return new SourceDescriptor(
                requireU32(data, "local_source_id"),
                requireString(data, "source_uid"),
                requireString(data, "node_id"),
                requireString(data, "backend"),
                requireString(data, "kind"),
                requireString(data, "unit"),
                requireString(data, "temporality"),
                requireString(data, "evidence_class"),
                requireString(data, "source_path"),
                requireString(data, "clock_domain"),
                requireString(data, "sampling_mode"),
                optionalString(data, "parent_source_uid"),
                optionalU64(data, "nominal_period_ns"),
                optionalF64(data, "max_value"),
                optionalF64(data, "resolution"),
                stringMap(data, "labels"));
    }

    private static StartCaptureAck startCaptureAck(Map<String, Object> data) {
        List<Long> accepted = new ArrayList<>();
        for (Object id : requireArray(data, "accepted_source_ids")) {
            accepted.add(u32(id, "accepted_source_ids[]"));
        }
        List<SourceDescriptor> dynamic = new ArrayList<>();
        for (Object source : optionalArray(data, "dynamic_sources")) {
            dynamic.add(sourceDescriptor(object(source, "dynamic_sources[]")));
        }
        return new StartCaptureAck(
                requireString(data, "run_id"), accepted, optionalBool(data, "event_reads"), dynamic);
    }

    private static StopCaptureAck stopCaptureAck(Map<String, Object> data) {
        return new StopCaptureAck(
                requireString(data, "run_id"),
                requireU64(data, "batches_sent"),
                requireU64(data, "samples_sent"));
    }

    private static RawSampleBatch rawSampleBatch(Map<String, Object> data) {
        List<RawSample> samples = new ArrayList<>();
        for (Object sample : requireArray(data, "samples")) {
            samples.add(rawSample(object(sample, "samples[]")));
        }
        return new RawSampleBatch(
                requireString(data, "run_id"),
                requireString(data, "node_id"),
                requireU64(data, "batch_sequence_no"),
                samples);
    }

    static RawSample rawSample(Map<String, Object> data) {
        return new RawSample(
                requireU32(data, "source_id"),
                requireU64(data, "sequence_no"),
                requireU64(data, "monotonic_ns"),
                rawValue(requireObject(data, "value")),
                optionalU64(data, "wrap_count"),
                optionalBool(data, "wrap_discontinuous"));
    }

    private static RawValue rawValue(Map<String, Object> data) {
        String type = requireString(data, "type");
        if (!data.containsKey("value")) {
            throw new Json.JsonException("missing field \"value\"");
        }
        Object value = data.get("value");
        switch (type) {
            case "f64":
                return new RawValue.F64(f64(value, "value"));
            case "i64":
                return new RawValue.I64(i64(value, "value"));
            case "bytes": {
                List<?> items = array(value, "value");
                byte[] bytes = new byte[items.size()];
                for (int i = 0; i < bytes.length; i++) {
                    Object item = items.get(i);
                    if (!(item instanceof Long) || (Long) item < 0 || (Long) item > 255) {
                        throw new Json.JsonException("bytes value items must be integers in 0..255");
                    }
                    bytes[i] = (byte) (long) (Long) item;
                }
                return new RawValue.Bytes(bytes);
            }
            default:
                throw new Json.JsonException("unknown raw value type \"" + type + "\"");
        }
    }

    private static EventBatch eventBatch(Map<String, Object> data) {
        List<Event> events = new ArrayList<>();
        for (Object event : requireArray(data, "events")) {
            events.add(event(object(event, "events[]")));
        }
        return new EventBatch(
                requireString(data, "run_id"),
                requireString(data, "node_id"),
                requireU64(data, "batch_sequence_no"),
                events);
    }

    static Event event(Map<String, Object> data) {
        // An absent key and a JSON null both mean "no read", as in Rust.
        Object read = data.get("read");
        Optional<EventRead> eventRead = Optional.empty();
        if (read != null) {
            Map<String, Object> readObject = object(read, "read");
            eventRead = Optional.of(new EventRead(
                    requireU64(readObject, "batch_sequence_no"),
                    requireU64(readObject, "read_start_ns"),
                    requireU64(readObject, "read_end_ns")));
        }
        return new Event(
                requireString(data, "event_id"),
                requireString(data, "run_id"),
                requireString(data, "node_id"),
                requireU64(data, "monotonic_ns"),
                requireString(data, "kind"),
                stringMap(data, "labels"),
                eventRead);
    }

    // -- typed field access ------------------------------------------------------

    private static Json.JsonException shape(String message) {
        return new Json.JsonException(message);
    }

    @SuppressWarnings("unchecked")
    private static Map<String, Object> object(Object value, String field) {
        if (!(value instanceof Map)) {
            throw shape(field + " must be an object");
        }
        return (Map<String, Object>) value;
    }

    private static List<?> array(Object value, String field) {
        if (!(value instanceof List)) {
            throw shape(field + " must be an array");
        }
        return (List<?>) value;
    }

    private static Object require(Map<String, Object> data, String key) {
        if (!data.containsKey(key)) {
            throw shape("missing field \"" + key + "\"");
        }
        Object value = data.get(key);
        if (value == null) {
            throw shape("field \"" + key + "\" must not be null");
        }
        return value;
    }

    private static Map<String, Object> requireObject(Map<String, Object> data, String key) {
        return object(require(data, key), key);
    }

    private static List<?> requireArray(Map<String, Object> data, String key) {
        return array(require(data, key), key);
    }

    /** Absent or null means an empty list. */
    private static List<?> optionalArray(Map<String, Object> data, String key) {
        Object value = data.get(key);
        return value == null ? List.of() : array(value, key);
    }

    private static String requireString(Map<String, Object> data, String key) {
        Object value = require(data, key);
        if (!(value instanceof String)) {
            throw shape(key + " must be a string");
        }
        return (String) value;
    }

    /** Absent or null means empty. */
    private static Optional<String> optionalString(Map<String, Object> data, String key) {
        Object value = data.get(key);
        if (value == null) {
            return Optional.empty();
        }
        if (!(value instanceof String)) {
            throw shape(key + " must be a string or null");
        }
        return Optional.of((String) value);
    }

    /** An absent key means false; a present value must be a JSON bool (null is rejected). */
    private static boolean optionalBool(Map<String, Object> data, String key) {
        if (!data.containsKey(key)) {
            return false;
        }
        Object value = data.get(key);
        if (!(value instanceof Boolean)) {
            throw shape(key + " must be a bool, got " + Json.write(value));
        }
        return (Boolean) value;
    }

    private static long requireU64(Map<String, Object> data, String key) {
        return u64(require(data, key), key);
    }

    private static long requireU32(Map<String, Object> data, String key) {
        return u32(require(data, key), key);
    }

    /** Absent or null means empty. */
    private static OptionalLong optionalU64(Map<String, Object> data, String key) {
        Object value = data.get(key);
        return value == null ? OptionalLong.empty() : OptionalLong.of(u64(value, key));
    }

    /** Absent or null means empty. */
    private static OptionalDouble optionalF64(Map<String, Object> data, String key) {
        Object value = data.get(key);
        return value == null ? OptionalDouble.empty() : OptionalDouble.of(f64(value, key));
    }

    static long u64(Object value, String field) {
        if (value instanceof Long && (Long) value >= 0) {
            return (Long) value;
        }
        if (value instanceof BigInteger && ((BigInteger) value).signum() > 0) {
            throw shape(field + " exceeds the Java long range of this client");
        }
        throw shape(field + " must be an unsigned 64-bit integer");
    }

    static long u32(Object value, String field) {
        if (value instanceof Long && (Long) value >= 0 && (Long) value <= U32_MAX) {
            return (Long) value;
        }
        throw shape(field + " must be an unsigned 32-bit integer");
    }

    private static long i64(Object value, String field) {
        if (value instanceof Long) {
            return (Long) value;
        }
        if (value instanceof BigInteger) {
            throw shape("integer raw sample value is outside i64 range");
        }
        throw shape(field + " must be an integer for type i64");
    }

    private static double f64(Object value, String field) {
        double result;
        if (value instanceof Double) {
            result = (Double) value;
        } else if (value instanceof Long) {
            result = (Long) value;
        } else if (value instanceof BigInteger) {
            result = ((BigInteger) value).doubleValue();
        } else {
            throw shape(field + " must be a number");
        }
        if (!Double.isFinite(result)) {
            throw shape(field + " must be finite");
        }
        return result;
    }

    /** Absent or null means empty (as pywattch); values must be strings. */
    private static Map<String, String> stringMap(Map<String, Object> data, String key) {
        Object value = data.get(key);
        if (value == null) {
            return Map.of();
        }
        Map<String, String> result = new TreeMap<>();
        for (Map.Entry<String, Object> entry : object(value, key).entrySet()) {
            if (!(entry.getValue() instanceof String)) {
                throw shape(key + " values must be strings");
            }
            result.put(entry.getKey(), (String) entry.getValue());
        }
        return result;
    }
}
