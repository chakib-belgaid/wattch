/**
 * Pure HTML renderers (no vscode dependency) for Wattch counterfactual impact,
 * balanced ABBA comparisons, and daemon/model status views.
 */

import {
  ImpactCompareReport,
  ImpactRecord,
  ImpactStatusReport,
  ValidityStatus,
  formatSignedJoules,
  formatSignedWatts,
  formatWatts,
} from "./impactModel";
import { formatJoules } from "./model";

export function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

const VALIDITY_CLASS: Record<ValidityStatus, string> = {
  VALID: "badgeValid",
  DEGRADED: "badgeDegraded",
  INVALID: "badgeInvalid",
};

export function renderImpactBody(
  record: ImpactRecord,
  history: ImpactRecord[] = []
): string {
  const badgeClass = VALIDITY_CLASS[record.validity];
  const reasonsHtml = record.reasons.length
    ? `<span class="reasons">${record.reasons.map(escapeHtml).join(" · ")}</span>`
    : `<span class="reasons muted">no validity warnings</span>`;

  const cmdLine = record.command.length
    ? `<code>${escapeHtml(record.command.join(" "))}</code>`
    : `<code>${escapeHtml(record.runId)}</code>`;

  const tc = record.targetCounters;
  const counterRows: Array<[string, string]> = [
    ["Measured boundary", `${escapeHtml(record.boundary)} (${formatWatts(record.measuredPkgW)}, ${formatJoules(record.measuredPkgJ)} over ${record.durationS.toFixed(2)} s)`],
    ["Model digest", `${escapeHtml(record.modelDigest)}${record.inCalibratedRange ? " (in range)" : " (OOD / uncalibrated)"}`],
  ];
  if (record.anchorW !== null) {
    counterRows.push([
      "Pre/post anchor",
      `${formatSignedWatts(record.anchorW)} (raw gap ${formatWatts(record.rawAnchorGapW)} → model gap ${formatWatts(record.modelAnchorGapW)})`,
    ]);
  }
  if (tc.tgt_cpu_frac !== undefined || tc.rest_cpu_frac !== undefined) {
    counterRows.push([
      "CPU fraction (target / rest)",
      `${tc.tgt_cpu_frac !== undefined ? (tc.tgt_cpu_frac * 100).toFixed(1) + "%" : "—"} / ${
        tc.rest_cpu_frac !== undefined ? (tc.rest_cpu_frac * 100).toFixed(1) + "%" : "—"
      }`,
    ]);
  }
  if (tc.tgt_wake_s !== undefined || tc.rest_wake_s !== undefined) {
    counterRows.push([
      "Voluntary switches (target / rest)",
      `${tc.tgt_wake_s !== undefined ? tc.tgt_wake_s.toFixed(1) + "/s" : "—"} / ${
        tc.rest_wake_s !== undefined ? tc.rest_wake_s.toFixed(1) + "/s" : "—"
      }`,
    ]);
  }
  if (tc.gpu_w !== undefined || tc.ane_w !== undefined) {
    counterRows.push([
      "Co-processors (GPU / ANE)",
      `${tc.gpu_w !== undefined ? tc.gpu_w.toFixed(2) + " W" : "—"} / ${
        tc.ane_w !== undefined ? tc.ane_w.toFixed(2) + " W" : "—"
      }`,
    ]);
  }
  if (tc.horizon_impact_j !== undefined) {
    counterRows.push([
      `Horizon net energy (${(tc.horizon_duration_s ?? record.durationS).toFixed(1)} s)`,
      formatSignedJoules(tc.horizon_impact_j),
    ]);
  }

  const counterTable = counterRows
    .map(([k, v]) => `<tr><td class="kvKey">${k}</td><td>${v}</td></tr>`)
    .join("\n");

  const historyHtml =
    history.length > 1
      ? `<h3>Recent Impact Runs</h3>
      <table>
        <thead><tr><th>Run</th><th>Validity</th><th>Duration</th><th>Level (A)</th><th>Drift-Adjusted (B)</th></tr></thead>
        <tbody>
          ${history
            .map(
              (h) => `<tr>
                <td class="testName">${escapeHtml(h.command.join(" ") || h.runId)}</td>
                <td><span class="badge ${VALIDITY_CLASS[h.validity]}">${h.validity}</span></td>
                <td>${h.durationS.toFixed(2)} s</td>
                <td>${formatSignedJoules(h.level.impactJ)} (${formatSignedWatts(h.level.impactW)})</td>
                <td><strong>${formatSignedJoules(h.driftAdjusted.impactJ)}</strong> (${formatSignedWatts(h.driftAdjusted.impactW)})</td>
              </tr>`
            )
            .join("\n")}
        </tbody>
      </table>`
      : "";

  return `
    <div class="headerRow">
      <span class="badge ${badgeClass}">${record.validity}</span>
      ${reasonsHtml}
    </div>
    <p class="cmdLine">${cmdLine} · exit ${record.exitCode}</p>
    <div class="cardGrid">
      <div class="card">
        <div class="cardTitle">Approach A · Level Baseline</div>
        <div class="cardPrimary">${formatSignedJoules(record.level.impactJ)}</div>
        <div class="cardSub">${formatSignedWatts(record.level.impactW)} ± ${formatWatts(record.level.uncertaintyW)}</div>
        <div class="cardMeta">Baseline ${formatWatts(record.level.baselineW)}</div>
      </div>
      <div class="card cardAccent">
        <div class="cardTitle">Approach B · Drift-Adjusted Counterfactual</div>
        <div class="cardPrimary">${formatSignedJoules(record.driftAdjusted.impactJ)}</div>
        <div class="cardSub">${formatSignedWatts(record.driftAdjusted.impactW)} ± ${formatWatts(record.driftAdjusted.uncertaintyW)}</div>
        <div class="cardMeta">Baseline ${formatWatts(record.driftAdjusted.baselineW)}</div>
      </div>
    </div>
    <h3>Telemetry &amp; Diagnostics</h3>
    <table><tbody>${counterTable}</tbody></table>
    ${historyHtml}
    <p class="footnote">${escapeHtml(record.claimWording)}</p>
  `;
}

export function renderCompareBody(report: ImpactCompareReport): string {
  const sa = report.summary.a;
  const sb = report.summary.b;
  const pct =
    report.delta.pctChangeJ === null
      ? "—"
      : `${report.delta.pctChangeJ >= 0 ? "+" : ""}${report.delta.pctChangeJ.toFixed(1)}%`;
  const deltaClass =
    report.delta.impactJ !== null && report.delta.impactJ < 0
      ? "passed"
      : report.delta.impactJ !== null && report.delta.impactJ > 0
      ? "failed"
      : "";

  const invalidBanner = !report.comparisonValid
    ? `<p class="banner failedBanner"><strong>Comparison invalid</strong>${
        report.comparisonReasons.length
          ? `: ${escapeHtml(report.comparisonReasons.join(", "))}`
          : ""
      }</p>`
    : "";

  const runRows = report.runs
    .map(
      (r) => `<tr>
        <td>#${r.index}</td>
        <td><strong>${r.arm.toUpperCase()}</strong></td>
        <td><span class="badge ${VALIDITY_CLASS[r.validity]}">${r.validity}</span></td>
        <td class="${r.exitCode !== 0 ? "failed" : ""}">${r.exitCode}</td>
        <td>${r.durationS.toFixed(2)} s</td>
        <td>${formatSignedJoules(r.level.impactJ)}</td>
        <td><strong>${formatSignedJoules(r.driftAdjusted.impactJ)}</strong> (${formatSignedWatts(r.driftAdjusted.impactW)})</td>
      </tr>`
    )
    .join("\n");

  return `
    ${invalidBanner}
    <p class="banner">Balanced <strong>${escapeHtml(report.design)}</strong> × ${report.abbaBlocks} (${report.runs.length} runs)</p>
    <div class="cardGrid">
      <div class="card">
        <div class="cardTitle">Baseline (A)</div>
        <div class="cardPrimary">${formatSignedJoules(sa.impactJ)}</div>
        <div class="cardSub">${formatSignedWatts(sa.impactW)} · ${sa.durationS.toFixed(2)} s</div>
        <div class="cardMeta"><code>${escapeHtml(report.cmdA)}</code></div>
      </div>
      <div class="card">
        <div class="cardTitle">Candidate (B)</div>
        <div class="cardPrimary">${formatSignedJoules(sb.impactJ)}</div>
        <div class="cardSub">${formatSignedWatts(sb.impactW)} · ${sb.durationS.toFixed(2)} s</div>
        <div class="cardMeta"><code>${escapeHtml(report.cmdB)}</code></div>
      </div>
      <div class="card cardAccent">
        <div class="cardTitle">Delta (B − A)</div>
        <div class="cardPrimary ${deltaClass}">${formatSignedJoules(report.delta.impactJ)} (${pct})</div>
        <div class="cardSub">${formatSignedWatts(report.delta.impactW)}</div>
        <div class="cardMeta">B lower in ${report.delta.bLowerPairs}/${report.delta.totalPairs} pairs</div>
      </div>
    </div>
    <h3>Per-Run Breakdown</h3>
    <table>
      <thead><tr><th>#</th><th>Arm</th><th>Validity</th><th>Exit</th><th>Duration</th><th>Level (A)</th><th>Drift-Adjusted (B)</th></tr></thead>
      <tbody>${runRows}</tbody>
    </table>
    <p class="footnote">ABBA ordering cancels linear thermal and background drift between Command A and Command B.</p>
  `;
}

export function renderStatusBody(status: ImpactStatusReport): string {
  const d = status.daemon;
  const m = status.model;
  return `
    <div class="cardGrid">
      <div class="card">
        <div class="cardTitle">Wattch Daemon</div>
        <div class="cardPrimary ${d.connected ? "passed" : "failed"}">${
          d.connected ? "Connected" : "Unreachable"
        }</div>
        <div class="cardSub">${
          d.connected
            ? `${escapeHtml(d.name ?? "wattch-powerd")} ${escapeHtml(d.version ?? "")} (proto ${escapeHtml(d.protocolVersion ?? "")})`
            : escapeHtml(d.error ?? "connection failed")
        }</div>
        <div class="cardMeta">socket: <code>${escapeHtml(d.socket)}</code> · ${d.sourceCount} sources · boundary: ${escapeHtml(d.boundary ?? "—")}</div>
      </div>
      <div class="card">
        <div class="cardTitle">Counterfactual Host Model</div>
        <div class="cardPrimary ${m.exists ? "passed" : "error"}">${
          m.exists ? "Calibrated" : "Not Calibrated"
        }</div>
        <div class="cardSub">${
          m.exists
            ? `digest ${escapeHtml(m.digest ?? "")} · ${m.points} pts · LOO medAE ${formatWatts(m.looMedAeW)}`
            : "Run 'Wattch: Calibrate Host Counterfactual Model' for Approach B drift correction."
        }</div>
        <div class="cardMeta">path: <code>${escapeHtml(m.path)}</code></div>
      </div>
    </div>
  `;
}
