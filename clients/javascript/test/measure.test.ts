/** measureEnergy / withEnergyContext / measure against the scripted fake daemon. */

import assert from "node:assert/strict";
import { setTimeout as sleep } from "node:timers/promises";
import { afterEach, test } from "node:test";

import { WattchConnectionError } from "../src/errors.js";
import { FrameKind } from "../src/frames.js";
import { measure, measureEnergy, withEnergyContext } from "../src/measure.js";
import type { EnergyTrace } from "../src/meter.js";
import { FakeDaemon, type FakeDaemonOptions } from "./helpers/fake-daemon.js";

const daemons: FakeDaemon[] = [];

async function fake(options: FakeDaemonOptions = {}): Promise<FakeDaemon> {
  const daemon = await FakeDaemon.start(options);
  daemons.push(daemon);
  return daemon;
}

afterEach(async () => {
  for (const daemon of daemons.splice(0)) await daemon.close();
});

function stops(daemon: FakeDaemon): number {
  return daemon.requests.filter(([kind]) => kind === FrameKind.STOP_CAPTURE).length;
}

test("measureEnergy keeps arguments, this, name and return value", async () => {
  const daemon = await fake();
  const traces: EnergyTrace[] = [];
  const target = {
    factor: 3,
    async busy(this: { factor: number }, value: number): Promise<number> {
      await sleep(30);
      return value * this.factor;
    },
  };
  const measured = measureEnergy(target.busy, {
    socketPath: daemon.socketPath,
    intervalMs: 5,
    handler: (trace) => {
      traces.push(trace);
    },
  });
  assert.equal(measured.name, "busy");
  assert.equal(await measured.call(target, 14), 42);
  assert.equal(traces.length, 1);
  const sample = traces[0]!.samples[0]!;
  assert.equal(sample.tag, "busy");
  assert.ok(sample.energy["cpu/package/0/energy"]! > 0);
});

test("measureEnergy wraps sync functions and honours tag and handler objects", async () => {
  const daemon = await fake();
  const tags: string[] = [];
  const add = measureEnergy((a: number, b: number) => a + b, {
    socketPath: daemon.socketPath,
    intervalMs: 5,
    tag: "sum",
    handler: {
      process: async (trace) => {
        tags.push(...[...trace].map((sample) => sample.tag));
      },
    },
  });
  assert.equal(await add(2, 3), 5);
  assert.equal(await add(4, 5), 9);
  assert.deepEqual(tags, ["sum", "sum"]);
  assert.equal(stops(daemon), 2);
});

test("an anonymous function is tagged 'start'", async () => {
  const daemon = await fake();
  const traces: EnergyTrace[] = [];
  const { value, trace } = await measure(
    [() => "done"][0]!,
    { socketPath: daemon.socketPath, intervalMs: 5, handler: (t) => void traces.push(t) },
  );
  assert.equal(value, "done");
  assert.equal(trace.samples[0]?.tag, "start");
  assert.deepEqual(traces, [trace]);
});

test("measureEnergy rethrows fn's error unchanged after stopping the meter", async () => {
  const daemon = await fake();
  const boom = new Error("boom");
  const traces: EnergyTrace[] = [];
  const failing = measureEnergy(
    async () => {
      await sleep(10);
      throw boom;
    },
    { socketPath: daemon.socketPath, intervalMs: 5, handler: (trace) => void traces.push(trace) },
  );
  await assert.rejects(failing(), (error) => error === boom);
  assert.equal(stops(daemon), 1);
  // As in pywattch, the handler still receives the failed call's trace.
  assert.equal(traces.length, 1);
});

test("fn's error wins over a handler error and a failed stop", async () => {
  const daemon = await fake({ afterStart: (connection) => setTimeout(() => connection.destroy(), 10) });
  const boom = new Error("boom");
  const failing = measureEnergy(
    async () => {
      await sleep(30);
      throw boom;
    },
    {
      socketPath: daemon.socketPath,
      intervalMs: 5,
      handler: () => {
        throw new Error("handler");
      },
    },
  );
  await assert.rejects(failing(), (error) => error === boom);
});

test("a handler error surfaces when fn succeeds", async () => {
  const daemon = await fake();
  const broken = new Error("handler broke");
  const ok = measureEnergy(() => 1, {
    socketPath: daemon.socketPath,
    intervalMs: 5,
    handler: () => {
      throw broken;
    },
  });
  await assert.rejects(ok(), (error) => error === broken);
  assert.equal(stops(daemon), 1);
});

test("fn is not called when the daemon is unreachable", async () => {
  let called = false;
  const never = measureEnergy(
    () => {
      called = true;
    },
    { socketPath: "/nonexistent/wattch.sock", handler: () => undefined },
  );
  await assert.rejects(never(), WattchConnectionError);
  assert.equal(called, false);
});

test("withEnergyContext records phases and returns the callback's value", async () => {
  const daemon = await fake();
  const traces: EnergyTrace[] = [];
  const result = await withEnergyContext(
    { socketPath: daemon.socketPath, intervalMs: 5, tag: "setup", handler: (t) => void traces.push(t) },
    async (ctx) => {
      await sleep(30);
      await ctx.record("work");
      await sleep(30);
      return "finished";
    },
  );
  assert.equal(result, "finished");
  assert.deepEqual(
    [...traces[0]!].map((sample) => sample.tag),
    ["setup", "work"],
  );
});

test("withEnergyContext propagates the callback's error and stops the meter", async () => {
  const daemon = await fake();
  const boom = new TypeError("bad input");
  await assert.rejects(
    withEnergyContext(
      { socketPath: daemon.socketPath, intervalMs: 0, handler: () => undefined },
      async (ctx) => {
        await ctx.record("half");
        throw boom;
      },
    ),
    (error) => error === boom,
  );
  assert.equal(stops(daemon), 1);
});

test("measure returns the value and trace without requiring a handler", async () => {
  const daemon = await fake();
  const { value, trace } = await measure(
    async function solve() {
      await sleep(20);
      return 7;
    },
    { socketPath: daemon.socketPath, intervalMs: 0 },
  );
  assert.equal(value, 7);
  assert.equal(trace.samples[0]?.tag, "solve");
  assert.ok(trace.totalJoules > 0);
});
