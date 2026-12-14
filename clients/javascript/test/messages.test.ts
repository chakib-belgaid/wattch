import assert from "node:assert/strict";
import { test } from "node:test";

import { WattchProtocolError } from "../src/errors.js";
import { FrameKind } from "../src/frames.js";
import { parseJson, stringifyJson } from "../src/json.js";
import {
  decodePayload,
  encodeHelloRequest,
  encodeRecordEvent,
  encodeStartCapture,
  encodeStopCapture,
  numericValue,
  PROTOCOL_VERSION,
  type RawSampleBatch,
} from "../src/messages.js";

const ABOVE_2_53 = "9007199254740993"; // 2^53 + 1: Number() would round it to 2^53
const U64_MAX = "18446744073709551615";

function protocolError(pattern: RegExp): (error: unknown) => boolean {
  return (error) => error instanceof WattchProtocolError && pattern.test(error.message);
}

function decodeText(kind: FrameKind, text: string) {
  return decodePayload(kind, Buffer.from(text, "utf8"));
}

function batch(text: string): RawSampleBatch {
  const message = decodeText(FrameKind.RAW_SAMPLE_BATCH, text);
  assert.equal(message.kind, FrameKind.RAW_SAMPLE_BATCH);
  return message.value as RawSampleBatch;
}

function sampleJson(fields: string): string {
  return `{"run_id":"r","node_id":"n","batch_sequence_no":0,"samples":[{${fields}}]}`;
}

const DESCRIPTOR = {
  local_source_id: 1,
  source_uid: "det://n/cpu/package/0/energy",
  node_id: "n",
  backend: "deterministic",
  kind: "CPU_PACKAGE_ENERGY",
  unit: "JOULE",
  temporality: "CUMULATIVE",
  evidence_class: "RAW_HARDWARE_COUNTER",
  source_path: "cpu/package/0/energy",
  parent_source_uid: null,
  clock_domain: "monotonic",
  sampling_mode: "SYNTHETIC",
  nominal_period_ns: 10000000,
  max_value: 262143328850.0,
  resolution: 0.000001,
  labels: { domain: "package" },
};

test("protocol version is 0.4.0", () => {
  assert.equal(PROTOCOL_VERSION, "0.4.0");
});

test("decodes a HelloResponse with camelCase fields", () => {
  const message = decodeText(
    FrameKind.HELLO_RESPONSE,
    JSON.stringify({
      daemon_name: "wattch-testd",
      daemon_version: "0.4.0",
      protocol_version: "0.4.0",
      node_id: "n",
      clock_instance_id: "clock-1",
      sources: [DESCRIPTOR, { ...DESCRIPTOR, local_source_id: 2, labels: null, max_value: 5 }],
    }),
  );
  assert.equal(message.kind, FrameKind.HELLO_RESPONSE);
  const hello = message.value;
  assert.equal(hello.daemonName, "wattch-testd");
  assert.equal(hello.clockInstanceId, "clock-1");
  assert.deepEqual(hello.sources[0], {
    localSourceId: 1,
    sourceUid: "det://n/cpu/package/0/energy",
    nodeId: "n",
    backend: "deterministic",
    kind: "CPU_PACKAGE_ENERGY",
    unit: "JOULE",
    temporality: "CUMULATIVE",
    evidenceClass: "RAW_HARDWARE_COUNTER",
    sourcePath: "cpu/package/0/energy",
    clockDomain: "monotonic",
    samplingMode: "SYNTHETIC",
    parentSourceUid: null,
    nominalPeriodNs: 10000000n,
    maxValue: 262143328850,
    resolution: 0.000001,
    labels: { domain: "package" },
  });
  // Null labels mean none; an integer literal is accepted for an f64 field.
  assert.deepEqual(hello.sources[1]?.labels, {});
  assert.equal(hello.sources[1]?.maxValue, 5);
});

test("a legacy HelloResponse without clock_instance_id decodes as empty", () => {
  const message = decodeText(
    FrameKind.HELLO_RESPONSE,
    '{"daemon_name":"d","daemon_version":"0","protocol_version":"0.1.0","node_id":"n","sources":[]}',
  );
  assert.equal(message.kind, FrameKind.HELLO_RESPONSE);
  assert.equal(message.value.clockInstanceId, "");
});

test("descriptor fields are type-checked", () => {
  assert.throws(
    () =>
      decodeText(
        FrameKind.HELLO_RESPONSE,
        JSON.stringify({
          daemon_name: "d",
          daemon_version: "0",
          protocol_version: "0.4.0",
          node_id: "n",
          clock_instance_id: "c",
          sources: [{ ...DESCRIPTOR, unit: 7 }],
        }),
      ),
    protocolError(/malformed HELLO_RESPONSE payload: sources\[0\]\.unit must be a string/),
  );
  assert.throws(
    () =>
      decodeText(
        FrameKind.HELLO_RESPONSE,
        JSON.stringify({
          daemon_name: "d",
          daemon_version: "0",
          protocol_version: "0.4.0",
          node_id: "n",
          clock_instance_id: "c",
          sources: [{ ...DESCRIPTOR, local_source_id: 2 ** 32 }],
        }),
      ),
    protocolError(/local_source_id must be an unsigned 32-bit integer/),
  );
});

test("StartCaptureAck optional fields follow the absent/false rules", () => {
  const plain = decodeText(
    FrameKind.START_CAPTURE_ACK,
    '{"run_id":"r","accepted_source_ids":[1,2]}',
  );
  assert.deepEqual(plain.value, {
    runId: "r",
    acceptedSourceIds: [1, 2],
    eventReads: false,
    dynamicSources: [],
  });
  const withNull = decodeText(
    FrameKind.START_CAPTURE_ACK,
    '{"run_id":"r","accepted_source_ids":[],"event_reads":true,"dynamic_sources":null}',
  );
  assert.deepEqual(withNull.value, {
    runId: "r",
    acceptedSourceIds: [],
    eventReads: true,
    dynamicSources: [],
  });
  assert.throws(
    () =>
      decodeText(
        FrameKind.START_CAPTURE_ACK,
        '{"run_id":"r","accepted_source_ids":[],"event_reads":1}',
      ),
    protocolError(/event_reads must be a bool/),
  );
  assert.throws(
    () =>
      decodeText(
        FrameKind.START_CAPTURE_ACK,
        '{"run_id":"r","accepted_source_ids":[],"dynamic_sources":{}}',
      ),
    protocolError(/dynamic_sources must be a list/),
  );
});

test("raw values decode by type: f64 number, i64 bigint, bytes", () => {
  const decoded = batch(
    '{"run_id":"r","node_id":"n","batch_sequence_no":3,"samples":[' +
      '{"source_id":1,"sequence_no":0,"monotonic_ns":5,"value":{"type":"f64","value":1.5}},' +
      '{"source_id":2,"sequence_no":0,"monotonic_ns":5,"value":{"type":"i64","value":-7}},' +
      '{"source_id":3,"sequence_no":0,"monotonic_ns":5,"value":{"type":"bytes","value":[0,255]}}]}',
  );
  assert.equal(decoded.batchSequenceNo, 3n);
  assert.deepEqual(
    decoded.samples.map((sample) => sample.value),
    [1.5, -7n, Uint8Array.from([0, 255])],
  );
  assert.equal(numericValue(decoded.samples[1]!), -7);
  assert.throws(() => numericValue(decoded.samples[2]!), protocolError(/no numeric value/));
});

test("wrap fields are optional with strict types", () => {
  const plain = batch(sampleJson('"source_id":1,"sequence_no":0,"monotonic_ns":1,"value":{"type":"i64","value":1}'));
  assert.equal(plain.samples[0]?.wrapCount, null);
  assert.equal(plain.samples[0]?.wrapDiscontinuous, false);
  const wrapped = batch(
    sampleJson(
      '"source_id":1,"sequence_no":0,"monotonic_ns":1,"value":{"type":"i64","value":1},' +
        '"wrap_count":4,"wrap_discontinuous":true',
    ),
  );
  assert.equal(wrapped.samples[0]?.wrapCount, 4n);
  assert.equal(wrapped.samples[0]?.wrapDiscontinuous, true);
  assert.throws(
    () =>
      batch(
        sampleJson(
          '"source_id":1,"sequence_no":0,"monotonic_ns":1,"value":{"type":"i64","value":1},"wrap_count":true',
        ),
      ),
    protocolError(/wrap_count must be an unsigned 64-bit integer/),
  );
  assert.throws(
    () =>
      batch(
        sampleJson(
          '"source_id":1,"sequence_no":0,"monotonic_ns":1,"value":{"type":"i64","value":1},"wrap_discontinuous":1',
        ),
      ),
    protocolError(/wrap_discontinuous must be a bool/),
  );
});

test("u64 and i64 fields above 2^53 decode exactly as bigint", () => {
  const decoded = batch(
    `{"run_id":"r","node_id":"n","batch_sequence_no":${U64_MAX},"samples":[` +
      `{"source_id":1,"sequence_no":${ABOVE_2_53},"monotonic_ns":${ABOVE_2_53},` +
      `"value":{"type":"i64","value":${ABOVE_2_53}},"wrap_count":${U64_MAX}}]}`,
  );
  const sample = decoded.samples[0]!;
  assert.equal(decoded.batchSequenceNo, 18446744073709551615n);
  assert.equal(sample.monotonicNs, 9007199254740993n);
  assert.equal(sample.sequenceNo, 9007199254740993n);
  assert.equal(sample.value, 9007199254740993n);
  assert.equal(sample.wrapCount, 18446744073709551615n);
  // The plain parser would have lost the low bit.
  assert.equal(JSON.parse(ABOVE_2_53), 9007199254740992);
});

test("integer fields reject out-of-range, negative and non-integer numbers", () => {
  const cases: Array<[string, RegExp]> = [
    ['"monotonic_ns":18446744073709551616', /monotonic_ns must be an unsigned 64-bit integer/],
    ['"monotonic_ns":-1', /monotonic_ns must be an unsigned 64-bit integer/],
    ['"monotonic_ns":1.5', /monotonic_ns must be an unsigned 64-bit integer/],
    ['"monotonic_ns":1e3', /monotonic_ns must be an unsigned 64-bit integer/],
    ['"monotonic_ns":"5"', /monotonic_ns must be an unsigned 64-bit integer/],
  ];
  for (const [field, pattern] of cases) {
    assert.throws(
      () =>
        batch(sampleJson(`"source_id":1,"sequence_no":0,${field},"value":{"type":"i64","value":1}`)),
      protocolError(pattern),
    );
  }
  assert.throws(
    () =>
      batch(
        sampleJson(
          '"source_id":1,"sequence_no":0,"monotonic_ns":1,"value":{"type":"i64","value":9223372036854775808}',
        ),
      ),
    protocolError(/outside i64 range/),
  );
  assert.throws(
    () =>
      batch(
        sampleJson('"source_id":1,"sequence_no":0,"monotonic_ns":1,"value":{"type":"i64","value":1.5}'),
      ),
    protocolError(/must be an integer for type i64/),
  );
  assert.throws(
    () =>
      batch(sampleJson('"source_id":4294967296,"sequence_no":0,"monotonic_ns":1,"value":{"type":"i64","value":1}')),
    protocolError(/source_id must be an unsigned 32-bit integer/),
  );
});

test("unknown raw value types and bad bytes are rejected", () => {
  assert.throws(
    () => batch(sampleJson('"source_id":1,"sequence_no":0,"monotonic_ns":1,"value":{"type":"u8","value":1}')),
    protocolError(/unknown raw value type "u8"/),
  );
  assert.throws(
    () =>
      batch(sampleJson('"source_id":1,"sequence_no":0,"monotonic_ns":1,"value":{"type":"bytes","value":[256]}')),
    protocolError(/list of bytes/),
  );
});

test("event read: absent and null both mean no read", () => {
  const event = (extra: string): string =>
    `{"run_id":"r","node_id":"n","batch_sequence_no":0,"events":[{"event_id":"e","run_id":"r",` +
    `"node_id":"n","monotonic_ns":${ABOVE_2_53},"kind":"K"${extra}}]}`;
  for (const extra of ["", ',"read":null']) {
    const message = decodeText(FrameKind.EVENT_BATCH, event(extra));
    assert.equal(message.kind, FrameKind.EVENT_BATCH);
    assert.equal(message.value.events[0]?.read, null);
    assert.deepEqual(message.value.events[0]?.labels, {});
    assert.equal(message.value.events[0]?.monotonicNs, 9007199254740993n);
  }
  const withRead = decodeText(
    FrameKind.EVENT_BATCH,
    event(',"labels":{"tag":"x"},"read":{"batch_sequence_no":2,"read_start_ns":10,"read_end_ns":11}'),
  );
  assert.equal(withRead.kind, FrameKind.EVENT_BATCH);
  assert.deepEqual(withRead.value.events[0]?.read, {
    batchSequenceNo: 2n,
    readStartNs: 10n,
    readEndNs: 11n,
  });
  assert.deepEqual(withRead.value.events[0]?.labels, { tag: "x" });
});

test("acks and errors decode", () => {
  const stop = decodeText(
    FrameKind.STOP_CAPTURE_ACK,
    `{"run_id":"r","batches_sent":${ABOVE_2_53},"samples_sent":0}`,
  );
  assert.deepEqual(stop.value, { runId: "r", batchesSent: 9007199254740993n, samplesSent: 0n });
  const error = decodeText(FrameKind.ERROR, '{"code":3,"message":"unknown source id 9"}');
  assert.deepEqual(error.value, { code: 3, message: "unknown source id 9" });
  const ack = decodeText(
    FrameKind.RECORD_EVENT_ACK,
    '{"event":{"event_id":"e","run_id":"r","node_id":"n","monotonic_ns":1,"kind":"K","labels":{}}}',
  );
  assert.equal(ack.kind, FrameKind.RECORD_EVENT_ACK);
  assert.equal(ack.value.event.eventId, "e");
});

test("malformed payloads are protocol errors", () => {
  assert.throws(
    () => decodeText(FrameKind.HELLO_RESPONSE, "{not json"),
    protocolError(/invalid JSON payload for HELLO_RESPONSE/),
  );
  assert.throws(
    () => decodePayload(FrameKind.HELLO_RESPONSE, Buffer.from([0x7b, 0xff, 0x7d])),
    protocolError(/invalid JSON payload/),
  );
  assert.throws(
    () => decodeText(FrameKind.STOP_CAPTURE_ACK, "[1,2]"),
    protocolError(/malformed STOP_CAPTURE_ACK payload: payload must be an object/),
  );
  assert.throws(
    () => decodeText(FrameKind.STOP_CAPTURE_ACK, '{"run_id":"r","batches_sent":1}'),
    protocolError(/malformed STOP_CAPTURE_ACK payload: missing field samples_sent/),
  );
  assert.throws(
    () => decodeText(FrameKind.RAW_SAMPLE_BATCH, '{"run_id":"r","node_id":"n","batch_sequence_no":0}'),
    protocolError(/missing field samples/),
  );
  assert.throws(
    () => decodeText(FrameKind.ERROR, '{"code":"x","message":"m"}'),
    protocolError(/code must be an unsigned 32-bit integer/),
  );
});

test("client-to-daemon kinds are not decoded by a client", () => {
  assert.throws(
    () => decodeText(FrameKind.HELLO_REQUEST, "{}"),
    protocolError(/unexpected frame kind HELLO_REQUEST for a client/),
  );
});

test("request encoders follow the optional-field rules", () => {
  assert.deepEqual(parseJson(encodeHelloRequest("jswattch", "0.1.0").toString()), {
    client_name: "jswattch",
    client_version: "0.1.0",
    protocol_version: "0.4.0",
  });
  assert.equal(
    encodeStartCapture({ runId: "r", intervalMs: 10, sourceIds: [] }).toString(),
    '{"run_id":"r","interval_ms":10,"source_ids":[]}',
  );
  assert.equal(
    encodeStartCapture({ runId: "r", intervalMs: 10, sourceIds: [1], eventReads: false }).toString(),
    '{"run_id":"r","interval_ms":10,"source_ids":[1]}',
  );
  assert.equal(
    encodeStartCapture({
      runId: "r",
      intervalMs: 0,
      sourceIds: [1, 2],
      eventReads: true,
      cgroupPath: "/sys/fs/cgroup/x",
    }).toString(),
    '{"run_id":"r","interval_ms":0,"source_ids":[1,2],"event_reads":true,"cgroup_path":"/sys/fs/cgroup/x"}',
  );
  assert.equal(encodeStopCapture("r").toString(), '{"run_id":"r"}');
  // Sorted keys, compact separators (as pywattch's encoder).
  assert.equal(
    encodeRecordEvent("r", "e1", "MILESTONE", { z: "1", a: "2" }).toString(),
    '{"event_id":"e1","kind":"MILESTONE","labels":{"a":"2","z":"1"},"run_id":"r"}',
  );
});

test("lossless JSON helpers keep integers above 2^53", () => {
  const parsed = parseJson(`{"a":${U64_MAX},"b":1.25,"c":-3,"d":1e3,"e":[${ABOVE_2_53}]}`);
  assert.deepEqual(parsed, { a: 18446744073709551615n, b: 1.25, c: -3n, d: 1000, e: [9007199254740993n] });
  assert.equal(
    stringifyJson({ ns: 9007199254740993n, list: [18446744073709551615n], f: 0.5 }),
    `{"ns":${ABOVE_2_53},"list":[${U64_MAX}],"f":0.5}`,
  );
  assert.deepEqual(parseJson(stringifyJson({ x: 2n ** 63n })), { x: 2n ** 63n });
});

test("a __proto__ label key round-trips as an own property", () => {
  // A valid label name: JSON.parse makes it an own property, as the daemon's would.
  const labels = parseJson('{"__proto__":"experiment-a","tag":"x"}') as Record<string, string>;
  const sent = parseJson(encodeRecordEvent("run", "e1", "MILESTONE", labels).toString()) as {
    labels: Record<string, string>;
  };
  assert.ok(Object.hasOwn(sent.labels, "__proto__"), "encodeRecordEvent dropped the __proto__ label");
  assert.equal(sent.labels["__proto__"], "experiment-a");
  assert.equal(sent.labels["tag"], "x");

  const descriptor = JSON.stringify(DESCRIPTOR).replace(
    '"labels":{"domain":"package"}',
    '"labels":{"__proto__":"experiment-a"}',
  );
  assert.ok(descriptor.includes("__proto__"));
  const message = decodeText(
    FrameKind.HELLO_RESPONSE,
    `{"daemon_name":"d","daemon_version":"1","protocol_version":"0.4.0","node_id":"n",` +
      `"clock_instance_id":"c","sources":[${descriptor}]}`,
  );
  assert.equal(message.kind, FrameKind.HELLO_RESPONSE);
  const decoded = message.value.sources[0]!.labels;
  assert.ok(Object.hasOwn(decoded, "__proto__"), "the labels decoder dropped the __proto__ label");
  assert.equal(decoded["__proto__"], "experiment-a");
  assert.equal(Object.getPrototypeOf(decoded), Object.prototype);
});
