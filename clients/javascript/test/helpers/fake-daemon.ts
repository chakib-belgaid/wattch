/**
 * A small scripted Wattch daemon speaking protocol v0.4, for tests that need
 * exact readings, misbehaviour, or values the real wattch-testd cannot
 * produce on demand (wraps, u64 timestamps above 2^53). Port of the Python
 * client's conftest FakeDaemon.
 */

import { randomUUID } from "node:crypto";
import { rmSync } from "node:fs";
import net from "node:net";

import { encodeFrame, FrameKind, FrameReader, type Frame } from "../../src/frames.js";
import { parseJson, stringifyJson } from "../../src/json.js";

export type WireDescriptor = Record<string, unknown>;
/** [source id, wire value, extra sample fields such as wrap_count]. */
export type Reading = [number, Record<string, unknown>, Record<string, unknown>?];

export const MICROJOULE_DESCRIPTOR: WireDescriptor = {
  local_source_id: 1,
  source_uid: "fake://fake-node/cpu/package/0/energy",
  node_id: "fake-node",
  backend: "fake",
  kind: "CPU_PACKAGE_ENERGY",
  unit: "MICROJOULE",
  temporality: "CUMULATIVE",
  evidence_class: "RAW_HARDWARE_COUNTER",
  source_path: "cpu/package/0/energy",
  parent_source_uid: null,
  clock_domain: "monotonic",
  sampling_mode: "SYNTHETIC",
  nominal_period_ns: null,
  max_value: 1000000.0,
  resolution: 1.0,
  labels: {},
};

export const DRAM_DESCRIPTOR: WireDescriptor = {
  ...MICROJOULE_DESCRIPTOR,
  local_source_id: 2,
  source_uid: "fake://fake-node/cpu/package/0/dram/energy",
  kind: "DRAM_ENERGY",
  source_path: "cpu/package/0/dram/energy",
  parent_source_uid: "fake://fake-node/cpu/package/0/energy",
};

export const GPU_DESCRIPTOR: WireDescriptor = {
  ...MICROJOULE_DESCRIPTOR,
  local_source_id: 3,
  source_uid: "fake://fake-node/gpu/0/power",
  kind: "GPU_POWER",
  unit: "WATT",
  temporality: "INSTANT",
  evidence_class: "RAW_SENSOR_READING",
  source_path: "gpu/0/power",
  max_value: null,
};

/** Package +1000 uJ/tick, DRAM +200 uJ/tick, GPU constant 10 W. */
export function defaultReadings(tick: number): Reading[] {
  return [
    [1, { type: "i64", value: BigInt(10_000 + 1_000 * tick) }],
    [2, { type: "i64", value: BigInt(5_000 + 200 * tick) }],
    [3, { type: "f64", value: 10.0 }],
  ];
}

export interface FakeConnection {
  send(kind: FrameKind, payload: unknown): void;
  destroy(): void;
}

export interface FakeDaemonOptions {
  readonly descriptors?: WireDescriptor[];
  readonly readings?: (tick: number) => Reading[];
  readonly nodeId?: string;
  readonly protocolVersion?: string;
  readonly clockInstanceId?: string;
  /** Added to every daemon timestamp (use > 2^53 to exercise u64 handling). */
  readonly monotonicBaseNs?: bigint;
  /** false: never answer HelloRequest. */
  readonly answerHello?: boolean;
  /** Answer a StartCapture with the returned Error frame instead of an ack. */
  readonly startError?: (request: Request) => { code: number; message: string } | undefined;
  /** false: never acknowledge StopCapture. */
  readonly answerStop?: boolean;
  /** true: acknowledge captures but never send raw batches. */
  readonly silent?: boolean;
  /** Runs right after the StartCaptureAck (and opening batch) were sent. */
  readonly afterStart?: (connection: FakeConnection) => void;
}

export interface Request {
  [key: string]: unknown;
}

export class FakeDaemon {
  readonly socketPath: string;
  /** Every decoded client request, as [frame kind, JSON payload]. */
  readonly requests: Array<[FrameKind, Request]> = [];
  private readonly server: net.Server;
  private readonly sockets = new Set<net.Socket>();
  private readonly timers = new Set<NodeJS.Timeout>();

  private constructor(private readonly options: FakeDaemonOptions) {
    this.socketPath = `/tmp/wattch-fake-js-${process.pid}-${randomUUID().slice(0, 8)}.sock`;
    this.server = net.createServer((socket) => this.handle(socket));
  }

  static async start(options: FakeDaemonOptions = {}): Promise<FakeDaemon> {
    const daemon = new FakeDaemon(options);
    await new Promise<void>((resolve, reject) => {
      daemon.server.once("error", reject);
      daemon.server.listen(daemon.socketPath, () => resolve());
    });
    return daemon;
  }

  async close(): Promise<void> {
    for (const timer of this.timers) clearInterval(timer);
    for (const socket of this.sockets) socket.destroy();
    await new Promise<void>((resolve) => this.server.close(() => resolve()));
    rmSync(this.socketPath, { force: true });
  }

  private handle(socket: net.Socket): void {
    this.sockets.add(socket);
    const options = this.options;
    const descriptors = options.descriptors ?? [MICROJOULE_DESCRIPTOR, DRAM_DESCRIPTOR, GPU_DESCRIPTOR];
    const readings = options.readings ?? defaultReadings;
    const nodeId = options.nodeId ?? "fake-node";
    const base = options.monotonicBaseNs ?? 1_000_000n;
    const startedAt = process.hrtime.bigint();
    const now = (): bigint => base + (process.hrtime.bigint() - startedAt);
    const reader = new FrameReader();
    let tick = 0;
    let batchSeq = 0;
    let eventBatchSeq = 0;
    let runId = "";
    let accepted: number[] = [];
    let milestoneOnly = false;
    let eventReads = false;
    let batchesSent = 0;
    let samplesSent = 0;
    let timer: NodeJS.Timeout | null = null;

    const connection: FakeConnection = {
      send: (kind, payload) => {
        if (!socket.destroyed) socket.write(encodeFrame(kind, Buffer.from(stringifyJson(payload))));
      },
      destroy: () => socket.destroy(),
    };
    const stopTimer = (): void => {
      if (timer !== null) {
        clearInterval(timer);
        this.timers.delete(timer);
        timer = null;
      }
    };
    const emitBatch = (): { seq: number; readStart: bigint; readEnd: bigint } => {
      const readStart = now();
      const samples = readings(tick)
        .filter(([sourceId]) => accepted.includes(sourceId))
        .map(([sourceId, value, extra]) => ({
          source_id: sourceId,
          sequence_no: tick,
          monotonic_ns: now(),
          value,
          ...(extra ?? {}),
        }));
      tick += 1;
      const seq = batchSeq;
      batchSeq += 1;
      connection.send(FrameKind.RAW_SAMPLE_BATCH, {
        run_id: runId,
        node_id: nodeId,
        batch_sequence_no: seq,
        samples,
      });
      batchesSent += 1;
      samplesSent += samples.length;
      return { seq, readStart, readEnd: now() };
    };

    const onFrame = (frame: Frame): void => {
      const request = parseJson(frame.payload.toString("utf8")) as Request;
      this.requests.push([frame.kind, request]);
      switch (frame.kind) {
        case FrameKind.HELLO_REQUEST:
          if (options.answerHello === false) return;
          connection.send(FrameKind.HELLO_RESPONSE, {
            daemon_name: "fake-daemon",
            daemon_version: "0.0.0",
            protocol_version: options.protocolVersion ?? "0.4.0",
            node_id: nodeId,
            clock_instance_id: options.clockInstanceId ?? "fake-clock-instance",
            sources: descriptors,
          });
          return;
        case FrameKind.START_CAPTURE: {
          const startError = options.startError?.(request);
          if (startError !== undefined) {
            connection.send(FrameKind.ERROR, startError);
            return;
          }
          const requested = (request.source_ids as bigint[]).map(Number);
          accepted =
            requested.length > 0 ? requested : descriptors.map((d) => d.local_source_id as number);
          runId = request.run_id as string;
          const intervalMs = Number(request.interval_ms);
          milestoneOnly = intervalMs === 0;
          eventReads = milestoneOnly || request.event_reads === true;
          tick = 0;
          batchesSent = 0;
          samplesSent = 0;
          connection.send(FrameKind.START_CAPTURE_ACK, {
            run_id: runId,
            accepted_source_ids: accepted,
            ...(eventReads ? { event_reads: true } : {}),
          });
          if (options.silent === true) return;
          emitBatch();
          if (!milestoneOnly) {
            timer = setInterval(emitBatch, intervalMs);
            this.timers.add(timer);
          }
          options.afterStart?.(connection);
          return;
        }
        case FrameKind.RECORD_EVENT: {
          const receipt = now();
          const read = eventReads ? emitBatch() : null;
          const event = {
            event_id: request.event_id,
            run_id: request.run_id,
            node_id: nodeId,
            monotonic_ns: receipt,
            kind: request.kind,
            labels: request.labels ?? {},
            ...(read === null
              ? {}
              : {
                  read: {
                    batch_sequence_no: read.seq,
                    read_start_ns: read.readStart,
                    read_end_ns: read.readEnd,
                  },
                }),
          };
          connection.send(FrameKind.EVENT_BATCH, {
            run_id: runId,
            node_id: nodeId,
            batch_sequence_no: eventBatchSeq,
            events: [event],
          });
          eventBatchSeq += 1;
          connection.send(FrameKind.RECORD_EVENT_ACK, { event });
          return;
        }
        case FrameKind.STOP_CAPTURE:
          if (options.answerStop === false) return;
          stopTimer();
          if (milestoneOnly) emitBatch();
          connection.send(FrameKind.STOP_CAPTURE_ACK, {
            run_id: runId,
            batches_sent: batchesSent,
            samples_sent: samplesSent,
          });
          return;
        default:
          connection.send(FrameKind.ERROR, { code: 1, message: `unexpected kind ${frame.kind}` });
      }
    };

    socket.on("data", (chunk: Buffer) => {
      for (const frame of reader.push(chunk)) onFrame(frame);
    });
    socket.on("error", () => undefined);
    socket.on("close", () => {
      stopTimer();
      this.sockets.delete(socket);
    });
  }
}
