/**
 * Typed models and parsers for `python -m pywattch.impact.cli` JSON outputs
 * (schema_version 1, ADR 0004 counterfactual energy-impact estimation).
 */

import { RunnerOutputError, SUPPORTED_SCHEMA_VERSION, formatJoules } from "./model";

export type ValidityStatus = "VALID" | "DEGRADED" | "INVALID";

export interface EstimatePair {
  baselineW: number | null;
  impactW: number | null;
  impactJ: number | null;
  uncertaintyW: number | null;
}

export interface ImpactRecord {
  runId: string;
  boundary: string;
  claimWording: string;
  durationS: number;
  measuredPkgW: number;
  measuredPkgJ: number;
  level: EstimatePair;
  driftAdjusted: EstimatePair;
  validity: ValidityStatus;
  reasons: string[];
  anchorW: number | null;
  rawAnchorGapW: number | null;
  modelAnchorGapW: number | null;
  oodDistance: number | null;
  oodThreshold: number | null;
  inCalibratedRange: boolean;
  estimatorVersion: string;
  modelDigest: string;
  targetCounters: Record<string, number>;
  exitCode: number;
  command: string[];
  modelPath: string | null;
  budgetJoules: number | null;
  budgetPassed: boolean | null;
}

export interface CompareArmSummary {
  count: number;
  usableCount: number;
  validCount: number;
  degradedCount: number;
  invalidCount: number;
  failedExitCount: number;
  impactJ: number | null;
  impactW: number | null;
  levelImpactJ: number | null;
  levelImpactW: number | null;
  durationS: number;
}

export interface ImpactCompareReport {
  design: string;
  abbaBlocks: number;
  cmdA: string;
  cmdB: string;
  modelPath: string | null;
  comparisonValid: boolean;
  comparisonReasons: string[];
  summary: {
    a: CompareArmSummary;
    b: CompareArmSummary;
  };
  delta: {
    impactJ: number | null;
    impactW: number | null;
    pctChangeJ: number | null;
    bLowerPairs: number;
    totalPairs: number;
  };
  runs: Array<ImpactRecord & { arm: "a" | "b"; index: number }>;
}

export interface ImpactStatusReport {
  daemon: {
    connected: boolean;
    socket: string;
    name: string | null;
    version: string | null;
    protocolVersion: string | null;
    sourceCount: number;
    boundary: string | null;
    boundaryUnit: string | null;
    boundaryTemporality: string | null;
    isIntervalPower: boolean | null;
    cgroupV2Available: boolean;
    error: string | null;
  };
  model: {
    exists: boolean;
    path: string;
    digest: string | null;
    points: number;
    looMaeW: number | null;
    looMedAeW: number | null;
    oodThreshold: number | null;
  };
}

export interface CalibrateReport {
  modelPath: string;
  modelDigest: string;
  points: number;
  looMaeW: number | null;
  looMedAeW: number | null;
  oodThreshold: number;
}

const VALIDITIES: ValidityStatus[] = ["VALID", "DEGRADED", "INVALID"];

function parseImpactJson(stdout: string, context: string): any {
  let data: any;
  try {
    data = JSON.parse(stdout);
  } catch (err) {
    throw new RunnerOutputError(
      `${context}: wattch-impact did not produce JSON (${(err as Error).message}). ` +
        `Output started with: ${stdout.slice(0, 120)}`
    );
  }
  if (typeof data !== "object" || data === null) {
    throw new RunnerOutputError(`${context}: unexpected non-object output`);
  }
  if (data.schema_version !== SUPPORTED_SCHEMA_VERSION) {
    throw new RunnerOutputError(
      `${context}: unsupported schema_version ${data.schema_version}; expected ${SUPPORTED_SCHEMA_VERSION}.`
    );
  }
  return data;
}

function numOrNull(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

function parseEstimatePair(raw: any): EstimatePair {
  const obj = typeof raw === "object" && raw !== null ? raw : {};
  return {
    baselineW: numOrNull(obj.baseline_w),
    impactW: numOrNull(obj.impact_w),
    impactJ: numOrNull(obj.impact_j),
    uncertaintyW: numOrNull(obj.uncertainty_w),
  };
}

function mapImpactRecord(d: any, context: string): ImpactRecord {
  if (typeof d.run_id !== "string" || !VALIDITIES.includes(d.validity)) {
    throw new RunnerOutputError(`${context}: malformed impact record`);
  }
  const counters: Record<string, number> = {};
  if (typeof d.target_counters === "object" && d.target_counters !== null) {
    for (const [k, v] of Object.entries(d.target_counters)) {
      if (typeof v === "number" && Number.isFinite(v)) {
        counters[k] = v;
      }
    }
  }
  return {
    runId: d.run_id,
    boundary: String(d.boundary ?? ""),
    claimWording: String(d.claim_wording ?? ""),
    durationS: typeof d.duration_s === "number" ? d.duration_s : 0,
    measuredPkgW: typeof d.measured_pkg_w === "number" ? d.measured_pkg_w : 0,
    measuredPkgJ: typeof d.measured_pkg_j === "number" ? d.measured_pkg_j : 0,
    level: parseEstimatePair(d.level),
    driftAdjusted: parseEstimatePair(d.drift_adjusted),
    validity: d.validity,
    reasons: Array.isArray(d.reasons) ? d.reasons.map(String) : [],
    anchorW: numOrNull(d.anchor_w),
    rawAnchorGapW: numOrNull(d.raw_anchor_gap_w),
    modelAnchorGapW: numOrNull(d.model_anchor_gap_w),
    oodDistance: numOrNull(d.ood_distance),
    oodThreshold: numOrNull(d.ood_threshold),
    inCalibratedRange: Boolean(d.in_calibrated_range),
    estimatorVersion: String(d.estimator_version ?? ""),
    modelDigest: String(d.model_digest ?? "uncalibrated"),
    targetCounters: counters,
    exitCode: typeof d.exit_code === "number" ? d.exit_code : 0,
    command: Array.isArray(d.command) ? d.command.map(String) : [],
    modelPath: typeof d.model_path === "string" ? d.model_path : null,
    budgetJoules: numOrNull(d.budget_joules),
    budgetPassed: typeof d.budget_passed === "boolean" ? d.budget_passed : null,
  };
}

export function parseImpactRecord(stdout: string): ImpactRecord {
  const data = parseImpactJson(stdout, "impact run");
  return mapImpactRecord(data, "impact run");
}

function parseArmSummary(raw: any): CompareArmSummary {
  const obj = typeof raw === "object" && raw !== null ? raw : {};
  const count = Number(obj.count ?? 0);
  const invalidCount = Number(obj.invalid_count ?? 0);
  const failedExitCount = Number(obj.failed_exit_count ?? 0);
  return {
    count,
    usableCount: Number(obj.usable_count ?? Math.max(0, count - invalidCount - failedExitCount)),
    validCount: Number(obj.valid_count ?? 0),
    degradedCount: Number(obj.degraded_count ?? 0),
    invalidCount,
    failedExitCount,
    impactJ: numOrNull(obj.impact_j),
    impactW: numOrNull(obj.impact_w),
    levelImpactJ: numOrNull(obj.level_impact_j),
    levelImpactW: numOrNull(obj.level_impact_w),
    durationS: Number(obj.duration_s ?? 0),
  };
}

export function parseCompareReport(stdout: string): ImpactCompareReport {
  const d = parseImpactJson(stdout, "impact compare");
  if (!Array.isArray(d.runs)) {
    throw new RunnerOutputError("impact compare: expected runs array");
  }
  const runs = d.runs.map((r: any) => ({
    ...mapImpactRecord(r, "impact compare run"),
    arm: r.arm === "b" ? ("b" as const) : ("a" as const),
    index: Number(r.index ?? 0),
  }));
  const delta = d.delta ?? {};
  const sumA = parseArmSummary(d.summary?.a);
  const sumB = parseArmSummary(d.summary?.b);
  const comparisonReasons = Array.isArray(d.comparison_reasons)
    ? d.comparison_reasons.map(String)
    : [];
  const defaultValid =
    sumA.failedExitCount === 0 &&
    sumB.failedExitCount === 0 &&
    Number(delta.total_pairs ?? 0) > 0 &&
    numOrNull(delta.impact_j) !== null;
  return {
    design: String(d.design ?? "ABBA"),
    abbaBlocks: Number(d.abba_blocks ?? 1),
    cmdA: String(d.cmd_a ?? ""),
    cmdB: String(d.cmd_b ?? ""),
    modelPath: typeof d.model_path === "string" ? d.model_path : null,
    comparisonValid:
      typeof d.comparison_valid === "boolean" ? d.comparison_valid : defaultValid,
    comparisonReasons,
    summary: {
      a: sumA,
      b: sumB,
    },
    delta: {
      impactJ: numOrNull(delta.impact_j),
      impactW: numOrNull(delta.impact_w),
      pctChangeJ: numOrNull(delta.pct_change_j),
      bLowerPairs: Number(delta.b_lower_pairs ?? 0),
      totalPairs: Number(delta.total_pairs ?? 0),
    },
    runs,
  };
}

export function parseStatusReport(stdout: string): ImpactStatusReport {
  const d = parseImpactJson(stdout, "impact status");
  const dm = d.daemon ?? {};
  const m = d.model ?? {};
  return {
    daemon: {
      connected: Boolean(dm.connected),
      socket: String(dm.socket ?? ""),
      name: typeof dm.name === "string" ? dm.name : null,
      version: typeof dm.version === "string" ? dm.version : null,
      protocolVersion: typeof dm.protocol_version === "string" ? dm.protocol_version : null,
      sourceCount: Number(dm.source_count ?? 0),
      boundary: typeof dm.boundary === "string" ? dm.boundary : null,
      boundaryUnit: typeof dm.boundary_unit === "string" ? dm.boundary_unit : null,
      boundaryTemporality:
        typeof dm.boundary_temporality === "string" ? dm.boundary_temporality : null,
      isIntervalPower:
        typeof dm.is_interval_power === "boolean" ? dm.is_interval_power : null,
      cgroupV2Available: Boolean(dm.cgroup_v2_available),
      error: typeof dm.error === "string" ? dm.error : null,
    },
    model: {
      exists: Boolean(m.exists),
      path: String(m.path ?? ""),
      digest: typeof m.digest === "string" ? m.digest : null,
      points: Number(m.points ?? 0),
      looMaeW: numOrNull(m.loo_mae_w),
      looMedAeW: numOrNull(m.loo_med_ae_w),
      oodThreshold: numOrNull(m.ood_threshold),
    },
  };
}

export function parseCalibrateReport(stdout: string): CalibrateReport {
  const d = parseImpactJson(stdout, "impact calibrate");
  if (typeof d.model_path !== "string" || typeof d.model_digest !== "string") {
    throw new RunnerOutputError("impact calibrate: missing model_path or model_digest");
  }
  return {
    modelPath: d.model_path,
    modelDigest: d.model_digest,
    points: Number(d.points ?? 0),
    looMaeW: numOrNull(d.loo_mae_w),
    looMedAeW: numOrNull(d.loo_med_ae_w),
    oodThreshold: Number(d.ood_threshold ?? 0),
  };
}

export function formatWatts(w: number | null): string {
  if (w === null) return "—";
  return `${w.toFixed(2)} W`;
}

export function formatSignedWatts(w: number | null): string {
  if (w === null) return "—";
  return `${w >= 0 ? "+" : ""}${w.toFixed(2)} W`;
}

export function formatSignedJoules(j: number | null): string {
  if (j === null) return "—";
  const sign = j >= 0 ? "+" : "-";
  return `${sign}${formatJoules(Math.abs(j))}`;
}
