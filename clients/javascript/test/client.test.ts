/** WattchClient against the scripted fake daemon: handshake, validation and failure paths. */

import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import net from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { afterEach, describe, test } from "node:test";

import {
  CLIENT_VERSION,
  defaultSocketCandidates,
  defaultSocketPath,
  firstExisting,
  RUN_WATTCH_SOCKET,
  WattchClient,
} from "../src/client.js";
import {
  WattchConnectionError,
  WattchDaemonError,
  WattchError,
  WattchProtocolError,
} from "../src/errors.js";
import { FrameKind } from "../src/frames.js";
import type { EventBatch, RawSampleBatch } from "../src/messages.js";
import { FakeDaemon, type FakeDaemonOptions } from "./helpers/fake-daemon.js";
import { PACKAGE_ROOT } from "./helpers/testd.js";

function errorOf<T extends Error>(
  type: new (...args: never[]) => T,
  pattern: RegExp,
): (error: unknown) => boolean {
  return (error) => error instanceof type && pattern.test(error.message);
}

const daemons: FakeDaemon[] = [];
const clients: WattchClient[] = [];

async function fake(options: FakeDaemonOptions = {}): Promise<FakeDaemon> {
  const daemon = await FakeDaemon.start(options);
  daemons.push(daemon);
  return daemon;
}

async function connect(daemon: FakeDaemon, extra = {}): Promise<WattchClient> {
  const client = await WattchClient.connect({ socketPath: daemon.socketPath, ...extra });
  clients.push(client);
  return client;
}

/** An onError callback and a promise of the first error it receives. */
function errorSignal(): { onError: (error: Error) => void; error: Promise<Error> } {
  let onError: (error: Error) => void = () => {};
  const error = new Promise<Error>((resolve) => {
    onError = resolve;
  });
  return { onError, error };
}

afterEach(async () => {
  for (const client of clients.splice(0)) await client.close();
  for (const daemon of daemons.splice(0)) await daemon.close();
});

describe("handshake", () => {
  test("sends HelloRequest and exposes the validated HelloResponse", async () => {
    const daemon = await fake();
    const client = await connect(daemon);
    assert.equal(client.hello.daemonName, "fake-daemon");
    assert.equal(client.nodeId, "fake-node");
    assert.equal(client.protocolVersion, "0.4.0");
    assert.equal(client.clockInstanceId, "fake-clock-instance");
    assert.deepEqual(
      client.sources.map((source) => source.sourcePath),
      ["cpu/package/0/energy", "cpu/package/0/dram/energy", "gpu/0/power"],
    );
    assert.equal(client.sourceById(3).unit, "WATT");
    assert.throws(() => client.sourceById(99), RangeError);
    assert.deepEqual(daemon.requests[0], [
      FrameKind.HELLO_REQUEST,
      { client_name: "jswattch", client_version: CLIENT_VERSION, protocol_version: "0.4.0" },
    ]);
  });

  test("CLIENT_VERSION matches package.json", () => {
    const pkg = JSON.parse(readFileSync(path.join(PACKAGE_ROOT, "package.json"), "utf8")) as {
      version: string;
    };
    assert.equal(CLIENT_VERSION, pkg.version);
  });

  test("accepts a patch-level protocol difference", async () => {
    const client = await connect(await fake({ protocolVersion: "0.4.9" }));
    assert.equal(client.protocolVersion, "0.4.9");
  });

  test("rejects an incompatible daemon protocol", async () => {
    const daemon = await fake({ protocolVersion: "0.3.0" });
    await assert.rejects(
      WattchClient.connect({ socketPath: daemon.socketPath }),
      errorOf(WattchProtocolError, /daemon protocol "0\.3\.0" is not compatible/),
    );
  });

  test("rejects an empty clock_instance_id", async () => {
    const daemon = await fake({ clockInstanceId: " " });
    await assert.rejects(
      WattchClient.connect({ socketPath: daemon.socketPath }),
      errorOf(WattchProtocolError, /clock_instance_id must not be empty/),
    );
  });

  test("rejects duplicate source ids and foreign nodes", async () => {
    const source = {
      local_source_id: 1,
      source_uid: "u1",
      node_id: "fake-node",
      backend: "b",
      kind: "k",
      unit: "JOULE",
      temporality: "CUMULATIVE",
      evidence_class: "e",
      source_path: "p",
      clock_domain: "monotonic",
      sampling_mode: "SYNTHETIC",
    };
    const duplicate = await fake({ descriptors: [source, { ...source, source_uid: "u2" }] });
    await assert.rejects(
      WattchClient.connect({ socketPath: duplicate.socketPath }),
      errorOf(WattchProtocolError, /duplicate local source id 1/),
    );
    const foreign = await fake({ descriptors: [{ ...source, node_id: "other" }] });
    await assert.rejects(
      WattchClient.connect({ socketPath: foreign.socketPath }),
      errorOf(WattchProtocolError, /belongs to node "other"/),
    );
    const blank = await fake({ descriptors: [{ ...source, unit: "" }] });
    await assert.rejects(
      WattchClient.connect({ socketPath: blank.socketPath }),
      errorOf(WattchProtocolError, /field unit must be a non-empty string/),
    );
  });

  test("times out a silent daemon", async () => {
    const daemon = await fake({ answerHello: false });
    await assert.rejects(
      WattchClient.connect({ socketPath: daemon.socketPath, controlTimeoutMs: 100 }),
      errorOf(WattchConnectionError, /did not answer HelloRequest within 100 ms/),
    );
  });
});

describe("socket discovery", () => {
  const savedXdg = process.env.XDG_RUNTIME_DIR;
  afterEach(() => {
    if (savedXdg === undefined) delete process.env.XDG_RUNTIME_DIR;
    else process.env.XDG_RUNTIME_DIR = savedXdg;
  });

  test("candidates are /run/wattch then XDG_RUNTIME_DIR, never /tmp", () => {
    delete process.env.XDG_RUNTIME_DIR;
    assert.deepEqual(defaultSocketCandidates(), [RUN_WATTCH_SOCKET]);
    process.env.XDG_RUNTIME_DIR = "/run/user/1000";
    assert.deepEqual(defaultSocketCandidates(), [
      RUN_WATTCH_SOCKET,
      "/run/user/1000/wattch/wattch-powerd.sock",
    ]);
    assert.ok(defaultSocketCandidates().every((candidate) => !candidate.startsWith("/tmp")));
  });

  test("firstExisting picks the first existing candidate, else the first", () => {
    assert.equal(firstExisting(["a", "b", "c"], (p) => p === "b" || p === "c"), "b");
    assert.equal(firstExisting(["a", "b"], () => false), "a");
  });

  test("defaultSocketPath falls through to an existing XDG socket", { skip: existsSync(RUN_WATTCH_SOCKET) }, () => {
    const dir = mkdtempSync(path.join(tmpdir(), "wattch-js-xdg-"));
    try {
      process.env.XDG_RUNTIME_DIR = dir;
      assert.equal(defaultSocketPath(), RUN_WATTCH_SOCKET);
      mkdirSync(path.join(dir, "wattch"));
      writeFileSync(path.join(dir, "wattch", "wattch-powerd.sock"), "");
      assert.equal(defaultSocketPath(), path.join(dir, "wattch", "wattch-powerd.sock"));
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  test("an explicit missing path names the path", async () => {
    await assert.rejects(
      WattchClient.connect({ socketPath: "/nonexistent/wattch.sock" }),
      (error: unknown) =>
        error instanceof WattchConnectionError &&
        error.message.startsWith("failed to connect to wattch daemon at /nonexistent/wattch.sock: ") &&
        !error.message.includes("auto-detected"),
    );
  });

  test("an auto-detect failure lists every probed path", { skip: existsSync(RUN_WATTCH_SOCKET) }, async () => {
    const dir = mkdtempSync(path.join(tmpdir(), "wattch-js-xdg-"));
    try {
      process.env.XDG_RUNTIME_DIR = dir;
      await assert.rejects(
        WattchClient.connect(),
        (error: unknown) =>
          error instanceof WattchConnectionError &&
          error.message.includes(
            `(auto-detected; tried ${RUN_WATTCH_SOCKET}, ${dir}/wattch/wattch-powerd.sock)`,
          ),
      );
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
});

describe("capture", () => {
  test("capture() returns validated batches and leaves the connection usable", async () => {
    const client = await connect(await fake());
    const first = await client.capture(60, { intervalMs: 5 });
    assert.ok(first.length >= 2, `expected several batches, got ${first.length}`);
    assert.ok(first.every((batch) => batch.samples.length === 3));
    const sequence = first.map((batch) => batch.batchSequenceNo);
    assert.deepEqual(sequence, [...sequence].sort((a, b) => (a < b ? -1 : 1)));
    const second = await client.capture(20, { intervalMs: 5, sourceIds: [1] });
    assert.ok(second.length >= 1);
    assert.ok(second.every((batch) => batch.samples.every((sample) => sample.sourceId === 1)));
  });

  test("close() during capture() ends it at once", async () => {
    const client = await connect(await fake());
    const started = performance.now();
    // Settle-capturing at once, so the early rejection is never unhandled.
    const outcome = client.capture(3000, { intervalMs: 5 }).then(
      () => null,
      (error: unknown) => error,
    );
    await sleep(50);
    await client.close();
    const error = await outcome;
    assert.ok(errorOf(WattchConnectionError, /closed/)(error), `unexpected outcome: ${String(error)}`);
    assert.ok(performance.now() - started < 1000, "capture() waited out its duration after close()");
  });

  test("without a callback, batches are buffered for takeRawBatches and stopCapture", async () => {
    const daemon = await fake();
    const client = await connect(daemon);
    const ack = await client.startCapture("run-buffered", { intervalMs: 5 });
    assert.deepEqual(ack.acceptedSourceIds, [1, 2, 3]);
    assert.equal(ack.eventReads, false);
    await sleep(30);
    const taken = client.takeRawBatches();
    assert.ok(taken.length >= 1);
    const { ack: stopAck, batches } = await client.stopCapture("run-buffered");
    assert.equal(stopAck.batchesSent, BigInt(taken.length + batches.length));
    assert.equal(stopAck.samplesSent, BigInt(3 * (taken.length + batches.length)));
    assert.deepEqual(client.takeRawBatches(), []);
  });

  test("u64 timestamps above 2^53 survive end to end", async () => {
    const base = 2n ** 60n;
    const client = await connect(await fake({ monotonicBaseNs: base }));
    const batches = await client.capture(30, { intervalMs: 5 });
    const stamps = batches.map((batch) => batch.samples[0]!.monotonicNs);
    assert.ok(stamps.every((ns) => typeof ns === "bigint" && ns > base));
    // Exact nanosecond differences: as numbers, 2^60 + x would round to a multiple of 256.
    assert.ok(stamps.some((ns) => ns % 256n !== 0n));
  });

  test("interval 0 forces event_reads and record_event ties the read batch", async () => {
    const daemon = await fake();
    const client = await connect(daemon);
    const raw: RawSampleBatch[] = [];
    const events: EventBatch[] = [];
    const ack = await client.startCapture("run-milestone", {
      intervalMs: 0,
      onRawBatch: (batch) => raw.push(batch),
      onEventBatch: (batch) => events.push(batch),
    });
    assert.equal(ack.eventReads, true);
    const started = daemon.requests.find(([kind]) => kind === FrameKind.START_CAPTURE)?.[1];
    assert.equal(started?.event_reads, true);
    const { event } = await client.recordEvent("run-milestone", "m1", "MILESTONE", { tag: "mid" });
    assert.ok(event.read !== null);
    // The read batch was dispatched before recordEvent resolved.
    assert.ok(raw.some((batch) => batch.batchSequenceNo === event.read?.batchSequenceNo));
    assert.deepEqual(events.map((batch) => batch.events[0]?.eventId), ["m1"]);
    assert.deepEqual(event.labels, { tag: "mid" });
    const { ack: stopAck } = await client.stopCapture("run-milestone");
    assert.equal(stopAck.batchesSent, 3n);
  });

  test("a daemon Error answering StartCapture is typed and keeps the session", async () => {
    const daemon = await fake({
      startError: (request) =>
        request.run_id === "bad" ? { code: 3, message: "unknown source id 9" } : undefined,
    });
    const client = await connect(daemon);
    await assert.rejects(client.startCapture("bad"), (error: unknown) => {
      assert.ok(error instanceof WattchDaemonError);
      assert.equal(error.code, 3);
      assert.equal(error.daemonMessage, "unknown source id 9");
      assert.equal(error.message, "daemon error 3: unknown source id 9");
      return true;
    });
    const batches = await client.capture(20, { intervalMs: 5 });
    assert.ok(batches.length >= 1);
  });

  test("invalid requests are rejected before anything is sent", async () => {
    const daemon = await fake();
    const client = await connect(daemon);
    const cases: Array<[Promise<unknown>, RegExp]> = [
      [client.startCapture(""), /run_id must not be empty/],
      [client.startCapture("a\nb"), /control characters/],
      [client.startCapture("x".repeat(257)), /exceeds 256 UTF-8 bytes/],
      [client.startCapture("\ud800"), /valid UTF-8/],
      [client.startCapture("r", { intervalMs: -1 }), /interval_ms must be an unsigned 64-bit integer/],
      [client.startCapture("r", { sourceIds: [1, 1] }), /must not contain duplicates/],
      [client.startCapture("r", { sourceIds: [1, 42] }), /unknown source ids requested: \[42\]/],
      [client.recordEvent("r", "e", "K"), /cannot record event for run "r"; active run is null/],
      [client.stopCapture("r"), /cannot stop run "r"; active run is null/],
    ];
    for (const [promise, pattern] of cases) {
      await assert.rejects(promise, errorOf(WattchProtocolError, pattern));
    }
    assert.equal(daemon.requests.length, 1); // only the HelloRequest
  });

  test("event fields are validated like the daemon does", async () => {
    const client = await connect(await fake());
    await client.startCapture("run-events", { intervalMs: 1000 });
    const tooMany = Object.fromEntries(Array.from({ length: 65 }, (_, i) => [`k${i}`, "v"]));
    const cases: Array<[Promise<unknown>, RegExp]> = [
      [client.recordEvent("run-events", " ", "K"), /event_id must not be empty/],
      [client.recordEvent("run-events", "e", "K\u0085"), /event kind must not contain control characters/],
      [client.recordEvent("run-events", "e", "K", tooMany), /exceed 64 entries/],
      [client.recordEvent("run-events", "e", "K", { k: "v".repeat(1025) }), /exceeds 1024 UTF-8 bytes/],
      [client.recordEvent("run-events", "e", "K", { k: 5 } as never), /values must be strings/],
    ];
    for (const [promise, pattern] of cases) {
      await assert.rejects(promise, errorOf(WattchProtocolError, pattern));
    }
    await assert.rejects(
      client.startCapture("again"),
      errorOf(WattchProtocolError, /already active/),
    );
    await client.stopCapture("run-events");
  });
});

describe("failures close the connection", () => {
  test("an unsolicited daemon Error fails the capture", async () => {
    const client = await connect(
      await fake({
        afterStart: (connection) =>
          setTimeout(() => connection.send(FrameKind.ERROR, { code: 100, message: "backend died" }), 10),
      }),
    );
    const signal = errorSignal();
    await client.startCapture("run-err", { intervalMs: 1000, onError: signal.onError });
    const failure = await signal.error;
    assert.ok(failure instanceof WattchDaemonError);
    assert.equal(failure.code, 100);
    await assert.rejects(client.stopCapture("run-err"), (error) => error === failure);
  });

  test("a protocol violation in the stream fails the capture", async () => {
    const client = await connect(
      await fake({
        afterStart: (connection) =>
          connection.send(FrameKind.RAW_SAMPLE_BATCH, {
            run_id: "run-bad",
            node_id: "fake-node",
            batch_sequence_no: 99,
            samples: [{ source_id: 7, sequence_no: 0, monotonic_ns: 1, value: { type: "i64", value: 1 } }],
          }),
      }),
    );
    const signal = errorSignal();
    await client.startCapture("run-bad", { intervalMs: 1000, onError: signal.onError });
    const failure = await signal.error;
    assert.ok(failure instanceof WattchProtocolError);
    assert.match(failure.message, /unaccepted source id 7/);
  });

  test("a sequence replay fails the capture", async () => {
    const client = await connect(
      await fake({
        afterStart: (connection) =>
          connection.send(FrameKind.RAW_SAMPLE_BATCH, {
            run_id: "run-replay",
            node_id: "fake-node",
            batch_sequence_no: 0,
            samples: [],
          }),
      }),
    );
    const signal = errorSignal();
    await client.startCapture("run-replay", { intervalMs: 1000, onError: signal.onError });
    assert.match((await signal.error).message, /batch sequence replay or reordering detected/);
  });

  test("a dropped connection rejects later calls", async () => {
    const client = await connect(
      await fake({ afterStart: (connection) => setTimeout(() => connection.destroy(), 10) }),
    );
    const signal = errorSignal();
    await client.startCapture("run-drop", { intervalMs: 1000, onError: signal.onError });
    const failure = await signal.error;
    assert.ok(failure instanceof WattchConnectionError);
    assert.match(failure.message, /daemon closed the connection/);
    await assert.rejects(client.stopCapture("run-drop"), WattchConnectionError);
  });

  test("a callback error fails the capture with that error", async () => {
    const client = await connect(await fake());
    const boom = new Error("callback failed");
    const signal = errorSignal();
    await client.startCapture("run-cb", {
      intervalMs: 5,
      onRawBatch: () => {
        throw boom;
      },
      onError: signal.onError,
    });
    assert.equal(await signal.error, boom);
  });

  test("a missing StopCaptureAck times out and closes", async () => {
    const daemon = await fake({ answerStop: false });
    const client = await connect(daemon, { stopGraceMs: 100 });
    await client.startCapture("run-stuck", { intervalMs: 1000 });
    await assert.rejects(
      client.stopCapture("run-stuck"),
      errorOf(WattchProtocolError, /did not acknowledge StopCapture before the deadline/),
    );
    await assert.rejects(client.capture(10, { intervalMs: 5 }), WattchProtocolError);
  });

  test("close() rejects a pending request", async () => {
    const client = await connect(await fake({ answerStop: false }));
    await client.startCapture("run-close", { intervalMs: 1000 });
    const pending = client.stopCapture("run-close");
    await sleep(10);
    await client.close();
    await assert.rejects(pending, errorOf(WattchConnectionError, /connection is closed/));
    await assert.rejects(client.startCapture("later"), errorOf(WattchConnectionError, /connection is closed/));
  });

  test("Symbol.asyncDispose closes the client", async () => {
    const client = await connect(await fake());
    await client[Symbol.asyncDispose]();
    await assert.rejects(client.capture(10), WattchError);
  });
});

describe("connect options", () => {
  test("invalid timeouts are rejected before a socket is opened", async () => {
    const socketPath = path.join(tmpdir(), `wattch-js-options-${process.pid}-${Date.now()}.sock`);
    let accepted = 0;
    const server = net.createServer((socket) => {
      accepted += 1;
      socket.destroy();
    });
    await new Promise<void>((resolve) => server.listen(socketPath, resolve));
    try {
      for (const options of [{ controlTimeoutMs: 0 }, { stopGraceMs: Number.NaN }]) {
        await assert.rejects(WattchClient.connect({ socketPath, ...options }), RangeError);
      }
      await sleep(20);
      assert.equal(accepted, 0, "connect() opened a socket it then could not close");
    } finally {
      await new Promise<void>((resolve) => server.close(() => resolve()));
      rmSync(socketPath, { force: true });
    }
  });
});
