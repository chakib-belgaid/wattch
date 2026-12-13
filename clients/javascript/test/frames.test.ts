import assert from "node:assert/strict";
import { test } from "node:test";

import { WattchProtocolError } from "../src/errors.js";
import {
  decodeHeader,
  encodeFrame,
  FrameKind,
  FrameReader,
  HEADER_LEN,
  MAX_PAYLOAD_LEN,
} from "../src/frames.js";

function protocolError(pattern: RegExp): (error: unknown) => boolean {
  return (error) => error instanceof WattchProtocolError && pattern.test(error.message);
}

function patched(kind: FrameKind, offset: number, value: number, bytes: 2 | 4 = 2): Buffer {
  const frame = encodeFrame(kind, Buffer.alloc(0));
  if (bytes === 2) frame.writeUInt16LE(value, offset);
  else frame.writeUInt32LE(value, offset);
  return frame;
}

test("frame layout is byte-compatible with Rust", () => {
  // Golden bytes: WCH0, wire 0.4 LE, kind=1 LE, flags=0, len=3 LE, payload.
  const frame = encodeFrame(FrameKind.HELLO_REQUEST, Buffer.from("abc"));
  const golden = Buffer.concat([
    Buffer.from("57434830" + "0000" + "0400" + "0100" + "0000" + "03000000", "hex"),
    Buffer.from("abc"),
  ]);
  assert.deepEqual(frame, golden);
  assert.equal(frame.length, HEADER_LEN + 3);
});

test("header round-trips every kind", () => {
  for (const kind of Object.values(FrameKind)) {
    const header = decodeHeader(encodeFrame(kind, Buffer.from("{}")));
    assert.deepEqual(header, { kind, flags: 0, payloadLength: 2 });
  }
});

test("kind values match the protocol", () => {
  assert.deepEqual(FrameKind, {
    HELLO_REQUEST: 1,
    HELLO_RESPONSE: 2,
    START_CAPTURE: 3,
    STOP_CAPTURE: 4,
    START_CAPTURE_ACK: 5,
    STOP_CAPTURE_ACK: 6,
    RECORD_EVENT: 7,
    RECORD_EVENT_ACK: 8,
    RAW_SAMPLE_BATCH: 10,
    EVENT_BATCH: 11,
    ERROR: 255,
  });
});

test("flags are carried in the header", () => {
  const header = decodeHeader(encodeFrame(FrameKind.RAW_SAMPLE_BATCH, Buffer.alloc(0), 1));
  assert.equal(header.flags, 1);
});

test("rejects bad magic", () => {
  const frame = encodeFrame(FrameKind.HELLO_REQUEST, Buffer.alloc(0));
  frame[0] = "X".charCodeAt(0);
  assert.throws(() => decodeHeader(frame), protocolError(/magic/));
});

test("rejects an unknown kind", () => {
  assert.throws(
    () => decodeHeader(patched(FrameKind.HELLO_REQUEST, 8, 42)),
    protocolError(/unknown frame kind: 42/),
  );
  assert.throws(() => decodeHeader(patched(FrameKind.HELLO_REQUEST, 8, 9)), protocolError(/unknown/));
});

test("rejects wrong wire versions", () => {
  assert.throws(
    () => decodeHeader(patched(FrameKind.HELLO_REQUEST, 4, 9)),
    protocolError(/unsupported wire version 9\.4/),
  );
  assert.throws(
    () => decodeHeader(patched(FrameKind.HELLO_REQUEST, 6, 5)),
    protocolError(/wire version 0\.5/),
  );
  assert.throws(
    () => decodeHeader(patched(FrameKind.HELLO_REQUEST, 6, 0)),
    protocolError(/wire version 0\.0/),
  );
});

test("reads minors 1..4 but rejects event kinds below minor 2", () => {
  for (const minor of [1, 2, 3, 4]) {
    const header = decodeHeader(patched(FrameKind.RAW_SAMPLE_BATCH, 6, minor));
    assert.equal(header.kind, FrameKind.RAW_SAMPLE_BATCH);
  }
  for (const kind of [FrameKind.RECORD_EVENT, FrameKind.RECORD_EVENT_ACK, FrameKind.EVENT_BATCH]) {
    assert.throws(
      () => decodeHeader(patched(kind, 6, 1)),
      protocolError(/requires wire version 0\.2/),
    );
    assert.equal(decodeHeader(patched(kind, 6, 2)).kind, kind);
  }
});

test("rejects an oversized payload header", () => {
  assert.throws(
    () => decodeHeader(patched(FrameKind.HELLO_REQUEST, 12, MAX_PAYLOAD_LEN + 1, 4)),
    protocolError(/too large/),
  );
  assert.equal(
    decodeHeader(patched(FrameKind.HELLO_REQUEST, 12, MAX_PAYLOAD_LEN, 4)).payloadLength,
    MAX_PAYLOAD_LEN,
  );
});

test("refuses to encode an oversized payload", () => {
  assert.throws(
    () => encodeFrame(FrameKind.RAW_SAMPLE_BATCH, Buffer.alloc(MAX_PAYLOAD_LEN + 1)),
    protocolError(/payload too large/),
  );
});

test("rejects a short header buffer", () => {
  assert.throws(() => decodeHeader(Buffer.alloc(HEADER_LEN - 1)), protocolError(/too short/));
});

test("reader reassembles a frame split into single bytes", () => {
  const frame = encodeFrame(FrameKind.HELLO_RESPONSE, Buffer.from('{"a":1}'));
  const reader = new FrameReader();
  const frames = [];
  for (const byte of frame) frames.push(...reader.push(Buffer.from([byte])));
  assert.equal(frames.length, 1);
  assert.equal(frames[0]?.kind, FrameKind.HELLO_RESPONSE);
  assert.equal(frames[0]?.payload.toString(), '{"a":1}');
  assert.equal(reader.bufferedBytes, 0);
});

test("reader returns several frames from one chunk, keeping a partial tail", () => {
  const first = encodeFrame(FrameKind.RAW_SAMPLE_BATCH, Buffer.from("one"));
  const empty = encodeFrame(FrameKind.STOP_CAPTURE_ACK, Buffer.alloc(0));
  const third = encodeFrame(FrameKind.EVENT_BATCH, Buffer.from("three"));
  const all = Buffer.concat([first, empty, third]);
  const reader = new FrameReader();
  const split = all.length - 2;
  const frames = reader.push(all.subarray(0, split));
  assert.deepEqual(
    frames.map((frame) => [frame.kind, frame.payload.toString()]),
    [
      [FrameKind.RAW_SAMPLE_BATCH, "one"],
      [FrameKind.STOP_CAPTURE_ACK, ""],
    ],
  );
  assert.equal(reader.bufferedBytes, third.length - 2);
  const rest = reader.push(all.subarray(split));
  assert.deepEqual(
    rest.map((frame) => [frame.kind, frame.payload.toString()]),
    [[FrameKind.EVENT_BATCH, "three"]],
  );
});

test("reader rejects a bad header before its payload arrives", () => {
  const reader = new FrameReader();
  const header = patched(FrameKind.RAW_SAMPLE_BATCH, 12, MAX_PAYLOAD_LEN + 1, 4);
  assert.throws(() => reader.push(header), protocolError(/too large/));
});
