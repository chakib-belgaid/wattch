import * as vscode from "vscode";
import { RunReport, TestStatus, formatJoules } from "./model";
import {
  ImpactCompareReport,
  ImpactRecord,
  ImpactStatusReport,
} from "./impactModel";
import {
  escapeHtml,
  renderCompareBody,
  renderImpactBody,
  renderStatusBody,
} from "./impactHtml";

const STATUS_LABELS: Record<TestStatus, string> = {
  passed: "✓ passed",
  failed: "✗ failed",
  error: "⚠ error",
  over_budget: "🔥 over budget",
};

const STATUS_CLASSES: Record<TestStatus, string> = {
  passed: "passed",
  failed: "failed",
  error: "error",
  over_budget: "overBudget",
};


/** The "Wattch Energy & Impact" results tab: energy tests + counterfactual impact views. */
export class ResultsPanel {
  private panel: vscode.WebviewPanel | undefined;
  private lastReport: RunReport | undefined;
  private lastImpact: ImpactRecord | undefined;
  private lastCompare: ImpactCompareReport | undefined;
  private lastStatus: ImpactStatusReport | undefined;
  private impactHistory: ImpactRecord[] = [];
  private activeView: "tests" | "impact" | "compare" | "status" = "tests";

  private ensurePanel(title = "Wattch Energy & Impact"): vscode.WebviewPanel {
    if (!this.panel) {
      this.panel = vscode.window.createWebviewPanel(
        "energyTests.results",
        title,
        vscode.ViewColumn.Active,
        { enableScripts: false }
      );
      this.panel.onDidDispose(() => {
        this.panel = undefined;
      });
    } else {
      this.panel.title = title;
      this.panel.reveal(undefined, true);
    }
    return this.panel;
  }

  show(report?: RunReport): void {
    if (report) {
      this.lastReport = report;
      this.activeView = "tests";
    }
    const panel = this.ensurePanel("Wattch Energy Tests");
    panel.webview.html = this.render();
  }

  showImpact(record: ImpactRecord): void {
    this.lastImpact = record;
    this.impactHistory = [record, ...this.impactHistory].slice(0, 20);
    this.activeView = "impact";
    const panel = this.ensurePanel("Wattch Energy Impact");
    panel.webview.html = this.renderShell(
      "Wattch Counterfactual Impact",
      renderImpactBody(record, this.impactHistory)
    );
  }

  showCompare(report: ImpactCompareReport): void {
    this.lastCompare = report;
    this.activeView = "compare";
    const panel = this.ensurePanel("Wattch A/B Impact Compare");
    panel.webview.html = this.renderShell(
      "Wattch A/B Impact Comparison",
      renderCompareBody(report)
    );
  }

  showStatus(status: ImpactStatusReport): void {
    this.lastStatus = status;
    this.activeView = "status";
    const panel = this.ensurePanel("Wattch Status");
    panel.webview.html = this.renderShell(
      "Wattch Daemon & Model Status",
      renderStatusBody(status)
    );
  }

  showError(message: string): void {
    this.lastReport = undefined;
    const panel = this.ensurePanel("Wattch Energy & Impact");
    panel.webview.html = this.renderShell(
      "Wattch Error",
      `<p class="banner failedBanner">${escapeHtml(message)}</p>
       <p>Start a daemon and check the <code>energyTests.*</code> settings, then run again.</p>`
    );
  }

  private render(): string {
    if (this.activeView === "impact" && this.lastImpact) {
      return this.renderShell(
        "Wattch Counterfactual Impact",
        renderImpactBody(this.lastImpact, this.impactHistory)
      );
    }
    if (this.activeView === "compare" && this.lastCompare) {
      return this.renderShell(
        "Wattch A/B Impact Comparison",
        renderCompareBody(this.lastCompare)
      );
    }
    if (this.activeView === "status" && this.lastStatus) {
      return this.renderShell(
        "Wattch Daemon & Model Status",
        renderStatusBody(this.lastStatus)
      );
    }
    if (!this.lastReport) {
      return this.renderShell(
        "Wattch Energy & Impact",
        "<p>No results yet. Run energy tests or choose <strong>Wattch: Measure Command Energy Impact</strong>.</p>"
      );
    }
    const report = this.lastReport;

    const domains = [
      ...new Set(report.results.flatMap((r) => Object.keys(r.energyJoules))),
    ].sort();

    const header = ["Test", "Status", "Time", "Total energy"]
      .concat(domains.map((d) => escapeHtml(d)))
      .concat(["Budget"])
      .map((h) => `<th>${h}</th>`)
      .join("");

    const rows = report.results
      .map((result) => {
        const cells = [
          `<td class="testName">${escapeHtml(result.id)}${
            result.error
              ? `<div class="errorText">${escapeHtml(
                  result.error.trim().split("\n").slice(-1)[0]
                )}</div>`
              : ""
          }</td>`,
          `<td class="${STATUS_CLASSES[result.status]}">${
            STATUS_LABELS[result.status]
          }</td>`,
          `<td>${(result.wallTimeS * 1000).toFixed(1)} ms</td>`,
          `<td><strong>${formatJoules(result.totalJoules)}</strong></td>`,
        ];
        for (const domain of domains) {
          const joules = result.energyJoules[domain];
          cells.push(
            `<td>${joules === undefined ? "—" : formatJoules(joules)}</td>`
          );
        }
        cells.push(
          `<td>${
            result.budgetJoules === null
              ? "—"
              : formatJoules(result.budgetJoules)
          }</td>`
        );
        return `<tr>${cells.join("")}</tr>`;
      })
      .join("\n");

    const summary = report.summary;
    const summaryLine =
      `${summary.total} tests — ` +
      `<span class="passed">${summary.passed} passed</span>, ` +
      `<span class="failed">${summary.failed} failed</span>, ` +
      `<span class="error">${summary.error} errors</span>, ` +
      `<span class="overBudget">${summary.overBudget} over budget</span>` +
      ` · socket ${escapeHtml(report.socket)}`;

    const discoveryErrors = report.discoveryErrors.length
      ? `<p class="banner failedBanner">Discovery errors: ${report.discoveryErrors
          .map((e) => `${escapeHtml(e.file)} (${escapeHtml(e.message)})`)
          .join(", ")}</p>`
      : "";

    return this.renderShell(
      "Energy Tests",
      `
      ${discoveryErrors}
      <p class="banner">${summaryLine}</p>
      <table>
        <thead><tr>${header}</tr></thead>
        <tbody>${rows}</tbody>
      </table>
      <p class="footnote">Energy from cumulative hardware counters via the
      Wattch daemon. Tag boundaries are quantized to the sampling interval.</p>
    `
    );
  }

  private renderShell(heading: string, body: string): string {
    return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<style>
  body { font-family: var(--vscode-font-family); color: var(--vscode-foreground); padding: 0 1rem 1.5rem; }
  table { border-collapse: collapse; width: 100%; margin-top: 0.5rem; }
  th, td { text-align: left; padding: 5px 10px; border-bottom: 1px solid var(--vscode-widget-border, #444); }
  th { position: sticky; top: 0; background: var(--vscode-editor-background); }
  .passed { color: var(--vscode-testing-iconPassed, #2dba4e); }
  .failed { color: var(--vscode-testing-iconFailed, #f14c4c); }
  .error { color: var(--vscode-testing-iconErrored, #cca700); }
  .overBudget { color: var(--vscode-testing-iconFailed, #f14c4c); font-weight: 600; }
  .banner { padding: 6px 0; }
  .failedBanner { color: var(--vscode-testing-iconFailed, #f14c4c); }
  .errorText { font-size: 0.85em; opacity: 0.8; }
  .testName { font-family: var(--vscode-editor-font-family, monospace); }
  .footnote { opacity: 0.72; font-size: 0.85em; margin-top: 1rem; }
  .headerRow { display: flex; align-items: center; gap: 10px; margin: 8px 0; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 4px; font-weight: 700; font-size: 0.8em; letter-spacing: 0.04em; }
  .badgeValid { background: rgba(45, 186, 78, 0.18); color: var(--vscode-testing-iconPassed, #2dba4e); }
  .badgeDegraded { background: rgba(204, 167, 0, 0.2); color: var(--vscode-testing-iconErrored, #cca700); }
  .badgeInvalid { background: rgba(241, 76, 76, 0.2); color: var(--vscode-testing-iconFailed, #f14c4c); }
  .reasons { font-size: 0.9em; }
  .muted { opacity: 0.65; }
  .cmdLine { margin: 4px 0 12px; opacity: 0.9; }
  .cardGrid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin: 10px 0 16px; }
  .card { border: 1px solid var(--vscode-widget-border, #444); border-radius: 6px; padding: 12px; }
  .cardAccent { border-color: var(--vscode-focusBorder, #007acc); }
  .cardTitle { font-size: 0.82em; text-transform: uppercase; letter-spacing: 0.04em; opacity: 0.75; }
  .cardPrimary { font-size: 1.55em; font-weight: 700; margin: 4px 0; }
  .cardSub { font-size: 0.95em; opacity: 0.9; }
  .cardMeta { font-size: 0.82em; opacity: 0.72; margin-top: 6px; word-break: break-all; }
  .kvKey { opacity: 0.8; width: 36%; }
</style>
</head>
<body>
<h2>${escapeHtml(heading)}</h2>
${body}
</body>
</html>`;
  }
}
