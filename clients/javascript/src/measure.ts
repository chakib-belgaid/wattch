/**
 * Higher-order helpers: the JavaScript counterparts of pywattch's
 * `measure_energy` decorator and `EnergyContext` context manager.
 *
 * Every helper opens its own meter (and daemon connection) per measurement,
 * always stops it and closes the socket, and lets errors from the measured
 * code propagate unchanged.
 */

import { PrintHandler, processTrace, type TraceHandler } from "./handlers.js";
import { EnergyMeter, type EnergyMeterOptions, type EnergyTrace } from "./meter.js";

/** Options shared by measureEnergy, withEnergyContext and measure. */
export interface EnergyOptions extends EnergyMeterOptions {
  /** Tag of the first phase. Defaults to the function name, or "start". */
  readonly tag?: string;
  /**
   * Receives the trace after each measurement, including one whose code
   * threw. measureEnergy and withEnergyContext default to a PrintHandler on
   * stdout; measure calls a handler only when one is given.
   */
  readonly handler?: TraceHandler;
}

/** Passed to a withEnergyContext callback. */
export interface EnergyContext {
  readonly meter: EnergyMeter;
  /** Close the current phase and start a new one tagged `tag`. */
  record(tag: string): Promise<void>;
}

export interface Measurement<T> {
  readonly value: T;
  readonly trace: EnergyTrace;
}

function meterOptions(options: EnergyOptions): EnergyMeterOptions {
  const { socketPath, intervalMs, sourceIds, firstSampleTimeoutMs } = options;
  return { socketPath, intervalMs, sourceIds, firstSampleTimeoutMs };
}

/**
 * Run `body` between meter.start(tag) and meter.stop().
 *
 * The meter is stopped (and its socket closed) whatever `body` does. When
 * `body` throws, its error is rethrown after the handler ran, and wins over
 * any error from stopping or from the handler.
 */
async function runMeasured<T>(
  options: EnergyMeterOptions,
  tag: string,
  handler: TraceHandler | undefined,
  body: (meter: EnergyMeter) => T,
): Promise<Measurement<Awaited<T>>> {
  const meter = new EnergyMeter(options);
  await meter.start(tag);
  let value: Awaited<T> | undefined;
  let failed = false;
  let failure: unknown;
  try {
    value = await body(meter);
  } catch (error) {
    failed = true;
    failure = error;
  }
  let trace: EnergyTrace;
  try {
    await meter.stop();
    trace = meter.trace;
    if (handler !== undefined) await processTrace(handler, trace);
  } catch (error) {
    if (failed) throw failure;
    throw error;
  }
  if (failed) throw failure;
  return { value: value as Awaited<T>, trace };
}

/**
 * Wrap `fn` so that every call is measured; the trace goes to the handler
 * (default: PrintHandler on stdout). The wrapper is always async and takes
 * the same parameters; `fn` may be sync or async.
 *
 *     const train = measureEnergy(trainEpoch, { handler: new CSVHandler("energy.csv") });
 *     await train(model, data);
 */
export function measureEnergy<A extends unknown[], R>(
  fn: (...args: A) => R,
  options: EnergyOptions = {},
): (...args: A) => Promise<Awaited<R>> {
  const settings = meterOptions(options);
  const handler = options.handler ?? new PrintHandler();
  const tag = options.tag ?? (fn.name || "start");
  const measured = async function (this: unknown, ...args: A): Promise<Awaited<R>> {
    const { value } = await runMeasured(settings, tag, handler, () => fn.apply(this, args));
    return value;
  };
  Object.defineProperty(measured, "name", { value: fn.name, configurable: true });
  return measured;
}

/**
 * Measure a block with named phases; returns the callback's result and hands
 * the trace to the handler (default: PrintHandler on stdout).
 *
 *     await withEnergyContext({ tag: "load" }, async (ctx) => {
 *       await load();
 *       await ctx.record("compute");
 *       await compute();
 *     });
 */
export async function withEnergyContext<T>(
  options: EnergyOptions,
  callback: (ctx: EnergyContext) => T,
): Promise<Awaited<T>> {
  const handler = options.handler ?? new PrintHandler();
  const { value } = await runMeasured(
    meterOptions(options),
    options.tag ?? "start",
    handler,
    (meter) => callback({ meter, record: (tag: string) => meter.record(tag) }),
  );
  return value;
}

/**
 * Measure one call of `fn` and return its value with the trace. A handler
 * is called only if one is given.
 *
 *     const { value, trace } = await measure(() => solve(problem));
 */
export function measure<T>(fn: () => T, options: EnergyOptions = {}): Promise<Measurement<Awaited<T>>> {
  return runMeasured(meterOptions(options), options.tag ?? (fn.name || "start"), options.handler, () =>
    fn(),
  );
}
