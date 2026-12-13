/**
 * Wattch wire envelope, byte-compatible with crates/wattch-protocol.
 *
 * Frame layout (little-endian):
 *
 *     magic            4 bytes  "WCH0"
 *     wire major       u16      0
 *     wire minor       u16      4
 *     frame kind       u16
 *     flags            u16
 *     payload length   u32
 *     payload          length bytes (JSON in v0.1 through v0.4)
 */

import { WattchProtocolError } from "./errors.js";

export const MAGIC = Buffer.from("WCH0", "latin1");
export const HEADER_LEN = 16;
export const WIRE_VERSION_MAJOR = 0;
export const WIRE_VERSION_MINOR = 4;
export const MIN_READABLE_WIRE_VERSION_MINOR = 1;
export const MAX_PAYLOAD_LEN = 16 * 1024 * 1024;

export const FrameKind = {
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
} as const;

export type FrameKind = (typeof FrameKind)[keyof typeof FrameKind];

const FRAME_KIND_NAMES = new Map<number, string>(
  Object.entries(FrameKind).map(([name, value]) => [value, name]),
);

/** Frame kinds introduced by wire version 0.2; a v0.1 header must not carry them. */
const EVENT_FRAME_KINDS = new Set<number>([
  FrameKind.RECORD_EVENT,
  FrameKind.RECORD_EVENT_ACK,
  FrameKind.EVENT_BATCH,
]);

export function frameKindName(kind: number): string {
  return FRAME_KIND_NAMES.get(kind) ?? `frame kind ${kind}`;
}

function isFrameKind(value: number): value is FrameKind {
  return FRAME_KIND_NAMES.has(value);
}

export interface FrameHeader {
  readonly kind: FrameKind;
  readonly flags: number;
  readonly payloadLength: number;
}

export interface Frame {
  readonly kind: FrameKind;
  readonly flags: number;
  readonly payload: Buffer;
}

export function encodeFrame(kind: FrameKind, payload: Uint8Array, flags = 0): Buffer {
  if (payload.length > MAX_PAYLOAD_LEN) {
    throw new WattchProtocolError(`payload too large: ${payload.length} bytes`);
  }
  const frame = Buffer.alloc(HEADER_LEN + payload.length);
  MAGIC.copy(frame, 0);
  frame.writeUInt16LE(WIRE_VERSION_MAJOR, 4);
  frame.writeUInt16LE(WIRE_VERSION_MINOR, 6);
  frame.writeUInt16LE(kind, 8);
  frame.writeUInt16LE(flags, 10);
  frame.writeUInt32LE(payload.length, 12);
  frame.set(payload, HEADER_LEN);
  return frame;
}

/** Validate a 16-byte header and return its kind, flags and payload length. */
export function decodeHeader(buf: Uint8Array): FrameHeader {
  if (buf.length < HEADER_LEN) {
    throw new WattchProtocolError("buffer too short for frame header");
  }
  const header = Buffer.from(buf.buffer, buf.byteOffset, HEADER_LEN);
  if (!header.subarray(0, 4).equals(MAGIC)) {
    throw new WattchProtocolError("invalid magic bytes");
  }
  const major = header.readUInt16LE(4);
  const minor = header.readUInt16LE(6);
  if (
    major !== WIRE_VERSION_MAJOR ||
    minor < MIN_READABLE_WIRE_VERSION_MINOR ||
    minor > WIRE_VERSION_MINOR
  ) {
    throw new WattchProtocolError(`unsupported wire version ${major}.${minor}`);
  }
  const rawKind = header.readUInt16LE(8);
  if (!isFrameKind(rawKind)) {
    throw new WattchProtocolError(`unknown frame kind: ${rawKind}`);
  }
  if (minor < 2 && EVENT_FRAME_KINDS.has(rawKind)) {
    throw new WattchProtocolError(`${frameKindName(rawKind)} requires wire version 0.2`);
  }
  const flags = header.readUInt16LE(10);
  const payloadLength = header.readUInt32LE(12);
  if (payloadLength > MAX_PAYLOAD_LEN) {
    throw new WattchProtocolError(`payload too large: ${payloadLength} bytes`);
  }
  return { kind: rawKind, flags, payloadLength };
}

/**
 * Incremental frame parser for a byte stream.
 *
 * Feed every received chunk to `push`; it returns the frames completed by that
 * chunk, in order. A header is validated as soon as its 16 bytes arrive, so an
 * oversized or foreign frame is rejected before its payload is buffered. After
 * a thrown error the stream is unrecoverable and the reader must be discarded.
 */
export class FrameReader {
  private chunks: Buffer[] = [];
  private buffered = 0;
  private header: FrameHeader | null = null;

  push(chunk: Buffer): Frame[] {
    if (chunk.length > 0) {
      this.chunks.push(chunk);
      this.buffered += chunk.length;
    }
    const frames: Frame[] = [];
    for (;;) {
      if (this.header === null) {
        if (this.buffered < HEADER_LEN) break;
        this.header = decodeHeader(this.take(HEADER_LEN));
      }
      if (this.buffered < this.header.payloadLength) break;
      const payload = this.take(this.header.payloadLength);
      frames.push({ kind: this.header.kind, flags: this.header.flags, payload });
      this.header = null;
    }
    return frames;
  }

  /** Bytes received but not yet returned as part of a frame. */
  get bufferedBytes(): number {
    return this.buffered + (this.header === null ? 0 : HEADER_LEN);
  }

  private take(length: number): Buffer {
    if (length === 0) return Buffer.alloc(0);
    let first = this.chunks[0];
    if (first === undefined || first.length < length) {
      // Coalesce only once enough bytes are buffered, so each frame is
      // copied at most once regardless of how it was chunked.
      first = Buffer.concat(this.chunks, this.buffered);
      this.chunks = [first];
    }
    const out = first.subarray(0, length);
    if (first.length === length) {
      this.chunks.shift();
    } else {
      this.chunks[0] = first.subarray(length);
    }
    this.buffered -= length;
    return out;
  }
}
