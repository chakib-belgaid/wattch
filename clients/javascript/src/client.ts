/** Wattch protocol v0.4 client over a Unix socket (async, single reader). */

import { existsSync } from "node:fs";
import net from "node:net";
import path from "node:path";

import {
  WattchConnectionError,
  WattchDaemonError,
  WattchError,
  WattchProtocolError,
} from "./errors.js";
import { encodeFrame, FrameKind, frameKindName, FrameReader, type Frame } from "./frames.js";
import {
  decodePayload,
  encodeHelloRequest,
  encodeRecordEvent,
  encodeStartCapture,
  encodeStopCapture,
  PROTOCOL_VERSION,
  type DaemonMessage,
  type Event,
  type EventBatch,
  type HelloResponse,
  type RawSampleBatch,
  type RecordEventAck,
  type SourceDescriptor,
  type StartCaptureAck,
  type StopCaptureAck,
} from "./messages.js";

/** Version sent in HelloRequest.client_version; kept equal to package.json. */
export const CLIENT_VERSION = "0.5.3";

// Fine-grained RAPL energy counters are a documented side channel (PLATYPUS,
// CVE-2020-8694); wattch-powerd's socket -- not the RAPL files -- is the
// actual security boundary, so where it lives matters. Mirrors the Rust
// resolution in wattch_protocol::socket, highest-privilege first:
//   1. /run/wattch/<name>              -- root-owned runtime dir (systemd).
//   2. $XDG_RUNTIME_DIR/wattch/<name>  -- user-private runtime dir.
// Predictable paths in attacker-writable /tmp are intentionally excluded
// from automatic discovery. Development callers can still pass one explicitly.
export const RUN_WATTCH_SOCKET = "/run/wattch/wattch-powerd.sock";
export const MAX_RUN_ID_BYTES = 256;
export const CONTROL_TIMEOUT_MS = 5000;
export const STOP_GRACE_MS = 5000;
export const CAPTURE_BATCH_SLACK = 64;

/** Live v0 accepts patch differences within the same major.minor. */
export function compatibleProtocolVersion(daemonVersion: string): boolean {
  const daemon = daemonVersion.split(".");
  const client = PROTOCOL_VERSION.split(".");
  return daemon.length >= 2 && daemon[0] === client[0] && daemon[1] === client[1];
}

/** The first candidate for which `exists` is true, else the first one. */
export function firstExisting(
  candidates: readonly string[],
  exists: (candidate: string) => boolean = existsSync,
): string {
  for (const candidate of candidates) {
    if (exists(candidate)) return candidate;
  }
  const first = candidates[0];
  if (first === undefined) throw new WattchError("no socket candidates");
  return first;
}

/** Candidate wattch-powerd socket paths, in priority order. Never under /tmp. */
export function defaultSocketCandidates(): string[] {
  const candidates = [RUN_WATTCH_SOCKET];
  const xdgRuntimeDir = process.env.XDG_RUNTIME_DIR;
  if (xdgRuntimeDir) {
    candidates.push(path.join(xdgRuntimeDir, "wattch", "wattch-powerd.sock"));
  }
  return candidates;
}

/**
 * The first existing candidate socket path, or the highest-priority one.
 * Connecting to a missing path fails with a WattchConnectionError naming it.
 */
export function defaultSocketPath(): string {
  return firstExisting(defaultSocketCandidates());
}

export interface ConnectOptions {
  /** Daemon socket; omitted means auto-detect (see defaultSocketCandidates). */
  readonly socketPath?: string;
  /** HelloRequest.client_name. Default "jswattch". */
  readonly clientName?: string;
  /** Default 5000. */
  readonly connectTimeoutMs?: number;
  /** Deadline for Hello, StartCapture and RecordEvent acknowledgements. Default 5000. */
  readonly controlTimeoutMs?: number;
  /** Deadline for the StopCapture acknowledgement. Default 5000. */
  readonly stopGraceMs?: number;
}

export interface StartCaptureOptions {
  /** Sampling interval; 0 selects milestone-only mode (forces eventReads). Default 50. */
  readonly intervalMs?: number;
  /** Static source ids to capture; empty or omitted means all. */
  readonly sourceIds?: readonly number[];
  /** Ask the daemon to read sources at each event; check `ack.eventReads`. */
  readonly eventReads?: boolean;
  /** cgroup v2 leaf for per-capture dynamic sources (protocol 0.4). */
  readonly cgroupPath?: string;
  /**
   * Receives each validated raw batch, synchronously from the socket reader.
   * Without it, batches are buffered for takeRawBatches() / stopCapture().
   * A thrown error fails the connection.
   */
  readonly onRawBatch?: (batch: RawSampleBatch) => void;
  /** Like onRawBatch, for event batches (else buffered for takeEventBatches()). */
  readonly onEventBatch?: (batch: EventBatch) => void;
  /**
   * Called once if the capture fails outside a control request: an
   * unsolicited daemon Error frame, a protocol violation, a callback error or
   * a dropped connection. The connection is closed by then. Must not throw.
   */
  readonly onError?: (error: Error) => void;
}

export interface StopCaptureOptions {
  /**
   * Batches tolerated between StopCapture and its ack (default 64), plus one
   * per interval since the last batch was handled, for batches still queued
   * in the socket.
   */
  readonly maxDrainedBatches?: number;
}

export interface StopCaptureResult {
  readonly ack: StopCaptureAck;
  /** Raw batches buffered (no onRawBatch) and not taken with takeRawBatches(). */
  readonly batches: RawSampleBatch[];
}

export interface CaptureOptions {
  readonly intervalMs?: number;
  readonly sourceIds?: readonly number[];
  readonly runId?: string;
}

type AckKind = Exclude<DaemonMessage["kind"], 10 | 11 | 255>;
type AckValue<K extends AckKind> = Extract<DaemonMessage, { kind: K }>["value"];

interface Waiter {
  readonly expected: AckKind;
  /** Validates the ack and applies its state change, synchronously in the reader. */
  readonly accept: (value: unknown) => unknown;
  readonly resolve: (value: unknown) => void;
  readonly reject: (error: Error) => void;
  readonly timer: NodeJS.Timeout;
}

interface SamplePosition {
  readonly sequenceNo: bigint;
  readonly monotonicNs: bigint;
}

let runCounter = 0;

/** A fresh run id: `<prefix>-<epoch ms>-<counter>`. */
export function newRunId(prefix: string): string {
  runCounter += 1;
  return `${prefix}-${Date.now()}-${runCounter}`;
}

/**
 * One connection to a Wattch daemon.
 *
 *     const client = await WattchClient.connect({ socketPath: "/tmp/wattch-testd.sock" });
 *     try {
 *       for (const source of client.sources) console.log(source.sourcePath);
 *       const batches = await client.capture(1000, { intervalMs: 50 });
 *     } finally {
 *       await client.close();
 *     }
 *
 * A single socket reader parses frames, validates every message against the
 * stream invariants, dispatches batches and resolves the pending control
 * request. Control requests are serialized. A protocol violation, an
 * unsolicited daemon Error, a timeout or a socket error closes the
 * connection; every later call rejects with that error.
 */
export class WattchClient {
  readonly socketPath: string;

  private readonly socket: net.Socket;
  /** Settles on the socket's "close" event, i.e. once its handle is released. */
  private readonly socketClosed: Promise<void>;
  private readonly reader = new FrameReader();
  private readonly controlTimeoutMs: number;
  private readonly stopGraceMs: number;
  private helloResponse: HelloResponse | null = null;
  private failure: Error | null = null;
  private waiter: Waiter | null = null;
  private controlTail: Promise<void> = Promise.resolve();

  private activeRunId: string | null = null;
  private acceptedSourceIds = new Set<number>();
  private dynamicSources: readonly SourceDescriptor[] = [];
  private lastBatchSequenceNo: bigint | null = null;
  private lastEventBatchSequenceNo: bigint | null = null;
  private lastEventMonotonicNs: bigint | null = null;
  private samplePositions = new Map<number, SamplePosition>();
  private eventsById = new Map<string, Event>();
  private batchesSeen = 0;
  private samplesSeen = 0;
  private stopRequested = false;
  private drainedAfterStop = 0;
  private maxDrainedBatches = CAPTURE_BATCH_SLACK;
  /** Periodic interval of the active capture (0: milestone-only). */
  private captureIntervalMs = 0;
  /** performance.now() when the last raw batch was handled, or the capture started. */
  private lastRawBatchAt = 0;
  private pendingRawBatches: RawSampleBatch[] = [];
  private pendingEventBatches: EventBatch[] = [];
  private onRawBatch: ((batch: RawSampleBatch) => void) | null = null;
  private onEventBatch: ((batch: EventBatch) => void) | null = null;
  private onError: ((error: Error) => void) | null = null;

  /** Options are validated by connect(), before the socket exists: nothing here may throw. */
  private constructor(
    socket: net.Socket,
    socketPath: string,
    controlTimeoutMs: number,
    stopGraceMs: number,
  ) {
    this.socket = socket;
    this.socketPath = socketPath;
    this.controlTimeoutMs = controlTimeoutMs;
    this.stopGraceMs = stopGraceMs;
    this.socketClosed = new Promise((resolve) => socket.once("close", () => resolve()));
    socket.on("data", (chunk: Buffer) => this.onData(chunk));
    socket.on("error", (error: Error) =>
      this.fail(new WattchConnectionError(`socket error: ${error.message}`, { cause: error })),
    );
    socket.on("close", () => this.fail(new WattchConnectionError("daemon closed the connection")));
  }

  /** Connect, send HelloRequest and validate the HelloResponse. */
  static async connect(options: ConnectOptions = {}): Promise<WattchClient> {
    const connectTimeoutMs = positiveMs(
      options.connectTimeoutMs,
      CONTROL_TIMEOUT_MS,
      "connectTimeoutMs",
    );
    const controlTimeoutMs = positiveMs(options.controlTimeoutMs, CONTROL_TIMEOUT_MS, "controlTimeoutMs");
    const stopGraceMs = positiveMs(options.stopGraceMs, STOP_GRACE_MS, "stopGraceMs");
    // When the caller relies on the default, remember the candidates so a
    // connection failure can report every path probed.
    let candidates: string[] | null = null;
    let socketPath = options.socketPath;
    if (socketPath === undefined) {
      candidates = defaultSocketCandidates();
      socketPath = firstExisting(candidates);
    }
    let socket: net.Socket;
    try {
      socket = await openSocket(socketPath, connectTimeoutMs);
    } catch (error) {
      let detail = `failed to connect to wattch daemon at ${socketPath}`;
      if (candidates !== null) detail += ` (auto-detected; tried ${candidates.join(", ")})`;
      throw new WattchConnectionError(`${detail}: ${(error as Error).message}`, { cause: error });
    }
    const client = new WattchClient(socket, socketPath, controlTimeoutMs, stopGraceMs);
    try {
      await client.handshake(options.clientName ?? "jswattch");
    } catch (error) {
      await client.close();
      throw error;
    }
    return client;
  }

  // -- introspection ----------------------------------------------------------

  get hello(): HelloResponse {
    if (this.helloResponse === null) throw new WattchError("handshake has not completed");
    return this.helloResponse;
  }

  /** Static sources from HelloResponse plus the active capture's dynamic sources. */
  get sources(): readonly SourceDescriptor[] {
    return [...this.hello.sources, ...this.dynamicSources];
  }

  get nodeId(): string {
    return this.hello.nodeId;
  }

  get protocolVersion(): string {
    return this.hello.protocolVersion;
  }

  get clockInstanceId(): string {
    return this.hello.clockInstanceId;
  }

  sourceById(sourceId: number): SourceDescriptor {
    const source = this.sources.find((candidate) => candidate.localSourceId === sourceId);
    if (source === undefined) throw new RangeError(`unknown source id ${sourceId}`);
    return source;
  }

  // -- capture ----------------------------------------------------------------

  /**
   * Start a capture. With `eventReads`, ask the daemon to read its sources at
   * each event; check `ack.eventReads`: a daemon may not grant the request,
   * and that is not an error.
   */
  startCapture(runId: string, options: StartCaptureOptions = {}): Promise<StartCaptureAck> {
    return this.serialize(async () => {
      this.ensureUsable();
      validateRunId(runId);
      if (this.activeRunId !== null) {
        throw new WattchProtocolError("a capture is already active on this connection");
      }
      const intervalMs = options.intervalMs ?? 50;
      requireUint(intervalMs, 64, "interval_ms");
      const requested = [...(options.sourceIds ?? [])];
      for (const sourceId of requested) requireUint(sourceId, 32, "source_id");
      if (new Set(requested).size !== requested.length) {
        throw new WattchProtocolError("source_ids must not contain duplicates");
      }
      const advertised = new Set(this.hello.sources.map((source) => source.localSourceId));
      const acceptedExpected = requested.length > 0 ? new Set(requested) : advertised;
      const unknown = [...acceptedExpected].filter((id) => !advertised.has(id)).sort((a, b) => a - b);
      if (unknown.length > 0) {
        throw new WattchProtocolError(`unknown source ids requested: [${unknown.join(", ")}]`);
      }
      const payload = encodeStartCapture({
        runId,
        intervalMs,
        sourceIds: requested,
        eventReads: options.eventReads === true || intervalMs === 0,
        cgroupPath: options.cgroupPath,
      });
      return this.request(
        FrameKind.START_CAPTURE,
        payload,
        FrameKind.START_CAPTURE_ACK,
        this.controlTimeoutMs,
        () =>
          new WattchConnectionError(
            `daemon did not acknowledge StartCapture within ${this.controlTimeoutMs} ms`,
          ),
        (ack) => {
          const dynamicIds = ack.dynamicSources.map((source) => source.localSourceId);
          if (new Set(dynamicIds).size !== dynamicIds.length) {
            throw new WattchProtocolError("StartCaptureAck dynamic_sources has duplicate ids");
          }
          if (dynamicIds.some((id) => advertised.has(id))) {
            throw new WattchProtocolError(
              "StartCaptureAck dynamic_sources overlaps static HelloResponse sources",
            );
          }
          if (ack.runId !== runId) {
            throw new WattchProtocolError(
              `StartCaptureAck run_id ${quote(ack.runId)} does not match ${quote(runId)}`,
            );
          }
          const accepted = new Set(ack.acceptedSourceIds);
          const expectedWithDynamic = new Set([...acceptedExpected, ...dynamicIds]);
          if (
            accepted.size !== ack.acceptedSourceIds.length ||
            !sameMembers(accepted, expectedWithDynamic)
          ) {
            throw new WattchProtocolError(
              "StartCaptureAck accepted_source_ids do not match the requested source set",
            );
          }
          this.activeRunId = runId;
          this.acceptedSourceIds = accepted;
          this.dynamicSources = ack.dynamicSources;
          this.lastBatchSequenceNo = null;
          this.lastEventBatchSequenceNo = null;
          this.lastEventMonotonicNs = null;
          this.samplePositions = new Map();
          this.eventsById = new Map();
          this.batchesSeen = 0;
          this.samplesSeen = 0;
          this.stopRequested = false;
          this.drainedAfterStop = 0;
          this.captureIntervalMs = intervalMs;
          this.lastRawBatchAt = performance.now();
          this.pendingRawBatches = [];
          this.pendingEventBatches = [];
          this.onRawBatch = options.onRawBatch ?? null;
          this.onEventBatch = options.onEventBatch ?? null;
          this.onError = options.onError ?? null;
          return ack;
        },
      );
    });
  }

  /**
   * Ask the daemon to timestamp one marker in its monotonic clock.
   *
   * The daemon emits the authoritative singleton EventBatch before the
   * matching acknowledgement; both are validated before this resolves. With
   * event reads, the read batch is written before the EventBatch, so it has
   * already been dispatched (or buffered) when this resolves.
   */
  recordEvent(
    runId: string,
    eventId: string,
    kind: string,
    labels: Readonly<Record<string, string>> = {},
  ): Promise<RecordEventAck> {
    return this.serialize(async () => {
      this.ensureUsable();
      validateRecordEvent(runId, eventId, kind, labels);
      if (runId !== this.activeRunId) {
        throw new WattchProtocolError(
          `cannot record event for run ${quote(runId)}; active run is ${quote(this.activeRunId)}`,
        );
      }
      const normalizedLabels = { ...labels };
      const ack = await this.request(
        FrameKind.RECORD_EVENT,
        encodeRecordEvent(runId, eventId, kind, normalizedLabels),
        FrameKind.RECORD_EVENT_ACK,
        this.controlTimeoutMs,
        () =>
          new WattchProtocolError(
            `daemon did not acknowledge event ${quote(eventId)} before the deadline`,
          ),
        (value) => {
          this.validateEventAck(value);
          if (value.event.eventId !== eventId) {
            throw new WattchProtocolError(
              `RecordEventAck event_id ${quote(value.event.eventId)} does not match ${quote(eventId)}`,
            );
          }
          return value;
        },
      );
      validateRequestedEvent(ack.event, runId, eventId, kind, normalizedLabels);
      return ack;
    });
  }

  /** Request stop and keep dispatching in-flight batches until the ack arrives. */
  stopCapture(runId: string, options: StopCaptureOptions = {}): Promise<StopCaptureResult> {
    return this.serialize(async () => {
      this.ensureUsable();
      if (runId !== this.activeRunId) {
        throw new WattchProtocolError(
          `cannot stop run ${quote(runId)}; active run is ${quote(this.activeRunId)}`,
        );
      }
      const maxDrainedBatches = options.maxDrainedBatches ?? CAPTURE_BATCH_SLACK;
      if (!Number.isInteger(maxDrainedBatches) || maxDrainedBatches < 0) {
        throw new RangeError("maxDrainedBatches must be a non-negative integer");
      }
      // Batches the daemon sent while synchronous work blocked the event loop
      // are still queued in the socket and arrive after this request: allow
      // one per interval since the last batch was handled, on top of the slack.
      const backlog =
        this.captureIntervalMs > 0
          ? Math.ceil((performance.now() - this.lastRawBatchAt) / this.captureIntervalMs)
          : 0;
      this.stopRequested = true;
      this.drainedAfterStop = 0;
      this.maxDrainedBatches = maxDrainedBatches + backlog;
      return this.request(
        FrameKind.STOP_CAPTURE,
        encodeStopCapture(runId),
        FrameKind.STOP_CAPTURE_ACK,
        this.stopGraceMs,
        () => new WattchProtocolError("daemon did not acknowledge StopCapture before the deadline"),
        (ack) => {
          this.validateStopAck(ack);
          const batches = this.pendingRawBatches;
          this.pendingRawBatches = [];
          this.clearCapture();
          return { ack, batches };
        },
      );
    });
  }

  /** Capture for roughly `durationMs` and return all batches. */
  async capture(durationMs: number, options: CaptureOptions = {}): Promise<RawSampleBatch[]> {
    if (!Number.isFinite(durationMs) || durationMs < 0) {
      throw new RangeError("durationMs must be finite and non-negative");
    }
    const intervalMs = options.intervalMs ?? 50;
    if (!(intervalMs > 0)) throw new RangeError("intervalMs must be positive");
    const runId = options.runId ?? newRunId("jswattch");
    // A daemon that sends far more batches than the interval implies ends the
    // capture early; the post-stop drain limit bounds the rest.
    const maxBatches = Math.max(1, Math.ceil(durationMs / intervalMs)) + CAPTURE_BATCH_SLACK;
    const batches: RawSampleBatch[] = [];
    let wake: () => void = () => {};
    const woken = new Promise<void>((resolve) => {
      wake = resolve;
    });
    await this.startCapture(runId, {
      intervalMs,
      sourceIds: options.sourceIds,
      onRawBatch: (batch) => {
        batches.push(batch);
        if (batches.length >= maxBatches) wake();
      },
      onError: () => wake(),
    });
    const timer = setTimeout(wake, durationMs);
    try {
      // close() does not call onError, so also wake when the socket closes;
      // stopCapture then reports why the capture ended.
      await Promise.race([woken, this.socketClosed]);
    } finally {
      clearTimeout(timer);
    }
    await this.stopCapture(runId);
    return batches;
  }

  /** Return and clear raw batches buffered because no onRawBatch was given. */
  takeRawBatches(): RawSampleBatch[] {
    const batches = this.pendingRawBatches;
    this.pendingRawBatches = [];
    return batches;
  }

  /** Return and clear event batches buffered because no onEventBatch was given. */
  takeEventBatches(): EventBatch[] {
    const batches = this.pendingEventBatches;
    this.pendingEventBatches = [];
    return batches;
  }

  // -- lifecycle --------------------------------------------------------------

  /**
   * Close the socket and resolve once it is released. Pending requests
   * reject with WattchConnectionError("connection is closed").
   */
  async close(): Promise<void> {
    this.fail(new WattchConnectionError("connection is closed"), false);
    // Not `socket.closed`: it turns true inside destroy(), before the handle
    // is actually closed and "close" is emitted.
    await this.socketClosed;
  }

  async [Symbol.asyncDispose](): Promise<void> {
    await this.close();
  }

  // -- internals --------------------------------------------------------------

  private handshake(clientName: string): Promise<void> {
    return this.serialize(() =>
      this.request(
        FrameKind.HELLO_REQUEST,
        encodeHelloRequest(clientName, CLIENT_VERSION),
        FrameKind.HELLO_RESPONSE,
        this.controlTimeoutMs,
        () =>
          new WattchConnectionError(
            `daemon did not answer HelloRequest within ${this.controlTimeoutMs} ms`,
          ),
        (hello) => {
          validateHello(hello);
          this.helloResponse = hello;
        },
      ),
    );
  }

  /** Reject with the failure that closed this connection, if any. */
  private ensureUsable(): void {
    if (this.failure !== null) throw this.failure;
  }

  private serialize<T>(operation: () => Promise<T>): Promise<T> {
    const result = this.controlTail.then(operation);
    this.controlTail = result.then(
      () => undefined,
      () => undefined,
    );
    return result;
  }

  private request<K extends AckKind, T>(
    kind: FrameKind,
    payload: Buffer,
    expected: K,
    timeoutMs: number,
    timeoutError: () => Error,
    accept: (value: AckValue<K>) => T,
  ): Promise<T> {
    this.ensureUsable();
    if (this.waiter !== null) {
      return Promise.reject(new WattchError("a control request is already pending"));
    }
    const frame = encodeFrame(kind, payload);
    return new Promise<T>((resolve, reject) => {
      const timer = setTimeout(() => this.fail(timeoutError()), timeoutMs);
      this.waiter = {
        expected,
        accept: accept as (value: unknown) => unknown,
        resolve: resolve as (value: unknown) => void,
        reject,
        timer,
      };
      this.socket.write(frame);
    });
  }

  private onData(chunk: Buffer): void {
    if (this.failure !== null) return;
    try {
      for (const frame of this.reader.push(chunk)) {
        this.handleFrame(frame);
        if (this.failure !== null) return;
      }
    } catch (error) {
      this.fail(error instanceof Error ? error : new WattchError(String(error)));
    }
  }

  private handleFrame(frame: Frame): void {
    const message = decodePayload(frame.kind, frame.payload);
    switch (message.kind) {
      case FrameKind.ERROR: {
        const error = new WattchDaemonError(message.value.code, message.value.message);
        const waiter = this.waiter;
        // An Error answering a request rejects that request and keeps the
        // session usable; an unsolicited one ends the capture's trust.
        if (waiter === null) throw error;
        this.settle(waiter);
        waiter.reject(error);
        return;
      }
      case FrameKind.RAW_SAMPLE_BATCH:
        this.handleRawBatch(message.value);
        return;
      case FrameKind.EVENT_BATCH:
        this.handleEventBatch(message.value);
        return;
      default: {
        const waiter = this.waiter;
        if (waiter === null || waiter.expected !== message.kind) {
          const expected = waiter === null ? "" : `, expected ${frameKindName(waiter.expected)}`;
          throw new WattchProtocolError(`unexpected ${frameKindName(message.kind)}${expected}`);
        }
        // accept() may throw: the waiter is still installed, so fail() rejects it.
        const result = waiter.accept(message.value);
        this.settle(waiter);
        waiter.resolve(result);
      }
    }
  }

  private handleRawBatch(batch: RawSampleBatch): void {
    this.validateBatch(batch);
    if (!this.stopRequested) {
      this.lastRawBatchAt = performance.now();
    } else {
      this.drainedAfterStop += 1;
      if (this.drainedAfterStop > this.maxDrainedBatches) {
        throw new WattchProtocolError(
          `daemon exceeded the post-stop drain limit ${this.maxDrainedBatches}`,
        );
      }
    }
    if (this.onRawBatch !== null) {
      this.onRawBatch(batch);
    } else {
      this.pendingRawBatches.push(batch);
    }
  }

  private handleEventBatch(batch: EventBatch): void {
    this.validateEventBatch(batch);
    if (this.onEventBatch !== null) {
      this.onEventBatch(batch);
    } else {
      this.pendingEventBatches.push(batch);
    }
  }

  private settle(waiter: Waiter): void {
    clearTimeout(waiter.timer);
    if (this.waiter === waiter) this.waiter = null;
  }

  /** Close the connection for good and reject whatever is waiting on it. */
  private fail(error: Error, notify = true): void {
    if (this.failure !== null) return;
    this.failure = error;
    const waiter = this.waiter;
    if (waiter !== null) {
      this.settle(waiter);
      waiter.reject(error);
    }
    const onError = notify && this.activeRunId !== null ? this.onError : null;
    this.clearCapture();
    this.socket.destroy();
    if (onError !== null) {
      try {
        onError(error);
      } catch {
        // Documented: onError must not throw. The failure is already recorded
        // and every later call on this client rejects with it.
      }
    }
  }

  private clearCapture(): void {
    this.activeRunId = null;
    this.acceptedSourceIds = new Set();
    this.dynamicSources = [];
    this.lastBatchSequenceNo = null;
    this.lastEventBatchSequenceNo = null;
    this.lastEventMonotonicNs = null;
    this.samplePositions = new Map();
    this.eventsById = new Map();
    this.stopRequested = false;
    this.onRawBatch = null;
    this.onEventBatch = null;
    this.onError = null;
  }

  // -- stream validation (protocol invariants) --------------------------------

  private validateBatch(batch: RawSampleBatch): void {
    if (this.activeRunId === null) {
      throw new WattchProtocolError("RawSampleBatch arrived without an active capture");
    }
    if (batch.runId !== this.activeRunId) {
      throw new WattchProtocolError(
        `batch run_id ${quote(batch.runId)} does not match ${quote(this.activeRunId)}`,
      );
    }
    if (batch.nodeId !== this.nodeId) {
      throw new WattchProtocolError(
        `batch node_id ${quote(batch.nodeId)} does not match ${quote(this.nodeId)}`,
      );
    }
    if (this.lastBatchSequenceNo !== null && batch.batchSequenceNo <= this.lastBatchSequenceNo) {
      throw new WattchProtocolError("batch sequence replay or reordering detected");
    }
    if (batch.samples.length > this.acceptedSourceIds.size) {
      throw new WattchProtocolError("batch contains more samples than accepted sources");
    }
    const seen = new Set<number>();
    for (const sample of batch.samples) {
      if (typeof sample.value === "number" && !Number.isFinite(sample.value)) {
        throw new WattchProtocolError("floating raw sample value must be finite");
      }
      if (!this.acceptedSourceIds.has(sample.sourceId)) {
        throw new WattchProtocolError(`sample references unaccepted source id ${sample.sourceId}`);
      }
      if (seen.has(sample.sourceId)) {
        throw new WattchProtocolError(`batch repeats source id ${sample.sourceId}`);
      }
      seen.add(sample.sourceId);
      const previous = this.samplePositions.get(sample.sourceId);
      if (previous !== undefined) {
        if (sample.sequenceNo <= previous.sequenceNo) {
          throw new WattchProtocolError(
            `source ${sample.sourceId} sequence replay or reordering detected`,
          );
        }
        if (sample.monotonicNs < previous.monotonicNs) {
          throw new WattchProtocolError(`source ${sample.sourceId} monotonic timestamp regressed`);
        }
      }
    }
    for (const sample of batch.samples) {
      this.samplePositions.set(sample.sourceId, {
        sequenceNo: sample.sequenceNo,
        monotonicNs: sample.monotonicNs,
      });
    }
    this.lastBatchSequenceNo = batch.batchSequenceNo;
    this.batchesSeen += 1;
    this.samplesSeen += batch.samples.length;
  }

  private validateEventBatch(batch: EventBatch): void {
    if (this.activeRunId === null) {
      throw new WattchProtocolError("EventBatch arrived without an active capture");
    }
    if (batch.runId !== this.activeRunId) {
      throw new WattchProtocolError(
        `event batch run_id ${quote(batch.runId)} does not match ${quote(this.activeRunId)}`,
      );
    }
    if (batch.nodeId !== this.nodeId) {
      throw new WattchProtocolError(
        `event batch node_id ${quote(batch.nodeId)} does not match ${quote(this.nodeId)}`,
      );
    }
    if (
      this.lastEventBatchSequenceNo !== null &&
      batch.batchSequenceNo <= this.lastEventBatchSequenceNo
    ) {
      throw new WattchProtocolError("event batch sequence replay or reordering detected");
    }
    const staged: Event[] = [];
    const seenInBatch = new Set<string>();
    let lastMonotonicNs = this.lastEventMonotonicNs;
    for (const event of batch.events) {
      validateRecordEvent(event.runId, event.eventId, event.kind, event.labels);
      if (event.runId !== batch.runId || event.nodeId !== batch.nodeId) {
        throw new WattchProtocolError("event identity does not match its EventBatch envelope");
      }
      if (event.read !== null) {
        if (
          !(event.monotonicNs <= event.read.readStartNs && event.read.readStartNs <= event.read.readEndNs)
        ) {
          throw new WattchProtocolError(
            "event read stamps out of order: expected monotonic_ns <= read_start_ns <= read_end_ns",
          );
        }
      }
      if (this.eventsById.has(event.eventId) || seenInBatch.has(event.eventId)) {
        throw new WattchProtocolError(
          `duplicate event_id ${quote(event.eventId)} in capture stream`,
        );
      }
      if (lastMonotonicNs !== null && event.monotonicNs < lastMonotonicNs) {
        throw new WattchProtocolError("event monotonic timestamp regressed");
      }
      seenInBatch.add(event.eventId);
      staged.push(event);
      lastMonotonicNs = event.monotonicNs;
    }
    this.lastEventBatchSequenceNo = batch.batchSequenceNo;
    this.lastEventMonotonicNs = lastMonotonicNs;
    for (const event of staged) this.eventsById.set(event.eventId, event);
  }

  private validateEventAck(ack: RecordEventAck): void {
    const authoritative = this.eventsById.get(ack.event.eventId);
    if (authoritative === undefined) {
      throw new WattchProtocolError("RecordEventAck arrived before its authoritative EventBatch");
    }
    if (!eventsEqual(ack.event, authoritative)) {
      throw new WattchProtocolError(
        "RecordEventAck event does not match its authoritative EventBatch",
      );
    }
  }

  private validateStopAck(ack: StopCaptureAck): void {
    if (ack.runId !== this.activeRunId) {
      throw new WattchProtocolError(
        `StopCaptureAck run_id ${quote(ack.runId)} does not match ${quote(this.activeRunId)}`,
      );
    }
    if (ack.batchesSent !== BigInt(this.batchesSeen) || ack.samplesSent !== BigInt(this.samplesSeen)) {
      throw new WattchProtocolError(
        "StopCaptureAck counts do not match the batches observed by the client",
      );
    }
  }
}

// -- connection helpers ---------------------------------------------------------

function openSocket(socketPath: string, timeoutMs: number): Promise<net.Socket> {
  return new Promise((resolve, reject) => {
    const socket = net.createConnection({ path: socketPath });
    const cleanup = (): void => {
      clearTimeout(timer);
      socket.off("connect", onConnect);
      socket.off("error", onError);
    };
    const onConnect = (): void => {
      cleanup();
      resolve(socket);
    };
    const onError = (error: Error): void => {
      cleanup();
      socket.destroy();
      reject(error);
    };
    const timer = setTimeout(() => {
      cleanup();
      socket.destroy();
      reject(new Error(`connect timed out after ${timeoutMs} ms`));
    }, timeoutMs);
    socket.once("connect", onConnect);
    socket.once("error", onError);
  });
}

function positiveMs(value: number | undefined, fallback: number, name: string): number {
  if (value === undefined) return fallback;
  if (!Number.isFinite(value) || value <= 0) {
    throw new RangeError(`${name} must be a positive number of milliseconds`);
  }
  return value;
}

// -- validation helpers (ports of pywattch's client checks) ---------------------

const CONTROL_CHARACTER = /\p{Cc}/u;
const C0_OR_DEL = /[\u0000-\u001f\u007f]/;

function quote(value: string | null): string {
  return value === null ? "null" : JSON.stringify(value);
}

function utf8Length(value: string): number {
  return Buffer.byteLength(value, "utf8");
}

function requireUint(value: unknown, bits: 32 | 64, name: string): void {
  if (
    typeof value !== "number" ||
    !Number.isSafeInteger(value) ||
    value < 0 ||
    (bits === 32 && value >= 2 ** 32)
  ) {
    throw new WattchProtocolError(`${name} must be an unsigned ${bits}-bit integer`);
  }
}

function sameMembers<T>(left: ReadonlySet<T>, right: ReadonlySet<T>): boolean {
  if (left.size !== right.size) return false;
  for (const item of left) if (!right.has(item)) return false;
  return true;
}

function sameLabels(
  left: Readonly<Record<string, string>>,
  right: Readonly<Record<string, string>>,
): boolean {
  const leftKeys = Object.keys(left);
  if (leftKeys.length !== Object.keys(right).length) return false;
  return leftKeys.every((key) => Object.hasOwn(right, key) && left[key] === right[key]);
}

function eventsEqual(left: Event, right: Event): boolean {
  const reads =
    left.read === null || right.read === null
      ? left.read === right.read
      : left.read.batchSequenceNo === right.read.batchSequenceNo &&
        left.read.readStartNs === right.read.readStartNs &&
        left.read.readEndNs === right.read.readEndNs;
  return (
    left.eventId === right.eventId &&
    left.runId === right.runId &&
    left.nodeId === right.nodeId &&
    left.monotonicNs === right.monotonicNs &&
    left.kind === right.kind &&
    sameLabels(left.labels, right.labels) &&
    reads
  );
}

export function validateHello(hello: HelloResponse): void {
  if (!compatibleProtocolVersion(hello.protocolVersion)) {
    throw new WattchProtocolError(
      `daemon protocol ${quote(hello.protocolVersion)} is not compatible with ` +
        `client protocol ${quote(PROTOCOL_VERSION)}`,
    );
  }
  if (hello.nodeId.trim() === "") {
    throw new WattchProtocolError("HelloResponse node_id must not be empty");
  }
  if (hello.clockInstanceId.trim() === "") {
    throw new WattchProtocolError(
      "HelloResponse clock_instance_id must not be empty in protocol v0.2",
    );
  }
  const ids = new Set<number>();
  const uids = new Set<string>();
  for (const source of hello.sources) {
    const requiredText: Record<string, string> = {
      source_uid: source.sourceUid,
      node_id: source.nodeId,
      backend: source.backend,
      kind: source.kind,
      unit: source.unit,
      temporality: source.temporality,
      evidence_class: source.evidenceClass,
      source_path: source.sourcePath,
      clock_domain: source.clockDomain,
      sampling_mode: source.samplingMode,
    };
    for (const [fieldName, value] of Object.entries(requiredText)) {
      if (value.trim() === "") {
        throw new WattchProtocolError(
          `source descriptor field ${fieldName} must be a non-empty string`,
        );
      }
    }
    if (ids.has(source.localSourceId)) {
      throw new WattchProtocolError(`duplicate local source id ${source.localSourceId}`);
    }
    if (uids.has(source.sourceUid)) {
      throw new WattchProtocolError(`duplicate source uid ${quote(source.sourceUid)}`);
    }
    if (source.nodeId !== hello.nodeId) {
      throw new WattchProtocolError(
        `source ${quote(source.sourceUid)} belongs to node ${quote(source.nodeId)}, ` +
          `not ${quote(hello.nodeId)}`,
      );
    }
    ids.add(source.localSourceId);
    uids.add(source.sourceUid);
  }
}

export function validateRunId(runId: unknown): asserts runId is string {
  if (typeof runId !== "string") throw new WattchProtocolError("run_id must be a string");
  if (runId.trim() === "") throw new WattchProtocolError("run_id must not be empty");
  if (!runId.isWellFormed()) throw new WattchProtocolError("run_id must be valid UTF-8");
  if (utf8Length(runId) > MAX_RUN_ID_BYTES) {
    throw new WattchProtocolError("run_id exceeds 256 UTF-8 bytes");
  }
  if (C0_OR_DEL.test(runId)) {
    throw new WattchProtocolError("run_id must not contain control characters");
  }
}

function validateEventText(value: unknown, fieldName: string, limit: number): void {
  if (typeof value !== "string" || value.trim() === "") {
    throw new WattchProtocolError(`${fieldName} must not be empty`);
  }
  if (!value.isWellFormed()) throw new WattchProtocolError(`${fieldName} must be valid UTF-8`);
  if (utf8Length(value) > limit) {
    throw new WattchProtocolError(`${fieldName} exceeds ${limit} UTF-8 bytes`);
  }
  if (CONTROL_CHARACTER.test(value)) {
    throw new WattchProtocolError(`${fieldName} must not contain control characters`);
  }
}

export function validateRecordEvent(
  runId: unknown,
  eventId: unknown,
  kind: unknown,
  labels: unknown,
): void {
  validateRunId(runId);
  validateEventText(eventId, "event_id", 256);
  validateEventText(kind, "event kind", 256);
  if (labels === undefined || labels === null) return;
  if (typeof labels !== "object" || Array.isArray(labels)) {
    throw new WattchProtocolError("event labels must be a mapping");
  }
  const entries = Object.entries(labels);
  if (entries.length > 64) throw new WattchProtocolError("event labels exceed 64 entries");
  for (const [key, value] of entries) {
    validateEventText(key, "event label key", 128);
    if (typeof value !== "string") {
      throw new WattchProtocolError("event label values must be strings");
    }
    if (!value.isWellFormed()) {
      throw new WattchProtocolError("event label value must be valid UTF-8");
    }
    if (utf8Length(value) > 1024) {
      throw new WattchProtocolError("event label value exceeds 1024 UTF-8 bytes");
    }
    if (CONTROL_CHARACTER.test(value)) {
      throw new WattchProtocolError("event label value must not contain control characters");
    }
  }
}

function validateRequestedEvent(
  event: Event,
  runId: string,
  eventId: string,
  kind: string,
  labels: Readonly<Record<string, string>>,
): void {
  if (
    event.runId !== runId ||
    event.eventId !== eventId ||
    event.kind !== kind ||
    !sameLabels(event.labels, labels)
  ) {
    throw new WattchProtocolError("RecordEventAck does not match the requested event fields");
  }
}
