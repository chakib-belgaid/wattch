/** EnergyMeter against the scripted fake daemon (port of pywattch's test_meter.py). */

import assert from "node:assert/strict";
import { setTimeout as sleep } from "node:timers/promises";
import { afterEach, test } from "node:test";

import { WattchConnectionError, WattchError } from "../src/errors.js";
import { FrameKind } from "../src/frames.js";
import { EnergyMeter } from "../src/meter.js";
import {
  DRAM_DESCRIPTOR,
  FakeDaemon,
  MICROJOULE_DESCRIPTOR,
  type FakeDaemonOptions,
  type Reading,
  type WireDescriptor,
} from "./helpers/fake-daemon.js";

function close(actual: number, expected: number, tolerance = 1e-9): void {
  assert.ok(Math.abs(actual - expected) <= tolerance, `${actual} is not close to ${expected}`);
}

function wattchError(pattern: RegExp): (error: unknown) => boolean {
  return (error) => error instanceof WattchError && pattern.test(error.message);
}

const daemons: FakeDaemon[] = [];

async function fake(options: FakeDaemonOptions = {}): Promise<FakeDaemon> {
  const daemon = await FakeDaemon.start(options);
  daemons.push(daemon);
  return daemon;
}

afterEach(async () => {
  for (const daemon of daemons.splice(0)) await daemon.close();
});

function scripted(readings: Reading[][]): (tick: number) => Reading[] {
  return (tick) => readings[Math.min(tick, readings.length - 1)] ?? [];
}

function gpuDescriptors(): WireDescriptor[] {
  const base = {
    node_id: "fake-node",
    backend: "nvidia-nvml",
    evidence_class: "RAW_SENSOR_READING",
    parent_source_uid: null,
    clock_domain: "monotonic",
    sampling_mode: "POLLED",
    nominal_period_ns: null,
    max_value: null,
    resolution: null,
    labels: { gpu_index: "0" },
  };
  return [
    {
      ...base,
      local_source_id: 1,
      source_uid: "nvidia-nvml://fake-node/gpu/0/energy",
      kind: "GPU_ENERGY",
      unit: "MILLIJOULE",
      temporality: "CUMULATIVE",
      source_path: "gpu/0/energy",
    },
    {
      ...base,
      local_source_id: 2,
      source_uid: "nvidia-nvml://fake-node/gpu/0/power",
      kind: "GPU_POWER",
      unit: "MILLIWATT",
      temporality: "INSTANT",
      source_path: "gpu/0/power",
    },
  ];
}

test("multi-tag trace from periodic sampling", async () => {
  const daemon = await fake();
  const meter = new EnergyMeter({ socketPath: daemon.socketPath, intervalMs: 5 });
  await meter.start("phase1");
  await sleep(50);
  await meter.record("phase2");
  await sleep(50);
  await meter.stop();

  const trace = meter.trace;
  assert.deepEqual(
    [...trace].map((sample) => sample.tag),
    ["phase1", "phase2"],
  );
  for (const sample of trace) {
    assert.ok(sample.durationS > 0.02);
    assert.ok((sample.energy["cpu/package/0/energy"] ?? 0) > 0);
    assert.ok((sample.energy["cpu/package/0/dram/energy"] ?? 0) > 0);
    // GPU instant power (10 W constant) integrates to roughly 10 W x duration.
    assert.ok((sample.estimatedEnergy["gpu/0/power"] ?? 0) > 0);
  }
  close(trace.totalJoules, trace.samples.reduce((total, sample) => total + sample.totalJoules, 0));
  assert.equal(meter.stopAck?.runId.startsWith("jswattch-meter-"), true);
  const hello = daemon.requests.find(([kind]) => kind === FrameKind.HELLO_REQUEST)?.[1];
  assert.equal(hello?.client_name, "jswattch-meter");
});

test("meter domains are the cumulative energy sources", async () => {
  const daemon = await fake();
  const meter = new EnergyMeter({ socketPath: daemon.socketPath, intervalMs: 5 });
  await meter.start();
  await meter.stop();
  assert.deepEqual(new Set(meter.domains), new Set(["cpu/package/0/energy", "cpu/package/0/dram/energy"]));
});

test("lifecycle errors are explicit", async () => {
  const daemon = await fake();
  const meter = new EnergyMeter({ socketPath: daemon.socketPath, intervalMs: 5 });
  await assert.rejects(meter.record("x"), wattchError(/not running/));
  await meter.stop(); // no-op when idle
  await meter.start();
  try {
    assert.throws(() => meter.trace, wattchError(/stop the meter before reading the trace/));
    await assert.rejects(meter.start(), wattchError(/already started/));
  } finally {
    await meter.stop();
  }
  assert.equal(meter.trace.length, 1);
});

test("total excludes nested child domains", async () => {
  const daemon = await fake();
  const meter = new EnergyMeter({ socketPath: daemon.socketPath, intervalMs: 5 });
  await meter.start();
  await sleep(40);
  await meter.stop();
  const sample = meter.trace.samples[0]!;
  assert.ok((sample.energy["cpu/package/0/dram/energy"] ?? 0) > 0);
  // DRAM is a child of package-0 and must not be double counted.
  close(sample.totalJoules, sample.energy["cpu/package/0/energy"]!);
});

test("a child-only capture counts the child", async () => {
  const daemon = await fake();
  const meter = new EnergyMeter({
    socketPath: daemon.socketPath,
    intervalMs: 5,
    sourceIds: [DRAM_DESCRIPTOR.local_source_id as number],
  });
  await meter.start("dram-only");
  await sleep(50);
  await meter.stop();
  const sample = meter.trace.samples[0]!;
  assert.deepEqual(Object.keys(sample.energy), ["cpu/package/0/dram/energy"]);
  assert.ok(sample.totalJoules > 0);
  close(sample.totalJoules, sample.energy["cpu/package/0/dram/energy"]!);
});

test("an empty source list captures and totals every source", async () => {
  const daemon = await fake();
  const meter = new EnergyMeter({ socketPath: daemon.socketPath, intervalMs: 5, sourceIds: [] });
  await meter.start("all");
  await sleep(50);
  await meter.stop();
  const sample = meter.trace.samples[0]!;
  assert.ok(sample.energy["cpu/package/0/energy"]! > 0);
  close(sample.totalJoules, sample.energy["cpu/package/0/energy"]!);
});

test("milestone-only capture uses exact boundaries and multi-wrap counts", async () => {
  // Three batches: start (tick 0), record("phase2") (tick 1), stop (tick 2).
  // Two hardware wraps between tick 0 and 1, none between tick 1 and 2.
  const daemon = await fake({
    descriptors: [MICROJOULE_DESCRIPTOR],
    readings: scripted([
      [[1, { type: "i64", value: 900_000n }, { wrap_count: 0n }]],
      [[1, { type: "i64", value: 100_000n }, { wrap_count: 2n }]],
      [[1, { type: "i64", value: 350_000n }, { wrap_count: 2n }]],
    ]),
  });
  const meter = new EnergyMeter({ socketPath: daemon.socketPath, intervalMs: 0 });
  await meter.start("phase1");
  await sleep(20);
  await meter.record("phase2");
  await sleep(20);
  await meter.stop();
  const trace = meter.trace;
  assert.equal(trace.length, 2);
  // phase1: (2 - 0) * 1_000_000 + (100_000 - 900_000) = 1_200_000 uJ = 1.2 J
  assert.equal(trace.samples[0]?.tag, "phase1");
  close(trace.samples[0]!.totalJoules, 1.2);
  // phase2: 350_000 - 100_000 = 250_000 uJ = 0.25 J
  assert.equal(trace.samples[1]?.tag, "phase2");
  close(trace.samples[1]!.totalJoules, 0.25);
  assert.equal(meter.stopAck?.batchesSent, 3n);
  const event = daemon.requests.find(([kind]) => kind === FrameKind.RECORD_EVENT)?.[1];
  assert.deepEqual(event, {
    event_id: "milestone-1",
    kind: "MILESTONE",
    labels: { tag: "phase2" },
    run_id: meter.stopAck?.runId,
  });
});

test("a wrap discontinuity refuses to produce a trace", async () => {
  const daemon = await fake({
    descriptors: [MICROJOULE_DESCRIPTOR],
    readings: scripted([
      [[1, { type: "i64", value: 100n }, { wrap_count: 0n }]],
      [[1, { type: "i64", value: 200n }, { wrap_count: 0n, wrap_discontinuous: true }]],
    ]),
  });
  const meter = new EnergyMeter({ socketPath: daemon.socketPath, intervalMs: 0 });
  await meter.start();
  await meter.stop();
  assert.throws(() => meter.trace, wattchError(/discontinuity/));
});

test("millijoule GPU energy converts without double counting power", async () => {
  const daemon = await fake({
    descriptors: gpuDescriptors(),
    readings: scripted([
      [
        [1, { type: "i64", value: 10_000n }],
        [2, { type: "i64", value: 150_000n }],
      ],
      [
        [1, { type: "i64", value: 12_500n }],
        [2, { type: "i64", value: 150_000n }],
      ],
    ]),
  });
  const meter = new EnergyMeter({ socketPath: daemon.socketPath, intervalMs: 0 });
  await meter.start("infer");
  await sleep(20);
  await meter.stop();
  const sample = meter.trace.samples[0]!;
  // 2500 mJ = 2.5 J from cumulative GPU_ENERGY; INSTANT power is an estimate only.
  close(sample.energy["gpu/0/energy"]!, 2.5);
  close(sample.totalJoules, 2.5);
  assert.ok((sample.estimatedEnergy["gpu/0/power"] ?? 0) > 0);
});

test("a GPU-only capture on a CPU+GPU daemon counts the GPU", async () => {
  const [gpuEnergy] = gpuDescriptors();
  const daemon = await fake({
    descriptors: [
      {
        ...MICROJOULE_DESCRIPTOR,
        source_uid: "linux-rapl://fake-node/powercap/intel-rapl/0/energy",
        source_path: "powercap/intel-rapl/0/energy",
        max_value: null,
        labels: { driver_namespace: "intel-rapl" },
      },
      { ...gpuEnergy, local_source_id: 2 },
    ],
    readings: scripted([
      [
        [1, { type: "i64", value: 1_000_000n }],
        [2, { type: "i64", value: 10_000n }],
      ],
      [
        [1, { type: "i64", value: 4_000_000n }],
        [2, { type: "i64", value: 12_500n }],
      ],
    ]),
  });
  const meter = new EnergyMeter({ socketPath: daemon.socketPath, intervalMs: 0, sourceIds: [2] });
  await meter.start("gpu-only");
  await meter.stop();
  const sample = meter.trace.samples[0]!;
  close(sample.energy["gpu/0/energy"]!, 2.5);
  assert.deepEqual(sample.topLevelDomains, ["gpu/0/energy"]);
  close(sample.totalJoules, 2.5);
});

test("instant power integrates exactly with daemon timestamps above 2^53", async () => {
  const daemon = await fake({ monotonicBaseNs: 2n ** 60n });
  const meter = new EnergyMeter({ socketPath: daemon.socketPath, intervalMs: 5 });
  await meter.start();
  await sleep(60);
  await meter.stop();
  const sample = meter.trace.samples[0]!;
  const gpu = sample.estimatedEnergy["gpu/0/power"] ?? 0;
  // 10 W constant over the phase: at least a few intervals, at most the phase plus slack.
  assert.ok(gpu > 10 * 0.02, `gpu estimate ${gpu}`);
  assert.ok(gpu < 10 * (sample.durationS + 0.1), `gpu estimate ${gpu}`);
});

test("start fails when no sample arrives in time, and closes the socket", async () => {
  const daemon = await fake({ silent: true });
  const meter = new EnergyMeter({ socketPath: daemon.socketPath, intervalMs: 5, firstSampleTimeoutMs: 100 });
  await assert.rejects(meter.start(), wattchError(/no samples from daemon within 100 ms/));
  assert.ok(daemon.requests.some(([kind]) => kind === FrameKind.STOP_CAPTURE));
  // The meter is idle again (not "already started") after the failure.
  await assert.rejects(meter.start(), wattchError(/no samples from daemon/));
});

test("a sample the meter cannot use surfaces as a reader failure", async () => {
  const daemon = await fake({
    descriptors: [MICROJOULE_DESCRIPTOR],
    readings: () => [[1, { type: "bytes", value: [1, 2] }]],
  });
  const meter = new EnergyMeter({ socketPath: daemon.socketPath, intervalMs: 0 });
  await assert.rejects(meter.start(), wattchError(/capture reader failed: bytes sample has no numeric value/));
});

test("a dropped connection surfaces on stop and the meter is idle again", async () => {
  const daemon = await fake({ afterStart: (connection) => setTimeout(() => connection.destroy(), 20) });
  const meter = new EnergyMeter({ socketPath: daemon.socketPath, intervalMs: 5 });
  await meter.start();
  await sleep(50);
  await assert.rejects(meter.stop(), (error: unknown) => {
    assert.ok(error instanceof WattchError);
    assert.match(error.message, /capture reader failed: daemon closed the connection/);
    assert.ok(error.cause instanceof WattchConnectionError);
    return true;
  });
  await meter.stop(); // idle: no-op
});
