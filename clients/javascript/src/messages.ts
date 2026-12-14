/**
 * Typed protocol v0 messages (JSON payloads), mirroring messages.rs and
 * pywattch's _messages.py.
 *
 * Wire field names are snake_case; decoded objects use camelCase. Integer
 * representation is fixed by protocol type:
 *
 *   u32 (source ids, error code)          -> number
 *   u64 (sequence numbers, ns, counts)    -> bigint, always
 *   i64 raw sample value                  -> bigint
 *   f64 (raw sample value, max_value...)  -> number
 *
 * so no protocol integer is ever rounded through binary64.
 */

import { WattchProtocolError } from "./errors.js";
import { FrameKind, frameKindName } from "./frames.js";
import { parseJson, stringifyJson, type JsonValue } from "./json.js";

export const PROTOCOL_VERSION = "0.4.0";

export interface SourceDescriptor {
  readonly localSourceId: number;
  readonly sourceUid: string;
  readonly nodeId: string;
  readonly backend: string;
  readonly kind: string;
  readonly unit: string;
  readonly temporality: string;
  readonly evidenceClass: string;
  readonly sourcePath: string;
  readonly clockDomain: string;
  readonly samplingMode: string;
  readonly parentSourceUid: string | null;
  readonly nominalPeriodNs: bigint | null;
  readonly maxValue: number | null;
  readonly resolution: number | null;
  readonly labels: Readonly<Record<string, string>>;
}

/** `number` for an f64 value, `bigint` for an i64 value, bytes otherwise. */
export type RawValue = number | bigint | Uint8Array;

export interface RawSample {
  readonly sourceId: number;
  readonly sequenceNo: bigint;
  readonly monotonicNs: bigint;
  readonly value: RawValue;
  /** Daemon-tracked wrap count of a bounded cumulative counter, if reported. */
  readonly wrapCount: bigint | null;
  /** The daemon's wrap guard may have missed wraps (suspend or overrun). */
  readonly wrapDiscontinuous: boolean;
}

export interface RawSampleBatch {
  readonly runId: string;
  readonly nodeId: string;
  readonly batchSequenceNo: bigint;
  readonly samples: readonly RawSample[];
}

/** The raw batch the daemon read at an event, and the bracket around it. */
export interface EventRead {
  readonly batchSequenceNo: bigint;
  readonly readStartNs: bigint;
  readonly readEndNs: bigint;
}

export interface Event {
  readonly eventId: string;
  readonly runId: string;
  readonly nodeId: string;
  readonly monotonicNs: bigint;
  readonly kind: string;
  readonly labels: Readonly<Record<string, string>>;
  readonly read: EventRead | null;
}

export interface EventBatch {
  readonly runId: string;
  readonly nodeId: string;
  readonly batchSequenceNo: bigint;
  readonly events: readonly Event[];
}

export interface RecordEventAck {
  readonly event: Event;
}

export interface HelloResponse {
  readonly daemonName: string;
  readonly daemonVersion: string;
  readonly protocolVersion: string;
  readonly nodeId: string;
  readonly sources: readonly SourceDescriptor[];
  /** Empty only when decoding a legacy v0.1 response. */
  readonly clockInstanceId: string;
}

export interface StartCaptureAck {
  readonly runId: string;
  readonly acceptedSourceIds: readonly number[];
  /** True only when the daemon granted event reads. */
  readonly eventReads: boolean;
  readonly dynamicSources: readonly SourceDescriptor[];
}

export interface StopCaptureAck {
  readonly runId: string;
  readonly batchesSent: bigint;
  readonly samplesSent: bigint;
}

export interface ErrorMessage {
  readonly code: number;
  readonly message: string;
}

/** A decoded daemon-to-client frame. */
export type DaemonMessage =
  | { readonly kind: typeof FrameKind.HELLO_RESPONSE; readonly value: HelloResponse }
  | { readonly kind: typeof FrameKind.START_CAPTURE_ACK; readonly value: StartCaptureAck }
  | { readonly kind: typeof FrameKind.STOP_CAPTURE_ACK; readonly value: StopCaptureAck }
  | { readonly kind: typeof FrameKind.RECORD_EVENT_ACK; readonly value: RecordEventAck }
  | { readonly kind: typeof FrameKind.RAW_SAMPLE_BATCH; readonly value: RawSampleBatch }
  | { readonly kind: typeof FrameKind.EVENT_BATCH; readonly value: EventBatch }
  | { readonly kind: typeof FrameKind.ERROR; readonly value: ErrorMessage };

/** The numeric value of a sample, for arithmetic; bytes samples have none. */
export function numericValue(sample: RawSample): number {
  if (sample.value instanceof Uint8Array) {
    throw new WattchProtocolError("bytes sample has no numeric value");
  }
  return Number(sample.value);
}

// -- encoding (client -> daemon) ----------------------------------------------

function encodeJson(value: unknown): Buffer {
  return Buffer.from(stringifyJson(value), "utf8");
}

export function encodeHelloRequest(clientName: string, clientVersion: string): Buffer {
  return encodeJson({
    client_name: clientName,
    client_version: clientVersion,
    protocol_version: PROTOCOL_VERSION,
  });
}

export interface StartCaptureRequest {
  readonly runId: string;
  readonly intervalMs: number;
  readonly sourceIds: readonly number[];
  readonly eventReads?: boolean;
  readonly cgroupPath?: string | undefined;
}

/** `event_reads` is written only when true and `cgroup_path` only when given. */
export function encodeStartCapture(request: StartCaptureRequest): Buffer {
  const wire: Record<string, unknown> = {
    run_id: request.runId,
    interval_ms: request.intervalMs,
    source_ids: [...request.sourceIds],
  };
  if (request.eventReads === true) wire.event_reads = true;
  if (request.cgroupPath !== undefined) wire.cgroup_path = request.cgroupPath;
  return encodeJson(wire);
}

export function encodeStopCapture(runId: string): Buffer {
  return encodeJson({ run_id: runId });
}

/** Compact JSON with sorted keys, like pywattch's encoder. */
export function encodeRecordEvent(
  runId: string,
  eventId: string,
  kind: string,
  labels: Readonly<Record<string, string>> = {},
): Buffer {
  // Object.fromEntries defines own properties, so a "__proto__" label stays a
  // label instead of hitting the prototype setter.
  const sortedLabels: Record<string, string> = Object.fromEntries(
    Object.keys(labels)
      .sort()
      .map((key) => [key, labels[key] as string]),
  );
  return encodeJson({ event_id: eventId, kind, labels: sortedLabels, run_id: runId });
}

// -- decoding (daemon -> client) ----------------------------------------------

/** A payload field had the wrong shape; reported as "malformed <KIND> payload". */
class FieldError extends Error {}

type JsonObject = { [key: string]: JsonValue };

const U32_LIMIT = 2n ** 32n;
const U64_LIMIT = 2n ** 64n;
const I64_MIN = -(2n ** 63n);
const I64_LIMIT = 2n ** 63n;

function isObject(value: JsonValue | undefined): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function object(value: JsonValue | undefined, path: string): JsonObject {
  if (!isObject(value)) throw new FieldError(`${path} must be an object`);
  return value;
}

function field(data: JsonObject, key: string, path: string): JsonValue {
  const value = data[key];
  if (value === undefined) throw new FieldError(`missing field ${join(path, key)}`);
  return value;
}

function join(path: string, key: string): string {
  return path === "" ? key : `${path}.${key}`;
}

function str(data: JsonObject, key: string, path: string): string {
  const value = field(data, key, path);
  if (typeof value !== "string") throw new FieldError(`${join(path, key)} must be a string`);
  return value;
}

function optStr(data: JsonObject, key: string, path: string): string | null {
  const value = data[key];
  if (value === undefined || value === null) return null;
  if (typeof value !== "string") throw new FieldError(`${join(path, key)} must be a string`);
  return value;
}

function uintValue(value: JsonValue, bits: 32 | 64, name: string): bigint {
  const limit = bits === 32 ? U32_LIMIT : U64_LIMIT;
  if (typeof value !== "bigint" || value < 0n || value >= limit) {
    throw new FieldError(`${name} must be an unsigned ${bits}-bit integer`);
  }
  return value;
}

function u32(data: JsonObject, key: string, path: string): number {
  return Number(uintValue(field(data, key, path), 32, join(path, key)));
}

function u64(data: JsonObject, key: string, path: string): bigint {
  return uintValue(field(data, key, path), 64, join(path, key));
}

function optU64(data: JsonObject, key: string, path: string): bigint | null {
  const value = data[key];
  if (value === undefined || value === null) return null;
  return uintValue(value, 64, join(path, key));
}

function optF64(data: JsonObject, key: string, path: string): number | null {
  const value = data[key];
  if (value === undefined || value === null) return null;
  if (typeof value === "number") return value;
  if (typeof value === "bigint") return Number(value);
  throw new FieldError(`${join(path, key)} must be a number`);
}

/** An optional protocol bool: absent means false, and only a JSON bool is accepted. */
function optBool(data: JsonObject, key: string, path: string): boolean {
  const value = data[key];
  if (value === undefined) return false;
  if (typeof value !== "boolean") throw new FieldError(`${join(path, key)} must be a bool`);
  return value;
}

function array(data: JsonObject, key: string, path: string): JsonValue[] {
  const value = field(data, key, path);
  if (!Array.isArray(value)) throw new FieldError(`${join(path, key)} must be a list`);
  return value;
}

/** Absent or null labels mean none; otherwise a string-to-string map. */
function labels(data: JsonObject, key: string, path: string): Record<string, string> {
  const value = data[key];
  if (value === undefined || value === null) return {};
  if (!isObject(value)) throw new FieldError(`${join(path, key)} must be a mapping`);
  const entries = Object.entries(value);
  for (const [, item] of entries) {
    if (typeof item !== "string") {
      throw new FieldError(`${join(path, key)} values must be strings`);
    }
  }
  // Own-property construction: a "__proto__" label name round-trips unchanged.
  return Object.fromEntries(entries) as Record<string, string>;
}

function decodeSourceDescriptor(value: JsonValue | undefined, path: string): SourceDescriptor {
  const data = object(value, path);
  return {
    localSourceId: u32(data, "local_source_id", path),
    sourceUid: str(data, "source_uid", path),
    nodeId: str(data, "node_id", path),
    backend: str(data, "backend", path),
    kind: str(data, "kind", path),
    unit: str(data, "unit", path),
    temporality: str(data, "temporality", path),
    evidenceClass: str(data, "evidence_class", path),
    sourcePath: str(data, "source_path", path),
    clockDomain: str(data, "clock_domain", path),
    samplingMode: str(data, "sampling_mode", path),
    parentSourceUid: optStr(data, "parent_source_uid", path),
    nominalPeriodNs: optU64(data, "nominal_period_ns", path),
    maxValue: optF64(data, "max_value", path),
    resolution: optF64(data, "resolution", path),
    labels: labels(data, "labels", path),
  };
}

function decodeSources(values: JsonValue[], path: string): SourceDescriptor[] {
  return values.map((item, index) => decodeSourceDescriptor(item, `${path}[${index}]`));
}

function decodeRawValue(value: JsonValue | undefined, path: string): RawValue {
  const data = object(value, path);
  const type = data.type;
  const raw = field(data, "value", path);
  if (type === "f64") {
    if (typeof raw === "number") return raw;
    if (typeof raw === "bigint") return Number(raw);
    throw new FieldError(`${path}.value must be a number for type f64`);
  }
  if (type === "i64") {
    if (typeof raw !== "bigint") {
      throw new FieldError(`${path}.value must be an integer for type i64`);
    }
    if (raw < I64_MIN || raw >= I64_LIMIT) {
      throw new FieldError("integer raw sample value is outside i64 range");
    }
    return raw;
  }
  if (type === "bytes") {
    if (!Array.isArray(raw)) throw new FieldError(`${path}.value must be a list of bytes`);
    return Uint8Array.from(raw, (byte) => {
      if (typeof byte !== "bigint" || byte < 0n || byte > 255n) {
        throw new FieldError(`${path}.value must be a list of bytes`);
      }
      return Number(byte);
    });
  }
  throw new FieldError(`unknown raw value type ${JSON.stringify(type ?? null)}`);
}

function decodeRawSample(value: JsonValue | undefined, path: string): RawSample {
  const data = object(value, path);
  return {
    sourceId: u32(data, "source_id", path),
    sequenceNo: u64(data, "sequence_no", path),
    monotonicNs: u64(data, "monotonic_ns", path),
    value: decodeRawValue(data.value, `${path}.value`),
    wrapCount: optU64(data, "wrap_count", path),
    wrapDiscontinuous: optBool(data, "wrap_discontinuous", path),
  };
}

function decodeRawSampleBatch(data: JsonObject): RawSampleBatch {
  return {
    runId: str(data, "run_id", ""),
    nodeId: str(data, "node_id", ""),
    batchSequenceNo: u64(data, "batch_sequence_no", ""),
    samples: array(data, "samples", "").map((item, index) =>
      decodeRawSample(item, `samples[${index}]`),
    ),
  };
}

function decodeEventRead(value: JsonValue | undefined, path: string): EventRead {
  const data = object(value, path);
  return {
    batchSequenceNo: u64(data, "batch_sequence_no", path),
    readStartNs: u64(data, "read_start_ns", path),
    readEndNs: u64(data, "read_end_ns", path),
  };
}

function decodeEvent(value: JsonValue | undefined, path: string): Event {
  const data = object(value, path);
  const read = data.read;
  return {
    eventId: str(data, "event_id", path),
    runId: str(data, "run_id", path),
    nodeId: str(data, "node_id", path),
    monotonicNs: u64(data, "monotonic_ns", path),
    kind: str(data, "kind", path),
    labels: labels(data, "labels", path),
    // An absent key and a JSON null both mean "no read", as in Rust.
    read: read === undefined || read === null ? null : decodeEventRead(read, `${path}.read`),
  };
}

function decodeEventBatch(data: JsonObject): EventBatch {
  return {
    runId: str(data, "run_id", ""),
    nodeId: str(data, "node_id", ""),
    batchSequenceNo: u64(data, "batch_sequence_no", ""),
    events: array(data, "events", "").map((item, index) => decodeEvent(item, `events[${index}]`)),
  };
}

function decodeHelloResponse(data: JsonObject): HelloResponse {
  const clockInstanceId = data.clock_instance_id;
  if (clockInstanceId !== undefined && typeof clockInstanceId !== "string") {
    throw new FieldError("clock_instance_id must be a string");
  }
  return {
    daemonName: str(data, "daemon_name", ""),
    daemonVersion: str(data, "daemon_version", ""),
    protocolVersion: str(data, "protocol_version", ""),
    nodeId: str(data, "node_id", ""),
    sources: decodeSources(array(data, "sources", ""), "sources"),
    clockInstanceId: clockInstanceId ?? "",
  };
}

function decodeStartCaptureAck(data: JsonObject): StartCaptureAck {
  const rawDynamic = data.dynamic_sources;
  let dynamicSources: SourceDescriptor[];
  if (rawDynamic === undefined || rawDynamic === null) {
    dynamicSources = [];
  } else if (Array.isArray(rawDynamic)) {
    dynamicSources = decodeSources(rawDynamic, "dynamic_sources");
  } else {
    throw new FieldError("dynamic_sources must be a list");
  }
  return {
    runId: str(data, "run_id", ""),
    acceptedSourceIds: array(data, "accepted_source_ids", "").map((item) =>
      Number(uintValue(item, 32, "accepted_source_id")),
    ),
    eventReads: optBool(data, "event_reads", ""),
    dynamicSources,
  };
}

const UTF8 = new TextDecoder("utf-8", { fatal: true });

/** Decode one daemon-to-client payload; every failure is a WattchProtocolError. */
export function decodePayload(kind: FrameKind, payload: Uint8Array): DaemonMessage {
  const name = frameKindName(kind);
  let parsed: JsonValue;
  try {
    parsed = parseJson(UTF8.decode(payload));
  } catch (error) {
    throw new WattchProtocolError(
      `invalid JSON payload for ${name}: ${(error as Error).message}`,
      { cause: error },
    );
  }
  try {
    const data = object(parsed, "payload");
    switch (kind) {
      case FrameKind.HELLO_RESPONSE:
        return { kind, value: decodeHelloResponse(data) };
      case FrameKind.START_CAPTURE_ACK:
        return { kind, value: decodeStartCaptureAck(data) };
      case FrameKind.STOP_CAPTURE_ACK:
        return {
          kind,
          value: {
            runId: str(data, "run_id", ""),
            batchesSent: u64(data, "batches_sent", ""),
            samplesSent: u64(data, "samples_sent", ""),
          },
        };
      case FrameKind.RECORD_EVENT_ACK:
        return { kind, value: { event: decodeEvent(field(data, "event", ""), "event") } };
      case FrameKind.RAW_SAMPLE_BATCH:
        return { kind, value: decodeRawSampleBatch(data) };
      case FrameKind.EVENT_BATCH:
        return { kind, value: decodeEventBatch(data) };
      case FrameKind.ERROR:
        return { kind, value: { code: u32(data, "code", ""), message: str(data, "message", "") } };
      default:
        break;
    }
  } catch (error) {
    if (error instanceof FieldError) {
      throw new WattchProtocolError(`malformed ${name} payload: ${error.message}`);
    }
    throw error;
  }
  throw new WattchProtocolError(`unexpected frame kind ${name} for a client`);
}
