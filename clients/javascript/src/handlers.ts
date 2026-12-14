/** Trace handlers, mirroring pyJoules' (and pywattch's) handler concept. */

import { appendFileSync, existsSync } from "node:fs";

import type { EnergyTrace } from "./meter.js";

/** A plain function receiving the trace. */
export type TraceHandlerFunction = (trace: EnergyTrace) => void | Promise<void>;

/** An object whose `process` method receives the trace. */
export interface TraceHandlerObject {
  process(trace: EnergyTrace): void | Promise<void>;
}

/** Where measureEnergy / withEnergyContext / measure send each trace. */
export type TraceHandler = TraceHandlerFunction | TraceHandlerObject;

/** Call a handler: an object's `process` method wins, else the function itself. */
export async function processTrace(handler: TraceHandler, trace: EnergyTrace): Promise<void> {
  if (typeof (handler as Partial<TraceHandlerObject>).process === "function") {
    await (handler as TraceHandlerObject).process(trace);
  } else if (typeof handler === "function") {
    await handler(trace);
  } else {
    throw new TypeError("handler must be a function or an object with a process(trace) method");
  }
}

function sortedEntries(record: Readonly<Record<string, number>>): Array<[string, number]> {
  return Object.entries(record).sort(([left], [right]) => (left < right ? -1 : left > right ? 1 : 0));
}

/** Anything with a `write(text)` method, such as process.stdout or a file stream. */
export interface TextSink {
  write(text: string): unknown;
}

/** Print one line per tagged phase and domain (same format as pywattch). */
export class PrintHandler implements TraceHandlerObject {
  readonly stream: TextSink;

  constructor(stream: TextSink = process.stdout) {
    this.stream = stream;
  }

  process(trace: EnergyTrace): void {
    const lines: string[] = [];
    for (const sample of trace) {
      lines.push(
        `${sample.tag}: ${(sample.durationS * 1000).toFixed(1)} ms, ` +
          `${sample.totalJoules.toFixed(6)} J`,
      );
      for (const [domain, joules] of sortedEntries(sample.energy)) {
        lines.push(`  ${domain}: ${joules.toFixed(6)} J`);
      }
      for (const [domain, joules] of sortedEntries(sample.estimatedEnergy)) {
        lines.push(`  ${domain}: ${joules.toFixed(6)} J (estimated)`);
      }
    }
    if (lines.length > 0) this.stream.write(`${lines.join("\n")}\n`);
  }
}

/**
 * Append long-format rows `tag,duration_s,domain,joules,kind` to a CSV file.
 *
 * The header is written only when the file does not exist yet. The format
 * matches pywattch's CSVHandler (CRLF rows, minimal quoting, joules in
 * Python's shortest round-trip float notation), so both clients can append
 * to one file.
 */
export class CSVHandler implements TraceHandlerObject {
  readonly path: string;

  constructor(path: string) {
    this.path = path;
  }

  process(trace: EnergyTrace): void {
    const rows: string[][] = [];
    if (!existsSync(this.path)) rows.push(["tag", "duration_s", "domain", "joules", "kind"]);
    for (const sample of trace) {
      const duration = sample.durationS.toFixed(6);
      for (const [domain, joules] of sortedEntries(sample.energy)) {
        rows.push([sample.tag, duration, domain, formatPythonFloat(joules), "measured"]);
      }
      for (const [domain, joules] of sortedEntries(sample.estimatedEnergy)) {
        rows.push([sample.tag, duration, domain, formatPythonFloat(joules), "estimated"]);
      }
    }
    if (rows.length === 0) return;
    appendFileSync(this.path, rows.map((row) => `${row.map(csvField).join(",")}\r\n`).join(""));
  }
}

/** Python csv QUOTE_MINIMAL: quote fields holding a delimiter, quote or newline. */
function csvField(value: string): string {
  return /[",\r\n]/.test(value) ? `"${value.replaceAll('"', '""')}"` : value;
}

/**
 * Python's `repr(float)`: shortest round-trip digits, fixed notation for
 * decimal exponents in [-4, 16), scientific otherwise, and a trailing ".0"
 * on integral values (`1.0`, `1e-05`, `1e+16`).
 */
export function formatPythonFloat(value: number): string {
  if (Number.isNaN(value)) return "nan";
  if (value === Infinity) return "inf";
  if (value === -Infinity) return "-inf";
  if (value === 0) return Object.is(value, -0) ? "-0.0" : "0.0";
  const [mantissa = "", exponentText = "0"] = Math.abs(value).toExponential().split("e");
  const digits = mantissa.replace(".", "");
  const exponent = Number(exponentText);
  const sign = value < 0 ? "-" : "";
  const decimalPoint = exponent + 1;
  if (decimalPoint > -4 && decimalPoint <= 16) {
    if (decimalPoint <= 0) return `${sign}0.${"0".repeat(-decimalPoint)}${digits}`;
    if (decimalPoint >= digits.length) {
      return `${sign}${digits}${"0".repeat(decimalPoint - digits.length)}.0`;
    }
    return `${sign}${digits.slice(0, decimalPoint)}.${digits.slice(decimalPoint)}`;
  }
  const scaled = digits.length > 1 ? `${digits[0]}.${digits.slice(1)}` : digits;
  const magnitude = String(Math.abs(exponent)).padStart(2, "0");
  return `${sign}${scaled}e${exponent < 0 ? "-" : "+"}${magnitude}`;
}
