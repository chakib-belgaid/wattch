/**
 * pyJoules-style energy measurement through a Wattch daemon (port of
 * pywattch/meter.py).
 *
 * Semantics: the meter snapshots the most recent daemon sample at each marker
 * (`start`/`record`/`stop`), so tag boundaries are quantized to the sampling
 * interval (`intervalMs`, default 10 ms). Cumulative energy counters become
 * wrap-corrected joule deltas; legacy point-in-time `INSTANT` power sources
 * are integrated with the trapezoidal rule and reported as estimates. Native
 * `INTERVAL_AVERAGE` sources are not integrated here.
 */

import { performance } from "node:perf_hooks";

import { newRunId, WattchClient } from "./client.js";
import { WattchError, WattchProtocolError } from "./errors.js";
import type { RawSample, RawSampleBatch, SourceDescriptor, StopCaptureAck } from "./messages.js";

const ENERGY_UNIT_TO_JOULES: ReadonlyMap<string, number> = new Map([
  ["JOULE", 1.0],
  ["MILLIJOULE", 1e-3],
  ["MICROJOULE", 1e-6],
  ["JOULE_2_NEG_32", 2 ** -32],
]);
const POWER_UNIT_TO_WATTS: ReadonlyMap<string, number> = new Map([
  ["WATT", 1.0],
  ["MILLIWATT", 1e-3],
]);

/** A counter reading: `bigint` for i64 values, `number` for f64 values. */
export type CounterValue = number | bigint;

function counterValue(sample: RawSample): CounterValue {
  if (sample.value instanceof Uint8Array) {
    throw new WattchProtocolError("bytes sample has no numeric value");
  }
  return sample.value;
}

/** `end - start` as a number; exact for two bigints, so no 2^53 rounding. */
function difference(start: CounterValue, end: CounterValue): number {
  if (typeof start === "bigint" && typeof end === "bigint") return Number(end - start);
  return Number(end) - Number(start);
}

export interface CumulativeDeltaOptions {
  readonly wrapCountStart?: bigint | null;
  readonly wrapCountEnd?: bigint | null;
  readonly wrapDiscontinuous?: boolean;
}

/**
 * Wrap-corrected delta of a cumulative counter, in the counter's own unit.
 *
 * When daemon-reported wrap counts are present on both endpoints they are
 * authoritative for multi-wrap intervals:
 * `delta = (wrapCountEnd - wrapCountStart) * maxValue + (end - start)`.
 * A reported discontinuity (suspend, wrap-guard overrun) throws instead of
 * guessing. Without wrap counts, one backwards step is corrected by
 * `maxValue`.
 */
export function cumulativeDelta(
  start: CounterValue,
  end: CounterValue,
  maxValue: number | null | undefined,
  options: CumulativeDeltaOptions = {},
): number {
  const { wrapCountStart = null, wrapCountEnd = null, wrapDiscontinuous = false } = options;
  if (wrapDiscontinuous) {
    throw new WattchError(
      "cumulative counter wrap tracking reported a discontinuity " +
        "(suspend or wrap-guard overrun); energy delta cannot be trusted",
    );
  }
  const delta = difference(start, end);
  if (wrapCountStart !== null && wrapCountEnd !== null) {
    if (wrapCountEnd < wrapCountStart) {
      throw new WattchError(`wrap_count regressed (${wrapCountStart} -> ${wrapCountEnd})`);
    }
    const wraps = wrapCountEnd - wrapCountStart;
    if (wraps > 0n) {
      if (maxValue === null || maxValue === undefined || maxValue <= 0) {
        throw new WattchError(
          `cumulative counter wrapped ${wraps} time(s) ` +
            "and the source declares no max_value for wrap correction",
        );
      }
      return Number(wraps) * maxValue + delta;
    }
    if (delta < 0) {
      throw new WattchError(
        `cumulative counter went backwards (${start} -> ${end}) ` +
          `with unchanged wrap_count (${wrapCountStart})`,
      );
    }
    return delta;
  }
  if (delta < 0) {
    if (maxValue === null || maxValue === undefined || maxValue <= 0) {
      throw new WattchError(
        `cumulative counter went backwards (${start} -> ${end}) ` +
          "and the source declares no max_value for wrap correction",
      );
    }
    return delta + maxValue;
  }
  return delta;
}

/** Integrate `[monotonicNs, watts]` points into joules (trapezoidal rule). */
export function trapezoidalJoules(points: ReadonlyArray<readonly [CounterValue, number]>): number {
  let total = 0;
  for (let index = 1; index < points.length; index += 1) {
    const [t0, w0] = points[index - 1] as readonly [CounterValue, number];
    const [t1, w1] = points[index] as readonly [CounterValue, number];
    total += (((w0 + w1) / 2) * difference(t0, t1)) / 1e9;
  }
  return total;
}

function isEnergySource(descriptor: SourceDescriptor): boolean {
  return descriptor.temporality === "CUMULATIVE" && ENERGY_UNIT_TO_JOULES.has(descriptor.unit);
}

/** Energy domains (cumulative energy sources) of a daemon. */
export function domainsOf(sources: Iterable<SourceDescriptor>): string[] {
  return [...sources].filter(isEnergySource).map((source) => source.sourcePath);
}

function label(descriptor: SourceDescriptor, key: string): string | undefined {
  return Object.hasOwn(descriptor.labels, key) ? descriptor.labels[key] : undefined;
}

/** True only when every descriptor shares one disjoint group with unique members. */
function hasDeclaredDisjointGroup(descriptors: readonly SourceDescriptor[]): boolean {
  if (descriptors.length === 0) return false;
  const groups = new Set(descriptors.map((d) => (label(d, "wattch.disjoint_group") ?? "").trim()));
  if (groups.size !== 1 || groups.has("")) return false;
  const members = descriptors.map((d) => (label(d, "wattch.disjoint_member") ?? "").trim());
  return members.every((member) => member !== "") && new Set(members).size === members.length;
}

/**
 * Select non-overlapping top-level cumulative energy source paths.
 *
 * Excludes child zones whose `parentSourceUid` is also present (for example
 * RAPL core/dram under package), avoids summing duplicate MSR + MMIO RAPL
 * driver namespaces for the same hardware, avoids summing a platform-wide
 * `PLATFORM_ENERGY` (psys) zone on top of `CPU_PACKAGE_ENERGY` zones, and
 * keeps `GPU_ENERGY` out of CPU totals unless every top-level domain declares
 * one shared `wattch.disjoint_group` with unique `wattch.disjoint_member`
 * labels (docs/powerd.md).
 */
export function selectTopLevelCumulativeDomains(
  descriptors: readonly SourceDescriptor[],
): string[] {
  const cumulative = descriptors.filter(isEnergySource);
  if (cumulative.length === 0) return [];

  const cumulativeUids = new Set(cumulative.map((d) => d.sourceUid));
  let roots = cumulative.filter(
    (d) => d.parentSourceUid === null || !cumulativeUids.has(d.parentSourceUid),
  );
  if (roots.length === 0) roots = cumulative;

  const namespaces = new Set(roots.map((d) => label(d, "driver_namespace")));
  if (namespaces.has("intel-rapl") && namespaces.has("intel-rapl-mmio")) {
    roots = roots.filter((d) => label(d, "driver_namespace") !== "intel-rapl-mmio");
  }

  let kinds = new Set(roots.map((d) => d.kind));
  if (kinds.has("CPU_PACKAGE_ENERGY") && kinds.has("PLATFORM_ENERGY")) {
    roots = roots.filter((d) => d.kind !== "PLATFORM_ENERGY");
  }

  kinds = new Set(roots.map((d) => d.kind));
  const hasCpuOrPlatform = ["CPU_PACKAGE_ENERGY", "PLATFORM_ENERGY", "CPU_CORE_ENERGY", "DRAM_ENERGY"].some(
    (kind) => kinds.has(kind),
  );
  if (hasCpuOrPlatform && kinds.has("GPU_ENERGY") && !hasDeclaredDisjointGroup(roots)) {
    roots = roots.filter((d) => d.kind !== "GPU_ENERGY");
  }

  return [...new Set(roots.map((d) => d.sourcePath))];
}

function sum(values: Iterable<number>): number {
  let total = 0;
  for (const value of values) total += value;
  return total;
}

export interface EnergySampleInit {
  readonly tag: string;
  readonly durationS: number;
  readonly energy: Readonly<Record<string, number>>;
  readonly estimatedEnergy?: Readonly<Record<string, number>>;
  readonly topLevelDomains?: readonly string[] | null;
}

/** Energy attributed to one tagged phase. */
export class EnergySample {
  readonly tag: string;
  /** Wall-clock duration of the phase in seconds. */
  readonly durationS: number;
  /** Joules per energy domain (source path) from cumulative counters. */
  readonly energy: Readonly<Record<string, number>>;
  /** Joules per domain integrated from instant power sources (estimates). */
  readonly estimatedEnergy: Readonly<Record<string, number>>;
  /** Non-overlapping cumulative domains summed by totalJoules; null means all. */
  readonly topLevelDomains: readonly string[] | null;

  constructor(init: EnergySampleInit) {
    this.tag = init.tag;
    this.durationS = init.durationS;
    this.energy = Object.freeze({ ...init.energy });
    this.estimatedEnergy = Object.freeze({ ...(init.estimatedEnergy ?? {}) });
    this.topLevelDomains =
      init.topLevelDomains === undefined || init.topLevelDomains === null
        ? null
        : Object.freeze([...init.topLevelDomains]);
  }

  /**
   * Convenience total. Nested child domains (such as RAPL core/dram under
   * package) are excluded when topology is known so they are never double
   * counted. A meter exposing only instant power reports its integrated
   * estimates here instead of a misleading zero.
   */
  get totalJoules(): number {
    const domains = Object.keys(this.energy);
    if (domains.length > 0) {
      if (this.topLevelDomains !== null) {
        return sum(
          this.topLevelDomains
            .filter((domain) => Object.hasOwn(this.energy, domain))
            .map((domain) => this.energy[domain] as number),
        );
      }
      return sum(Object.values(this.energy));
    }
    return sum(Object.values(this.estimatedEnergy));
  }
}

export interface EnergySampleJson {
  readonly tag: string;
  readonly duration_s: number;
  readonly energy_joules: Readonly<Record<string, number>>;
  readonly estimated_energy_joules: Readonly<Record<string, number>>;
  readonly total_joules: number;
}

export interface EnergyTraceJson {
  readonly samples: EnergySampleJson[];
  readonly total_joules: number;
}

/** The tagged phases of one measurement, in order. */
export class EnergyTrace implements Iterable<EnergySample> {
  readonly samples: readonly EnergySample[];

  constructor(samples: readonly EnergySample[]) {
    this.samples = Object.freeze([...samples]);
  }

  [Symbol.iterator](): Iterator<EnergySample> {
    return this.samples[Symbol.iterator]();
  }

  get length(): number {
    return this.samples.length;
  }

  get totalJoules(): number {
    return sum(this.samples.map((sample) => sample.totalJoules));
  }

  /** Same keys as pywattch's EnergyTrace.to_dict(). */
  toJSON(): EnergyTraceJson {
    return {
      samples: this.samples.map((sample) => ({
        tag: sample.tag,
        duration_s: sample.durationS,
        energy_joules: sample.energy,
        estimated_energy_joules: sample.estimatedEnergy,
        total_joules: sample.totalJoules,
      })),
      total_joules: this.totalJoules,
    };
  }
}

export interface EnergyMeterOptions {
  /** Daemon socket; omitted means auto-detect. */
  readonly socketPath?: string;
  /** Sampling interval; 0 selects milestone-only capture. Default 10. */
  readonly intervalMs?: number;
  /** Source ids to capture; empty or omitted means all. */
  readonly sourceIds?: readonly number[];
  /** How long start() waits for the first batch. Default 5000. */
  readonly firstSampleTimeoutMs?: number;
}

interface Marker {
  readonly tag: string;
  readonly wallS: number;
  readonly cumulative: ReadonlyMap<number, CounterValue>;
  readonly monotonicNs: bigint;
  readonly instantJoules: ReadonlyMap<number, number>;
  readonly wrapCounts: ReadonlyMap<number, bigint>;
  readonly discontinuityCounts: ReadonlyMap<number, number>;
  readonly wrapDiscontinuous: ReadonlySet<number>;
}

type MeterPhase = "idle" | "starting" | "running" | "stopping";

/**
 * Measure the energy of tagged code phases through a Wattch daemon.
 *
 *     const meter = new EnergyMeter();  // auto-detects the daemon socket
 *     await meter.start("setup");
 *     ...
 *     await meter.record("compute");
 *     ...
 *     await meter.stop();
 *     const trace = meter.trace;
 *
 * Pass `intervalMs: 0` for milestone-only capture (ADR 0003): the daemon
 * reads hardware counters only at start(), each record(), and stop(), with
 * zero periodic wake-ups in between.
 */
export class EnergyMeter {
  readonly socketPath: string | undefined;
  readonly intervalMs: number;
  readonly sourceIds: readonly number[] | undefined;
  readonly firstSampleTimeoutMs: number;

  private phase: MeterPhase = "idle";
  private stopping: Promise<void> | null = null;
  private client: WattchClient | null = null;
  private runId = "";
  private milestoneOnly = false;
  private milestoneSeq = 0;
  private readerError: Error | null = null;
  private finalStopAck: StopCaptureAck | null = null;
  private firstBatchSeen = false;
  private readonly listeners = new Set<() => void>();

  private sources = new Map<number, SourceDescriptor>();
  private latest = new Map<number, CounterValue>();
  private latestWraps = new Map<number, bigint>();
  private discontinuityCounts = new Map<number, number>();
  private latestDiscontinuous = new Set<number>();
  private latestNs = 0n;
  private instantLast = new Map<number, readonly [bigint, number]>();
  private instantJoules = new Map<number, number>();
  private markers: Marker[] = [];
  private cachedTrace: EnergyTrace | null = null;

  constructor(options: EnergyMeterOptions = {}) {
    this.socketPath = options.socketPath;
    this.intervalMs = options.intervalMs ?? 10;
    this.sourceIds = options.sourceIds === undefined ? undefined : [...options.sourceIds];
    this.firstSampleTimeoutMs = options.firstSampleTimeoutMs ?? 5000;
    if (!Number.isFinite(this.firstSampleTimeoutMs) || this.firstSampleTimeoutMs <= 0) {
      throw new RangeError("firstSampleTimeoutMs must be a positive number of milliseconds");
    }
  }

  // -- lifecycle --------------------------------------------------------------

  async start(tag = "start"): Promise<void> {
    if (this.phase !== "idle") throw new WattchError("meter already started");
    this.phase = "starting";
    this.cachedTrace = null;
    this.markers = [];
    this.readerError = null;
    this.finalStopAck = null;
    this.firstBatchSeen = false;
    this.milestoneOnly = this.intervalMs === 0;
    this.milestoneSeq = 0;
    this.latest = new Map();
    this.latestWraps = new Map();
    this.discontinuityCounts = new Map();
    this.latestDiscontinuous = new Set();
    this.latestNs = 0n;
    this.instantLast = new Map();
    this.runId = newRunId("jswattch-meter");

    let client: WattchClient;
    try {
      client = await WattchClient.connect({
        socketPath: this.socketPath,
        clientName: "jswattch-meter",
      });
    } catch (error) {
      this.phase = "idle";
      throw error;
    }
    this.client = client;
    try {
      this.sources = new Map(client.sources.map((source) => [source.localSourceId, source]));
      this.instantJoules = new Map(
        [...this.sources]
          .filter(([, s]) => s.temporality === "INSTANT" && POWER_UNIT_TO_WATTS.has(s.unit))
          .map(([id]) => [id, 0]),
      );
      await client.startCapture(this.runId, {
        intervalMs: this.intervalMs,
        sourceIds: this.sourceIds,
        eventReads: this.milestoneOnly,
        onRawBatch: (batch) => this.onBatch(batch),
        onError: (error) => this.onReaderError(error),
      });
    } catch (error) {
      await this.release();
      throw error;
    }

    const gotFirstBatch = await this.waitFor(
      () => this.firstBatchSeen || this.readerError !== null,
      this.firstSampleTimeoutMs,
    );
    if (!gotFirstBatch) {
      this.phase = "running";
      try {
        await this.stop();
      } catch {
        // The missing first sample is the failure to report.
      }
      throw new WattchError(`no samples from daemon within ${this.firstSampleTimeoutMs} ms`);
    }
    if (this.readerError !== null) {
      const error = this.takeReaderError();
      await this.release();
      throw new WattchError(`capture reader failed: ${error.message}`, { cause: error });
    }
    this.phase = "running";
    this.mark(tag);
  }

  async record(tag: string): Promise<void> {
    if (this.phase !== "running" || this.client === null) {
      throw new WattchError("meter is not running");
    }
    if (this.milestoneOnly) {
      this.milestoneSeq += 1;
      await this.client.recordEvent(this.runId, `milestone-${this.milestoneSeq}`, "MILESTONE", {
        tag,
      });
    }
    this.mark(tag);
  }

  /** Stop the capture and close the socket; a no-op when not running. */
  stop(): Promise<void> {
    if (this.phase === "idle") return Promise.resolve();
    if (this.stopping !== null) return this.stopping;
    if (this.phase !== "running") {
      return Promise.reject(new WattchError("meter is still starting"));
    }
    this.phase = "stopping";
    this.stopping = this.stopRunning().finally(() => {
      this.stopping = null;
    });
    return this.stopping;
  }

  async [Symbol.asyncDispose](): Promise<void> {
    await this.stop();
  }

  // -- results ----------------------------------------------------------------

  /** The tagged phases of the last measurement; available once stopped. */
  get trace(): EnergyTrace {
    if (this.phase !== "idle") throw new WattchError("stop the meter before reading the trace");
    if (this.cachedTrace === null) this.cachedTrace = this.buildTrace();
    return this.cachedTrace;
  }

  /** Cumulative energy domains (source paths) advertised by the daemon. */
  get domains(): string[] {
    return domainsOf(this.sources.values());
  }

  /** The daemon's StopCaptureAck for the last measurement, if it stopped cleanly. */
  get stopAck(): StopCaptureAck | null {
    return this.finalStopAck;
  }

  // -- internals --------------------------------------------------------------

  private async stopRunning(): Promise<void> {
    const client = this.client;
    if (client === null) {
      this.phase = "idle";
      return;
    }
    try {
      if (!this.milestoneOnly) {
        // Wait for one sample newer than any ingested so far before stopping,
        // so phases shorter than the sampling interval do not report 0 J;
        // they may include up to one extra interval of idle energy instead.
        // When synchronous work blocked the event loop, a queued batch
        // satisfies this, so the last sample can then predate stop() by up
        // to one interval.
        const seenNs = this.latestNs;
        await this.waitFor(
          () => this.latestNs > seenNs || this.readerError !== null,
          Math.max(3 * this.intervalMs, 100),
        );
      }
      try {
        const { ack } = await client.stopCapture(this.runId);
        this.finalStopAck = ack;
      } catch (error) {
        // A reader failure is the root cause of a failed stop; report that.
        if (this.readerError === null) throw error;
      }
    } finally {
      await this.release();
    }
    if (this.readerError !== null) {
      const error = this.takeReaderError();
      throw new WattchError(`capture reader failed: ${error.message}`, { cause: error });
    }
    // Every batch precedes the StopCaptureAck, so the final marker sees all
    // of them: the milestone closing batch, and any periodic batches still
    // queued in the socket when the wait above ended.
    this.mark("__stop__");
  }

  private async release(): Promise<void> {
    const client = this.client;
    this.client = null;
    this.phase = "idle";
    if (client !== null) await client.close();
  }

  private takeReaderError(): Error {
    const error = this.readerError ?? new WattchError("unknown capture reader failure");
    this.readerError = null;
    return error;
  }

  private onReaderError(error: Error): void {
    if (this.readerError === null) this.readerError = error;
    this.notify();
  }

  private onBatch(batch: RawSampleBatch): void {
    try {
      if (this.readerError === null) this.ingest(batch);
    } catch (error) {
      this.readerError = error instanceof Error ? error : new WattchError(String(error));
    } finally {
      this.firstBatchSeen = true;
      this.notify();
    }
  }

  private notify(): void {
    for (const listener of [...this.listeners]) listener();
  }

  /** Resolve true once `predicate` holds, or false after `timeoutMs`. */
  private waitFor(predicate: () => boolean, timeoutMs: number): Promise<boolean> {
    if (predicate()) return Promise.resolve(true);
    return new Promise((resolve) => {
      const finish = (satisfied: boolean): void => {
        clearTimeout(timer);
        this.listeners.delete(listener);
        resolve(satisfied);
      };
      const listener = (): void => {
        if (predicate()) finish(true);
      };
      const timer = setTimeout(() => finish(false), timeoutMs);
      this.listeners.add(listener);
    });
  }

  private mark(tag: string): void {
    this.markers.push({
      tag,
      wallS: performance.now() / 1000,
      cumulative: new Map(this.latest),
      monotonicNs: this.latestNs,
      instantJoules: new Map(this.instantJoules),
      wrapCounts: new Map(this.latestWraps),
      discontinuityCounts: new Map(this.discontinuityCounts),
      wrapDiscontinuous: new Set(this.latestDiscontinuous),
    });
  }

  private ingest(batch: RawSampleBatch): void {
    for (const sample of batch.samples) {
      const descriptor = this.sources.get(sample.sourceId);
      if (descriptor === undefined) {
        throw new WattchError(`daemon sent sample for unknown source id ${sample.sourceId}`);
      }
      const value = counterValue(sample);
      this.latest.set(sample.sourceId, value);
      if (sample.wrapCount !== null) this.latestWraps.set(sample.sourceId, sample.wrapCount);
      if (sample.wrapDiscontinuous) {
        this.latestDiscontinuous.add(sample.sourceId);
        this.discontinuityCounts.set(
          sample.sourceId,
          (this.discontinuityCounts.get(sample.sourceId) ?? 0) + 1,
        );
      } else {
        this.latestDiscontinuous.delete(sample.sourceId);
      }
      if (sample.monotonicNs > this.latestNs) this.latestNs = sample.monotonicNs;
      const joules = this.instantJoules.get(sample.sourceId);
      if (joules !== undefined) {
        // Streaming trapezoid: constant memory however long the capture runs.
        const watts = Number(value) * (POWER_UNIT_TO_WATTS.get(descriptor.unit) as number);
        const previous = this.instantLast.get(sample.sourceId);
        if (previous !== undefined) {
          this.instantJoules.set(
            sample.sourceId,
            joules + trapezoidalJoules([previous, [sample.monotonicNs, watts]]),
          );
        }
        this.instantLast.set(sample.sourceId, [sample.monotonicNs, watts]);
      }
    }
  }

  private buildTrace(): EnergyTrace {
    // Pick top-level domains among the captured sources only: a parent the
    // caller did not request must not hide its captured children. An empty
    // or missing source list captures every source.
    const sourceIds = this.sourceIds;
    const captured = [...this.sources]
      .filter(([id]) => sourceIds === undefined || sourceIds.length === 0 || sourceIds.includes(id))
      .map(([, descriptor]) => descriptor);
    const topLevelDomains = selectTopLevelCumulativeDomains(captured);
    const samples: EnergySample[] = [];
    for (let index = 1; index < this.markers.length; index += 1) {
      const begin = this.markers[index - 1] as Marker;
      const end = this.markers[index] as Marker;
      const energy: Record<string, number> = {};
      for (const [sourceId, descriptor] of this.sources) {
        if (descriptor.temporality !== "CUMULATIVE") continue;
        const scale = ENERGY_UNIT_TO_JOULES.get(descriptor.unit);
        if (scale === undefined) continue;
        const startValue = begin.cumulative.get(sourceId);
        const endValue = end.cumulative.get(sourceId);
        if (startValue === undefined || endValue === undefined) continue;
        const discontinuous =
          end.wrapDiscontinuous.has(sourceId) ||
          (end.discontinuityCounts.get(sourceId) ?? 0) >
            (begin.discontinuityCounts.get(sourceId) ?? 0);
        const delta = cumulativeDelta(startValue, endValue, descriptor.maxValue, {
          wrapCountStart: begin.wrapCounts.get(sourceId) ?? null,
          wrapCountEnd: end.wrapCounts.get(sourceId) ?? null,
          wrapDiscontinuous: discontinuous,
        });
        energy[descriptor.sourcePath] = delta * scale;
      }

      const estimated: Record<string, number> = {};
      for (const sourceId of this.instantJoules.keys()) {
        const descriptor = this.sources.get(sourceId) as SourceDescriptor;
        const beginJoules = begin.instantJoules.get(sourceId) ?? 0;
        const endJoules = end.instantJoules.get(sourceId) ?? beginJoules;
        if (endJoules > beginJoules) estimated[descriptor.sourcePath] = endJoules - beginJoules;
      }

      samples.push(
        new EnergySample({
          tag: begin.tag,
          durationS: end.wallS - begin.wallS,
          energy,
          estimatedEnergy: estimated,
          topLevelDomains,
        }),
      );
    }
    return new EnergyTrace(samples);
  }
}
