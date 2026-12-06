import assert from "node:assert/strict";
import { test } from "node:test";
import childProcess = require("child_process");
import {
  parseCalibrateReport,
  parseCompareReport,
  parseImpactRecord,
  parseStatusReport,
} from "../src/impactModel";
import {
  ImpactRunnerConfig,
  calibrateImpactHost,
  checkImpactStatus,
  compareCommandImpacts,
  measureCommandImpact,
} from "../src/impactRunner";
import {
  renderCompareBody,
  renderImpactBody,
  renderStatusBody,
} from "../src/impactHtml";

const SAMPLE_RECORD_OBJ = {
  schema_version: 1,
  run_id: "mac-sqlite-v2",
  boundary: "cpu/package/0/power",
  claim_wording:
    "Measured whole-package energy impact (measured boundary minus estimated rest-of-system counterfactual baseline); not the target's private energy.",
  duration_s: 4.05,
  measured_pkg_w: 13.91,
  measured_pkg_j: 56.34,
  level: {
    baseline_w: 11.91,
    impact_w: 2.0,
    impact_j: 8.1,
    uncertainty_w: 0.43,
  },
  drift_adjusted: {
    baseline_w: 11.31,
    impact_w: 2.6,
    impact_j: 10.53,
    uncertainty_w: 0.99,
  },
  validity: "VALID",
  reasons: [],
  anchor_w: -0.05,
  raw_anchor_gap_w: 0.84,
  model_anchor_gap_w: 1.46,
  ood_distance: 0.12,
  ood_threshold: 6.96,
  in_calibrated_range: true,
  estimator_version: "0.4.0-alpha",
  model_digest: "eab7e4f87c0273d8",
  target_counters: {
    tgt_cpu_frac: 0.094,
    rest_cpu_frac: 0.38,
    gpu_w: 3.58,
    horizon_duration_s: 7.05,
    horizon_impact_j: 3.9,
  },
  exit_code: 0,
  command: ["python3", "bench.py", "<script>"],
  model_path: "/tmp/model.json",
};

const SAMPLE_COMPARE_OBJ = {
  schema_version: 1,
  design: "ABBA",
  abba_blocks: 1,
  cmd_a: "python3 a.py",
  cmd_b: "python3 b.py",
  model_path: "/tmp/model.json",
  summary: {
    a: {
      count: 2,
      valid_count: 2,
      degraded_count: 0,
      invalid_count: 0,
      impact_j: 12.0,
      impact_w: 3.0,
      level_impact_j: 12.2,
      level_impact_w: 3.05,
      duration_s: 4.0,
    },
    b: {
      count: 2,
      valid_count: 2,
      degraded_count: 0,
      invalid_count: 0,
      impact_j: 9.0,
      impact_w: 2.25,
      level_impact_j: 9.1,
      level_impact_w: 2.28,
      duration_s: 4.0,
    },
  },
  delta: {
    impact_j: -3.0,
    impact_w: -0.75,
    pct_change_j: -25.0,
    b_lower_pairs: 2,
    total_pairs: 2,
  },
  runs: [
    { ...SAMPLE_RECORD_OBJ, arm: "a", index: 1 },
    { ...SAMPLE_RECORD_OBJ, arm: "b", index: 2 },
  ],
};

const SAMPLE_STATUS_OBJ = {
  schema_version: 1,
  daemon: {
    connected: true,
    socket: "/tmp/wattch-mac.sock",
    name: "wattch-powerd",
    version: "0.4.0",
    protocol_version: "0.4.0",
    source_count: 4,
    boundary: "cpu/package/0/power",
    boundary_unit: "MILLIWATT",
    boundary_temporality: "INTERVAL_AVERAGE",
    is_interval_power: true,
    cgroup_v2_available: false,
    error: null,
  },
  model: {
    exists: true,
    path: "/Users/me/.cache/wattch/host_model.json",
    digest: "eab7e4f87c0273d8",
    points: 12,
    loo_mae_w: 1.64,
    loo_med_ae_w: 1.49,
    ood_threshold: 6.96,
  },
};

const BASE_IMPACT_CFG: ImpactRunnerConfig = {
  pythonPath: "python3",
  rootDir: "/tmp/project",
  socketPath: "/tmp/wattch.sock",
  modelPath: "/tmp/model.json",
  preSeconds: 3,
  postSeconds: 3,
  quickCalibrate: true,
};

test("parses ImpactRecord and renders HTML safely (escaping command HTML)", () => {
  const rec = parseImpactRecord(JSON.stringify(SAMPLE_RECORD_OBJ));
  assert.equal(rec.validity, "VALID");
  assert.equal(rec.driftAdjusted.impactW, 2.6);
  assert.equal(rec.targetCounters.gpu_w, 3.58);

  const html = renderImpactBody(rec, [rec, rec]);
  assert.match(html, /badgeValid/);
  assert.match(html, /Approach B/);
  assert.match(html, /Recent Impact Runs/);
  assert.match(html, /&lt;script&gt;/);
  assert.doesNotMatch(html, /<script>/);
});

test("parses CompareReport and StatusReport and renders HTML", () => {
  const cmp = parseCompareReport(JSON.stringify(SAMPLE_COMPARE_OBJ));
  assert.equal(cmp.delta.impactJ, -3.0);
  assert.equal(cmp.delta.bLowerPairs, 2);
  const cmpHtml = renderCompareBody(cmp);
  assert.match(cmpHtml, /-25\.0%/);
  assert.match(cmpHtml, /B lower in 2\/2 pairs/);

  const st = parseStatusReport(JSON.stringify(SAMPLE_STATUS_OBJ));
  assert.equal(st.daemon.connected, true);
  assert.equal(st.model.points, 12);
  const stHtml = renderStatusBody(st);
  assert.match(stHtml, /Connected/);
  assert.match(stHtml, /Calibrated/);

  const cal = parseCalibrateReport(
    JSON.stringify({
      schema_version: 1,
      model_path: "/tmp/m.json",
      model_digest: "abc123",
      points: 12,
      loo_mae_w: 1.2,
      loo_med_ae_w: 0.9,
      ood_threshold: 4.5,
    })
  );
  assert.equal(cal.modelDigest, "abc123");
});

test("impactRunner passes CLI flags cleanly to pywattch.impact.cli", async (t) => {
  const calls: string[][] = [];
  t.mock.method(
    childProcess,
    "execFile",
    (
      _file: string,
      args: string[],
      _opts: unknown,
      cb: (err: Error | null, stdout: string, stderr: string) => void
    ) => {
      calls.push(args);
      if (args.includes("status")) {
        cb(null, JSON.stringify(SAMPLE_STATUS_OBJ), "");
      } else if (args.includes("calibrate")) {
        cb(
          null,
          JSON.stringify({
            schema_version: 1,
            model_path: "/tmp/model.json",
            model_digest: "abc123",
            points: 12,
            loo_mae_w: 1.1,
            loo_med_ae_w: 0.8,
            ood_threshold: 4.0,
          }),
          ""
        );
      } else if (args.includes("compare")) {
        cb(null, JSON.stringify(SAMPLE_COMPARE_OBJ), "");
      } else {
        cb(null, JSON.stringify(SAMPLE_RECORD_OBJ), "");
      }
    }
  );

  await checkImpactStatus(BASE_IMPACT_CFG);
  await calibrateImpactHost(BASE_IMPACT_CFG);
  await measureCommandImpact(BASE_IMPACT_CFG, "python3 bench.py");
  await compareCommandImpacts(BASE_IMPACT_CFG, "python3 a.py", "python3 b.py", 2);

  assert.equal(calls.length, 4);
  assert.ok(calls[0].includes("pywattch.impact.cli"));
  assert.ok(calls[0].includes("--socket"));
  assert.ok(calls[1].includes("--quick"));
  assert.ok(calls[2].includes("--pre-s"));
  assert.ok(calls[3].includes("--cmd-b"));
});

test("parseCompareReport and renderCompareBody surface failed workloads and exit codes", () => {
  const failedRaw = {
    ...SAMPLE_COMPARE_OBJ,
    comparison_valid: false,
    comparison_reasons: ["workload_failed_exit", "insufficient_usable_pairs"],
    summary: {
      a: { ...SAMPLE_COMPARE_OBJ.summary.a, usable_count: 2, failed_exit_count: 0 },
      b: { ...SAMPLE_COMPARE_OBJ.summary.b, usable_count: 0, failed_exit_count: 2, impact_j: null, impact_w: null },
    },
    delta: { impact_j: null, impact_w: null, pct_change_j: null, b_lower_pairs: 0, total_pairs: 0 },
    runs: SAMPLE_COMPARE_OBJ.runs.map((r: any) => (r.arm === "b" ? { ...r, exit_code: 1 } : r)),
  };
  const parsed = parseCompareReport(JSON.stringify(failedRaw));
  assert.equal(parsed.comparisonValid, false);
  assert.deepEqual(parsed.comparisonReasons, ["workload_failed_exit", "insufficient_usable_pairs"]);
  assert.equal(parsed.summary.b.failedExitCount, 2);
  const html = renderCompareBody(parsed);
  assert.match(html, /Comparison invalid/);
  assert.match(html, /workload_failed_exit/);
  assert.match(html, /<th>Exit<\/th>/);
});
