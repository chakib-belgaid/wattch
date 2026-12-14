/** Integration against the real Rust wattch-testd, when a binary exists. */

import assert from "node:assert/strict";
import { setTimeout as sleep } from "node:timers/promises";
import { afterEach, beforeEach, describe, test } from "node:test";

import { WattchClient } from "../src/client.js";
import { measure, measureEnergy, withEnergyContext } from "../src/measure.js";
import { EnergyMeter, type EnergyTrace } from "../src/meter.js";
import type { RawSampleBatch } from "../src/messages.js";
import { startTestd, TESTD_SKIP, type Testd } from "./helpers/testd.js";

const PACKAGE = "cpu/package/0/energy";

/** Unix-socket handles still open in this process (one per open net.Socket). */
function openPipes(): number {
  // stdio pipes are created lazily on first access; create them first so
  // they are part of every count rather than appearing between two counts.
  void process.stdout;
  void process.stderr;
  return process.getActiveResourcesInfo().filter((name) => name === "PipeWrap").length;
}

describe("wattch-testd integration", { skip: TESTD_SKIP }, () => {
  let testd: Testd;

  beforeEach(async () => {
    testd = await startTestd();
  });

  afterEach(async () => {
    await testd.stop();
  });

  test("the client speaks to the Rust daemon", async () => {
    const client = await WattchClient.connect({ socketPath: testd.socketPath });
    try {
      assert.equal(client.hello.daemonName, "wattch-testd");
      assert.equal(client.sources.length, 6);
      const batches = await client.capture(100, { intervalMs: 10 });
      assert.ok(batches.length > 0);
      assert.ok(batches.every((batch) => batch.samples.length === 6));
    } finally {
      await client.close();
    }
  });

  test("batches queued while synchronous work blocks the event loop still drain on stop", async () => {
    const client = await WattchClient.connect({ socketPath: testd.socketPath });
    try {
      const seen: RawSampleBatch[] = [];
      await client.startCapture("run-blocked", { intervalMs: 10, onRawBatch: (batch) => seen.push(batch) });
      blockEventLoop(1500); // ~150 batches pile up in the socket
      const { ack } = await client.stopCapture("run-blocked");
      assert.ok(seen.length > 100, `expected the queued batches, got ${seen.length}`);
      assert.equal(ack.batchesSent, BigInt(seen.length));
    } finally {
      await client.close();
    }
  });

  test("measureEnergy measures synchronous CPU-bound work", async () => {
    let trace: EnergyTrace | null = null;
    const busy = measureEnergy(() => blockEventLoop(1500), {
      socketPath: testd.socketPath,
      handler: (t) => {
        trace = t;
      },
    });
    await busy();
    const measured = trace as EnergyTrace | null;
    assert.ok(measured !== null && measured.samples[0]!.energy["cpu/package/0/energy"]! > 0);
  });

  test("the meter's final phase counts every batch queued behind synchronous work", async () => {
    // ~200 queued batches span several socket reads; the stop marker must
    // come after all of them, not after the first read.
    const meter = new EnergyMeter({ socketPath: testd.socketPath, intervalMs: 10 });
    await meter.start();
    blockEventLoop(2000);
    await meter.stop();
    const batches = Number(meter.stopAck!.batchesSent);
    assert.ok(batches > 100, `expected a backlog, got ${batches} batches`);
    // The scenario's package counter ramps 0.42 J per read. The start marker
    // sits on the first batch (rarely the second, under load).
    const joules = meter.trace.samples[0]!.energy[PACKAGE]!;
    const ticks = Math.round(joules / 0.42);
    assert.ok(
      ticks >= batches - 2 && ticks <= batches - 1,
      `final phase covers ${ticks} of ${batches - 1} ticks`,
    );
  });

  test("the connection is reusable after a capture", async () => {
    const client = await WattchClient.connect({ socketPath: testd.socketPath });
    try {
      // A capture stopped while batches are still buffered drains cleanly...
      await client.startCapture("run-abandoned", { intervalMs: 10 });
      await sleep(25);
      const { batches } = await client.stopCapture("run-abandoned");
      assert.ok(batches.length > 0);
      // ...and the same connection captures again.
      const again = await client.capture(50, { intervalMs: 10 });
      assert.ok(again.length > 0);
    } finally {
      await client.close();
    }
  });

  test("the periodic energy meter measures package energy", async () => {
    const meter = new EnergyMeter({ socketPath: testd.socketPath, intervalMs: 10 });
    await meter.start();
    await sleep(80);
    await meter.stop();
    const trace = meter.trace;
    assert.equal(trace.length, 1);
    // The scenario's package counter ramps 0.42 J per tick, so energy is
    // strictly positive over any window.
    assert.ok(trace.samples[0]!.energy[PACKAGE]! > 0);
  });

  test("event_reads ties a raw batch to the event", async () => {
    const client = await WattchClient.connect({ socketPath: testd.socketPath });
    try {
      const seen: bigint[] = [];
      let opened: () => void = () => {};
      const opening = new Promise<void>((resolve) => {
        opened = resolve;
      });
      // A long interval keeps periodic reads away from the event: an event
      // within the daemon's minimum read spacing (10 ms) of the previous
      // read is stamped without a read.
      const ack = await client.startCapture("run-event-read", {
        intervalMs: 1000,
        eventReads: true,
        onRawBatch: (batch: RawSampleBatch) => {
          seen.push(batch.batchSequenceNo);
          opened();
        },
      });
      assert.equal(ack.eventReads, true);
      await opening;
      await sleep(30); // past the 10 ms spacing after the opening read
      // The read batch is written before the event's EventBatch, so it has
      // already been dispatched when recordEvent resolves.
      const { event } = await client.recordEvent("run-event-read", "e1", "TARGET_SPAWN");
      assert.ok(event.read !== null);
      assert.ok(event.read.readStartNs <= event.read.readEndNs);
      assert.ok(event.monotonicNs <= event.read.readStartNs);
      assert.ok(seen.includes(event.read.batchSequenceNo));
      await client.stopCapture("run-event-read");
    } finally {
      await client.close();
    }
  });

  test("the milestone-only meter reads exactly at start, record and stop", async () => {
    const meter = new EnergyMeter({ socketPath: testd.socketPath, intervalMs: 0 });
    await meter.start();
    await sleep(50);
    await meter.record("mid");
    await sleep(50);
    await meter.stop();
    const trace = meter.trace;
    assert.equal(trace.length, 2);
    assert.deepEqual(
      [...trace].map((sample) => sample.tag),
      ["start", "mid"],
    );
    assert.ok(trace.samples[0]!.energy[PACKAGE]! > 0);
    assert.ok(trace.samples[1]!.energy[PACKAGE]! > 0);
    assert.ok(meter.stopAck !== null);
    assert.equal(meter.stopAck.batchesSent, 3n);
  });

  test("measureEnergy measures each call end to end", async () => {
    const traces: EnergyTrace[] = [];
    const work = measureEnergy(
      async function work(ms: number) {
        await sleep(ms);
        return ms * 2;
      },
      { socketPath: testd.socketPath, handler: (trace) => void traces.push(trace) },
    );
    assert.equal(await work(40), 80);
    assert.equal(traces.length, 1);
    assert.equal(traces[0]!.samples[0]!.tag, "work");
    assert.ok(traces[0]!.samples[0]!.energy[PACKAGE]! > 0);
    assert.ok(traces[0]!.totalJoules > 0);
  });

  test("measureEnergy rethrows and still closes the daemon socket", async () => {
    const pipesBefore = openPipes();
    const boom = new RangeError("model diverged");
    const traces: EnergyTrace[] = [];
    const train = measureEnergy(
      async () => {
        await sleep(20);
        throw boom;
      },
      { socketPath: testd.socketPath, handler: (trace) => void traces.push(trace) },
    );
    await assert.rejects(train(), (error) => error === boom);
    assert.equal(traces.length, 1);
    assert.equal(openPipes(), pipesBefore);
  });

  test("withEnergyContext measures named phases end to end", async () => {
    const traces: EnergyTrace[] = [];
    const result = await withEnergyContext(
      { socketPath: testd.socketPath, tag: "load", handler: (trace) => void traces.push(trace) },
      async (ctx) => {
        await sleep(40);
        await ctx.record("compute");
        await sleep(40);
        return "ok";
      },
    );
    assert.equal(result, "ok");
    const trace = traces[0]!;
    assert.deepEqual(
      [...trace].map((sample) => sample.tag),
      ["load", "compute"],
    );
    assert.ok(trace.samples.every((sample) => sample.energy[PACKAGE]! > 0));
  });

  test("withEnergyContext in milestone mode rethrows the callback's error", async () => {
    const pipesBefore = openPipes();
    const boom = new Error("phase failed");
    await assert.rejects(
      withEnergyContext(
        { socketPath: testd.socketPath, intervalMs: 0, handler: () => undefined },
        async (ctx) => {
          await sleep(20);
          await ctx.record("second");
          throw boom;
        },
      ),
      (error) => error === boom,
    );
    assert.equal(openPipes(), pipesBefore);
  });

  test("measure returns the value and its trace end to end", async () => {
    const { value, trace } = await measure(
      async function solve() {
        await sleep(30);
        return 42;
      },
      { socketPath: testd.socketPath, intervalMs: 0 },
    );
    assert.equal(value, 42);
    assert.equal(trace.samples[0]!.tag, "solve");
    assert.ok(trace.samples[0]!.energy[PACKAGE]! > 0);
    // Nested core/dram are excluded from the total: it equals the package delta.
    assert.equal(trace.totalJoules, trace.samples[0]!.energy[PACKAGE]);
    assert.ok(trace.samples[0]!.estimatedEnergy["gpu/0/power"]! > 0);
  });
});

/** Synchronous CPU-bound work: the event loop cannot run while it spins. */
function blockEventLoop(ms: number): void {
  const until = performance.now() + ms;
  while (performance.now() < until) {
    // spin
  }
}
