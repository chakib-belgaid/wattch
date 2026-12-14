import assert from "node:assert/strict";
import { test } from "node:test";

import { WattchError } from "../src/errors.js";
import type { SourceDescriptor } from "../src/messages.js";
import {
  cumulativeDelta,
  domainsOf,
  EnergySample,
  EnergyTrace,
  selectTopLevelCumulativeDomains,
  trapezoidalJoules,
} from "../src/meter.js";

function wattchError(pattern: RegExp): (error: unknown) => boolean {
  return (error) => error instanceof WattchError && pattern.test(error.message);
}

function desc(overrides: Partial<SourceDescriptor> & Pick<SourceDescriptor, "sourceUid" | "sourcePath" | "kind">): SourceDescriptor {
  return {
    localSourceId: 1,
    nodeId: "n",
    backend: "linux-rapl",
    unit: "MICROJOULE",
    temporality: "CUMULATIVE",
    evidenceClass: "RAW_HARDWARE_COUNTER",
    clockDomain: "monotonic",
    samplingMode: "POLLED",
    parentSourceUid: null,
    nominalPeriodNs: null,
    maxValue: null,
    resolution: null,
    labels: {},
    ...overrides,
  };
}

// -- cumulativeDelta ------------------------------------------------------------

test("cumulativeDelta: plain delta", () => {
  assert.equal(cumulativeDelta(100, 350, 1000), 250);
});

test("cumulativeDelta: single wrap corrected by max_value", () => {
  // 950 -> 50 with max 1000 means 100 consumed.
  assert.equal(cumulativeDelta(950, 50, 1000), 100);
});

test("cumulativeDelta: backwards without max_value throws", () => {
  assert.throws(() => cumulativeDelta(950, 50, null), wattchError(/no max_value for wrap correction/));
  assert.throws(() => cumulativeDelta(950, 50, 0), wattchError(/wrap/));
});

test("cumulativeDelta: authoritative multi-wrap count", () => {
  // 3 wraps across a 1_000_000 uJ counter: 3 * 1_000_000 + (200 - 900).
  assert.equal(
    cumulativeDelta(900, 200, 1_000_000, { wrapCountStart: 1n, wrapCountEnd: 4n }),
    2_999_300,
  );
  // Wraps with end >= start still add full wrap multiples.
  assert.equal(
    cumulativeDelta(100, 500, 1_000_000, { wrapCountStart: 0n, wrapCountEnd: 2n }),
    2_000_400,
  );
  assert.throws(
    () => cumulativeDelta(100, 500, null, { wrapCountStart: 0n, wrapCountEnd: 1n }),
    wattchError(/wrapped 1 time\(s\) and the source declares no max_value/),
  );
});

test("cumulativeDelta: discontinuity and regressions refuse to guess", () => {
  assert.throws(
    () =>
      cumulativeDelta(100, 500, 1_000_000, {
        wrapCountStart: 0n,
        wrapCountEnd: 0n,
        wrapDiscontinuous: true,
      }),
    wattchError(/discontinuity/),
  );
  assert.throws(
    () => cumulativeDelta(500, 100, 1_000_000, { wrapCountStart: 2n, wrapCountEnd: 2n }),
    wattchError(/unchanged wrap_count/),
  );
  assert.throws(
    () => cumulativeDelta(100, 500, 1_000_000, { wrapCountStart: 3n, wrapCountEnd: 2n }),
    wattchError(/wrap_count regressed \(3 -> 2\)/),
  );
});

test("cumulativeDelta: one-sided wrap count falls back to max_value correction", () => {
  assert.equal(cumulativeDelta(950, 50, 1000, { wrapCountStart: 1n, wrapCountEnd: null }), 100);
});

test("cumulativeDelta: i64 counters above 2^53 subtract exactly", () => {
  // A JOULE_2_NEG_32 perf count: binary64 cannot represent 2^60 + 3.
  const start = 2n ** 60n;
  const end = 2n ** 60n + 3n;
  assert.equal(Number(end) - Number(start), 0);
  assert.equal(cumulativeDelta(start, end, null), 3);
});

// -- trapezoid --------------------------------------------------------------------

test("trapezoidalJoules: constant power", () => {
  // 10 W for 1 second = 10 J.
  assert.equal(
    trapezoidalJoules([
      [0n, 10],
      [500_000_000n, 10],
      [1_000_000_000n, 10],
    ]),
    10,
  );
});

test("trapezoidalJoules: ramp", () => {
  // 0 -> 10 W over 1 s = 5 J.
  assert.equal(
    trapezoidalJoules([
      [0, 0],
      [1_000_000_000, 10],
    ]),
    5,
  );
});

test("trapezoidalJoules: too few points", () => {
  assert.equal(trapezoidalJoules([[0n, 10]]), 0);
  assert.equal(trapezoidalJoules([]), 0);
});

test("trapezoidalJoules: timestamps above 2^53 keep nanosecond deltas", () => {
  const base = 2n ** 60n;
  assert.equal(
    trapezoidalJoules([
      [base + 1n, 4],
      [base + 1n + 250_000_000n, 4],
    ]),
    1,
  );
});

// -- top-level domain selection ---------------------------------------------------

test("selection excludes nested children, MMIO duplicates and psys", () => {
  const rapl = (uid: string, path: string, kind: string, parent: string | null = null, namespace = "intel-rapl") =>
    desc({
      sourceUid: uid,
      sourcePath: path,
      kind,
      parentSourceUid: parent,
      maxValue: 262_143_328_850,
      labels: { driver_namespace: namespace },
    });
  assert.deepEqual(
    selectTopLevelCumulativeDomains([
      rapl("rapl://n/intel-rapl:0", "powercap/intel-rapl/0/energy", "CPU_PACKAGE_ENERGY"),
      rapl("rapl://n/intel-rapl:0:0", "powercap/intel-rapl/0/0/energy", "CPU_CORE_ENERGY", "rapl://n/intel-rapl:0"),
      rapl("rapl://n/intel-rapl:1", "powercap/intel-rapl/1/energy", "PLATFORM_ENERGY"),
      rapl(
        "rapl://n/intel-rapl-mmio:0",
        "powercap/intel-rapl-mmio/0/energy",
        "CPU_PACKAGE_ENERGY",
        null,
        "intel-rapl-mmio",
      ),
    ]),
    ["powercap/intel-rapl/0/energy"],
  );
});

test("selection keeps a child whose parent was not captured, and ignores non-energy sources", () => {
  const dram = desc({
    sourceUid: "fake://n/dram",
    sourcePath: "cpu/package/0/dram/energy",
    kind: "DRAM_ENERGY",
    parentSourceUid: "fake://n/package",
  });
  const power = desc({
    sourceUid: "fake://n/gpu/power",
    sourcePath: "gpu/0/power",
    kind: "GPU_POWER",
    unit: "WATT",
    temporality: "INSTANT",
  });
  assert.deepEqual(selectTopLevelCumulativeDomains([dram, power]), ["cpu/package/0/dram/energy"]);
  assert.deepEqual(selectTopLevelCumulativeDomains([power]), []);
});

test("selection keeps GPU_ENERGY separate unless a disjoint group is declared", () => {
  const cpu = desc({
    sourceUid: "linux-rapl://n/powercap/intel-rapl/0/energy",
    sourcePath: "powercap/intel-rapl/0/energy",
    kind: "CPU_PACKAGE_ENERGY",
  });
  const gpu = desc({
    sourceUid: "nvidia-nvml://n/gpu/0/energy",
    sourcePath: "gpu/0/energy",
    kind: "GPU_ENERGY",
    unit: "MILLIJOULE",
    backend: "nvidia-nvml",
  });
  const core = desc({
    sourceUid: "linux-rapl://n/powercap/intel-rapl/0/0/energy",
    sourcePath: "powercap/intel-rapl/0/0/energy",
    kind: "CPU_CORE_ENERGY",
  });
  // A standalone GPU is its own top-level domain.
  assert.deepEqual(selectTopLevelCumulativeDomains([gpu]), ["gpu/0/energy"]);
  // CPU + GPU without disjoint labels are not silently summed.
  assert.deepEqual(selectTopLevelCumulativeDomains([cpu, gpu]), ["powercap/intel-rapl/0/energy"]);
  assert.deepEqual(selectTopLevelCumulativeDomains([core, gpu]), ["powercap/intel-rapl/0/0/energy"]);
  // A shared disjoint group with unique members allows summing both.
  const group = (d: SourceDescriptor, member: string): SourceDescriptor => ({
    ...d,
    labels: { "wattch.disjoint_group": "desktop-0", "wattch.disjoint_member": member },
  });
  assert.deepEqual(selectTopLevelCumulativeDomains([group(cpu, "cpu0"), group(gpu, "gpu0")]), [
    "powercap/intel-rapl/0/energy",
    "gpu/0/energy",
  ]);
  // Duplicate members (or a missing group) do not count as disjoint.
  assert.deepEqual(selectTopLevelCumulativeDomains([group(cpu, "x"), group(gpu, "x")]), [
    "powercap/intel-rapl/0/energy",
  ]);
  assert.deepEqual(selectTopLevelCumulativeDomains([group(cpu, "cpu0"), gpu]), [
    "powercap/intel-rapl/0/energy",
  ]);
});

test("domainsOf lists cumulative energy sources only", () => {
  const sources = [
    desc({ sourceUid: "a", sourcePath: "cpu/package/0/energy", kind: "CPU_PACKAGE_ENERGY" }),
    desc({ sourceUid: "b", sourcePath: "scheduler/wakeups", kind: "WAKEUP_COUNTER", unit: "COUNTER" }),
    desc({ sourceUid: "c", sourcePath: "gpu/0/power", kind: "GPU_POWER", unit: "WATT", temporality: "INSTANT" }),
  ];
  assert.deepEqual(domainsOf(sources), ["cpu/package/0/energy"]);
});

// -- EnergySample / EnergyTrace -----------------------------------------------------

test("totalJoules sums top-level domains, else all measured, else estimates", () => {
  const nested = new EnergySample({
    tag: "t",
    durationS: 1,
    energy: { "cpu/package/0/energy": 2, "cpu/package/0/dram/energy": 0.5 },
    estimatedEnergy: { "gpu/0/power": 7 },
    topLevelDomains: ["cpu/package/0/energy", "missing/energy"],
  });
  assert.equal(nested.totalJoules, 2);
  const flat = new EnergySample({ tag: "t", durationS: 1, energy: { a: 1, b: 2 } });
  assert.equal(flat.topLevelDomains, null);
  assert.equal(flat.totalJoules, 3);
  const instantOnly = new EnergySample({
    tag: "t",
    durationS: 1,
    energy: {},
    estimatedEnergy: { "gpu/0/power": 1.5, "gpu/1/power": 0.5 },
  });
  assert.equal(instantOnly.totalJoules, 2);
});

test("EnergyTrace iterates, totals and serializes with pywattch's keys", () => {
  const trace = new EnergyTrace([
    new EnergySample({ tag: "phase1", durationS: 0.5, energy: { x: 1.25 }, estimatedEnergy: { g: 0.75 } }),
    new EnergySample({ tag: "phase2", durationS: 0.25, energy: { x: 0.5 } }),
  ]);
  assert.equal(trace.length, 2);
  assert.deepEqual(
    [...trace].map((sample) => sample.tag),
    ["phase1", "phase2"],
  );
  assert.equal(trace.totalJoules, 1.75);
  const json = trace.toJSON();
  assert.deepEqual(Object.keys(json), ["samples", "total_joules"]);
  assert.deepEqual(Object.keys(json.samples[0]!).sort(), [
    "duration_s",
    "energy_joules",
    "estimated_energy_joules",
    "tag",
    "total_joules",
  ]);
  assert.deepEqual(JSON.parse(JSON.stringify(trace)), {
    samples: [
      {
        tag: "phase1",
        duration_s: 0.5,
        energy_joules: { x: 1.25 },
        estimated_energy_joules: { g: 0.75 },
        total_joules: 1.25,
      },
      {
        tag: "phase2",
        duration_s: 0.25,
        energy_joules: { x: 0.5 },
        estimated_energy_joules: {},
        total_joules: 0.5,
      },
    ],
    total_joules: 1.75,
  });
});
