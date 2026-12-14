import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { test } from "node:test";

import { CSVHandler, formatPythonFloat, PrintHandler, processTrace } from "../src/handlers.js";
import { EnergySample, EnergyTrace } from "../src/meter.js";

function trace(): EnergyTrace {
  return new EnergyTrace([
    new EnergySample({
      tag: "phase1",
      durationS: 0.5,
      energy: { "cpu/package/0/energy": 1.25 },
      estimatedEnergy: { "gpu/0/power": 0.75 },
    }),
    new EnergySample({
      tag: "phase2",
      durationS: 0.25,
      energy: { "cpu/package/0/energy": 0.5 },
    }),
  ]);
}

function collector(): { write(text: string): void; text: string } {
  return {
    text: "",
    write(text: string) {
      this.text += text;
    },
  };
}

test("PrintHandler writes pywattch's line format", () => {
  const out = collector();
  new PrintHandler(out).process(trace());
  assert.equal(
    out.text,
    [
      "phase1: 500.0 ms, 1.250000 J",
      "  cpu/package/0/energy: 1.250000 J",
      "  gpu/0/power: 0.750000 J (estimated)",
      "phase2: 250.0 ms, 0.500000 J",
      "  cpu/package/0/energy: 0.500000 J",
      "",
    ].join("\n"),
  );
});

test("PrintHandler sorts domains", () => {
  const out = collector();
  new PrintHandler(out).process(
    new EnergyTrace([new EnergySample({ tag: "t", durationS: 0.001, energy: { "b/x": 1, "a/y": 2 } })]),
  );
  assert.deepEqual(out.text.split("\n").slice(1, 3), ["  a/y: 2.000000 J", "  b/x: 1.000000 J"]);
});

test("CSVHandler appends long-format rows with one header", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "wattch-js-csv-"));
  try {
    const file = path.join(dir, "energy.csv");
    const handler = new CSVHandler(file);
    handler.process(trace());
    handler.process(trace()); // appending keeps a single header
    const rows = readFileSync(file, "utf8").split("\r\n");
    assert.equal(rows.pop(), "");
    assert.equal(rows[0], "tag,duration_s,domain,joules,kind");
    const body = rows.slice(1);
    assert.equal(body.length, 6);
    assert.equal(body[0], "phase1,0.500000,cpu/package/0/energy,1.25,measured");
    assert.equal(body[1], "phase1,0.500000,gpu/0/power,0.75,estimated");
    assert.equal(body[2], "phase2,0.250000,cpu/package/0/energy,0.5,measured");
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("CSVHandler quotes like Python's csv module and writes Python float reprs", () => {
  const dir = mkdtempSync(path.join(tmpdir(), "wattch-js-csv-"));
  try {
    const file = path.join(dir, "energy.csv");
    new CSVHandler(file).process(
      new EnergyTrace([
        new EnergySample({ tag: 'a,"b"', durationS: 1, energy: { "x/energy": 2, "y/energy": 1e-5 } }),
      ]),
    );
    const rows = readFileSync(file, "utf8").split("\r\n");
    assert.equal(rows[1], '"a,""b""",1.000000,x/energy,2.0,measured');
    assert.equal(rows[2], '"a,""b""",1.000000,y/energy,1e-05,measured');
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("formatPythonFloat matches repr(float)", () => {
  const cases: Array<[number, string]> = [
    [1.25, "1.25"],
    [2, "2.0"],
    [0, "0.0"],
    [-0, "-0.0"],
    [1e-5, "1e-05"],
    [1.5e-5, "1.5e-05"],
    [0.0001, "0.0001"],
    [1e16, "1e+16"],
    [1e15, "1000000000000000.0"],
    [0.1 + 0.2, "0.30000000000000004"],
    [-2.5, "-2.5"],
    [123456789012345680, "1.2345678901234568e+17"],
    [5e-324, "5e-324"],
    [Infinity, "inf"],
    [NaN, "nan"],
  ];
  for (const [value, expected] of cases) assert.equal(formatPythonFloat(value), expected);
});

test("plain functions and process() objects are both handlers", async () => {
  const seen: string[] = [];
  await processTrace((t) => {
    seen.push(`fn:${t.length}`);
  }, trace());
  await processTrace(
    {
      async process(t) {
        seen.push(`obj:${t.length}`);
      },
    },
    trace(),
  );
  assert.deepEqual(seen, ["fn:2", "obj:2"]);
  await assert.rejects(processTrace({} as never, trace()), TypeError);
});
