/**
 * wattch-client: energy measurement for Node.js, backed by a Wattch daemon.
 *
 * The pyJoules-style API (EnergyMeter, measureEnergy, withEnergyContext,
 * handlers) talks to a local Wattch daemon (wattch-powerd or wattch-testd)
 * over a Unix socket. No elevated privileges are needed in the Node process;
 * the daemon owns the hardware boundary.
 */

export {
  CLIENT_VERSION,
  defaultSocketCandidates,
  defaultSocketPath,
  WattchClient,
  type CaptureOptions,
  type ConnectOptions,
  type StartCaptureOptions,
  type StopCaptureOptions,
  type StopCaptureResult,
} from "./client.js";
export {
  WattchConnectionError,
  WattchDaemonError,
  WattchError,
  WattchProtocolError,
} from "./errors.js";
export {
  CSVHandler,
  PrintHandler,
  type TextSink,
  type TraceHandler,
  type TraceHandlerFunction,
  type TraceHandlerObject,
} from "./handlers.js";
export { stringifyJson } from "./json.js";
export {
  measure,
  measureEnergy,
  withEnergyContext,
  type EnergyContext,
  type EnergyOptions,
  type Measurement,
} from "./measure.js";
export {
  numericValue,
  PROTOCOL_VERSION,
  type Event,
  type EventBatch,
  type EventRead,
  type HelloResponse,
  type RawSample,
  type RawSampleBatch,
  type RawValue,
  type RecordEventAck,
  type SourceDescriptor,
  type StartCaptureAck,
  type StopCaptureAck,
} from "./messages.js";
export {
  cumulativeDelta,
  domainsOf,
  EnergyMeter,
  EnergySample,
  EnergyTrace,
  trapezoidalJoules,
  type CounterValue,
  type CumulativeDeltaOptions,
  type EnergyMeterOptions,
  type EnergySampleInit,
  type EnergySampleJson,
  type EnergyTraceJson,
} from "./meter.js";
