---
title: VSCode Energy Tests extension
sidebar_label: VSCode extension
description: Run energy tests and measure command energy impact from VS Code through the Wattch Python client.
---

The extension in [`editors/vscode-energy-tests`](https://github.com/chakib-belgaid/wattch/tree/main/editors/vscode-energy-tests) (package `wattch-energy-tests`, version 0.4.0, display name "Wattch Energy & Impact") adds two things to VS Code:

- an **Energy Tests** view that discovers and runs [energy tests](../energy-tests.md) and shows per-test joules;
- commands that run the [impact estimator](./impact-estimator.md) (`wattch-impact`) on a shell command, compare two commands, calibrate the host model and show daemon status.

All measurement logic lives in Python. The extension runs the configured interpreter with `-m pywattch.energytest` or `-m pywattch.impact.cli`, parses the JSON report (`schema_version` 1; any other version is rejected with an error) and renders it.

```mermaid
flowchart LR
  X["VS Code extension<br/>(tree view + results tab)"] -- execFile --> T["python -m pywattch.energytest"]
  X -- execFile --> I["python -m pywattch.impact.cli"]
  T --> D["Wattch daemon socket<br/>wattch-powerd / wattch-testd"]
  I --> D
```

## Requirements

- VS Code 1.85 or newer (`engines.vscode: ^1.85.0`).
- A running daemon. Use `wattch-powerd --backend synthetic` for wiring and UI work, `wattch-powerd` with RAPL for real numbers, or `wattch-testd --scenario …` for deterministic values. See [Running wattch-powerd](../powerd.md).
- `pywattch` 0.4.0 or newer installed for the interpreter in `energyTests.pythonPath`, for example `pip install -e clients/python` from the repository. See [Python client](./python-client.md).

## Build and install

From `editors/vscode-energy-tests`:

```bash
npm ci            # or npm install
npm run build     # tsc -> out/
npm test          # tsc && node --test out/test/*.test.js
npm run watch     # tsc -w while developing
```

To try it, open the folder in VS Code and press F5. This starts an Extension Development Host with the extension loaded.

Released versions are on the VS Code Marketplace and Open VSX, and every [GitHub Release](https://github.com/chakib-belgaid/wattch/releases/latest) carries the `.vsix`. Install a `.vsix` with **Extensions: Install from VSIX…** or `code --install-extension <file>.vsix`.

To package it yourself (Node 22+ for `vsce`), run `npx @vscode/vsce package --no-dependencies`. The `vscode:prepublish` script compiles `out/` first; `.vscodeignore` keeps sources and tests out of the package. CI packages the extension on every pull request that changes it; see [Releasing](../development/releasing.md).

## The Energy Tests view

The activity bar gets an **Energy Tests** container (lightning icon) with one tree view:

- Tests are grouped by file. A test shows its budget before it runs. After a run it shows `<energy> · <wall time> ms` and a status icon (passed, failed, error, or a flame for `over_budget`). The tooltip shows the error message or the status.
- The tree refreshes when the extension activates, and whenever a file matching `**/*energy_test*.py` is created, changed or deleted.
- The view title bar has **Run All**, **Measure Command Energy Impact**, **Calibrate Host Counterfactual Model** and **Refresh**. Each test row has an inline **Run Test** button.

The extension runs these commands, from `energyTests.rootDir` (default: the first workspace folder), with a 10-minute timeout:

```bash
<pythonPath> -m pywattch.energytest discover --root <rootDir> --json
<pythonPath> -m pywattch.energytest run --root <rootDir> --interval-ms <intervalMs> --json \
  [--socket <socketPath>] [--repeat <repeat>] [--test <file>::<name> ...]
```

`--socket` is passed only when `energyTests.socketPath` is set; otherwise the Python client auto-detects the socket. `--repeat` is passed only when `energyTests.repeat` is above 0. The runner exits 1 when a test fails, but it still prints a report, so the extension treats only missing stdout as a process failure. Import errors during discovery appear as a warning naming the files.

The results open in a webview tab (scripts disabled). The tab has a summary line (passed, failed, errors, over budget, socket), then one row per test: status, wall time, total energy, one column per energy domain the report contains (for example `cpu/package/0/energy`), and the budget.

![VS Code with the Energy Tests view listing three passed tests and the Wattch Energy Tests tab showing time, total energy, per-domain joules and budget](../assets/screenshots/vscode-energy-tests.light.png#gh-light-mode-only)
![VS Code with the Energy Tests view listing three passed tests and the Wattch Energy Tests tab showing time, total energy, per-domain joules and budget](../assets/screenshots/vscode-energy-tests.dark.png#gh-dark-mode-only)

*`examples/energy-tests` run against `wattch-powerd --backend synthetic` (code-server 4.150, VS Code 1.150). Synthetic values: good for wiring and UI, not for claims.*

## Impact commands

These commands call `python -m pywattch.impact.cli` with `--format json`. They pass `--socket` when it is configured and `--model` when `energyTests.impactModelPath` is set. Otherwise the CLI uses its cached model.

| Command | What it runs | What it shows |
| --- | --- | --- |
| **Wattch: Measure Command Energy Impact** | `run --pre-s <pre> --post-s <post> --quiet-target -- /bin/sh -c "<command>"` | validity badge and reasons, Approach A and B cards (J, W ± uncertainty, baseline), a telemetry table (boundary, model digest and range, anchor, target/rest CPU and switch rates, GPU/ANE, horizon energy), the claim wording, and up to 20 recent runs from this session |
| **Wattch: Compare Two Commands (A/B ABBA)** | `compare --shell --repeats 1 --pre-s … --post-s … --quiet-target --cmd-a … --cmd-b …` | an "invalid" banner with reasons when it applies, cards for A, B and delta (B − A, percent, pairs where B was lower), and a per-run table |
| **Wattch: Calibrate Host Counterfactual Model** | `calibrate --quiet [--quick]`, 3-minute timeout | a notification with points, digest and LOO median error, then the status view |
| **Wattch: Check Daemon & Model Status** | `status`, 15-second timeout | daemon card (connected, name, version, protocol, socket, source count, boundary) and model card |

![The Wattch Counterfactual Impact tab: a DEGRADED badge with reason model_uncalibrated, Approach A and Approach B cards, and a telemetry table](../assets/screenshots/vscode-impact.light.png#gh-light-mode-only)
![The Wattch Counterfactual Impact tab: a DEGRADED badge with reason model_uncalibrated, Approach A and Approach B cards, and a telemetry table](../assets/screenshots/vscode-impact.dark.png#gh-dark-mode-only)

*Measure Command against `wattch-powerd --backend synthetic` with no calibrated model, so the run is honestly flagged `DEGRADED (model_uncalibrated)`. Synthetic counters do not respond to the command; the numbers mean nothing.*

The Measure prompt is pre-filled with the last command you ran. If there is none and the active editor holds a `.py` file, it is pre-filled with `<pythonPath> "<file>"`. The target's own output is discarded (`--quiet-target`). Compare always runs one ABBA block, which is four runs. For more repeats, use the CLI. Progress notifications cannot be cancelled. Errors from test runs and impact commands appear in the results tab. Discovery failures appear as notifications.

## Commands and settings

| Command id | Title | Where |
| --- | --- | --- |
| `energyTests.refresh` | Energy Tests: Refresh | view title, palette |
| `energyTests.runAll` | Energy Tests: Run All | view title, palette |
| `energyTests.runTest` | Energy Tests: Run Test | inline on a test (runs all tests from the palette) |
| `energyTests.openResults` | Energy Tests: Open Results | palette |
| `energyTests.measureCommand` | Wattch: Measure Command Energy Impact | view title, palette |
| `energyTests.compareCommands` | Wattch: Compare Two Commands (A/B ABBA) | palette |
| `energyTests.calibrateHost` | Wattch: Calibrate Host Counterfactual Model | view title, palette |
| `energyTests.checkStatus` | Wattch: Check Daemon & Model Status | palette |

| Setting | Default | Meaning |
| --- | --- | --- |
| `energyTests.pythonPath` | `python3` | interpreter with `pywattch` installed |
| `energyTests.socketPath` | empty | daemon socket; empty lets the Python client auto-detect it |
| `energyTests.rootDir` | empty | directory scanned for tests and used as working directory; empty means the workspace root |
| `energyTests.intervalMs` | `10` | sampling interval for energy tests, in ms |
| `energyTests.repeat` | `0` | override per-test repeat; 0 keeps each test's own setting |
| `energyTests.impactModelPath` | empty | host model JSON; empty means `~/.cache/wattch/host_model.json` |
| `energyTests.impactPreSeconds` | `3` | pre-run baseline window for impact runs |
| `energyTests.impactPostSeconds` | `3` | post-run recovery window for impact runs |
| `energyTests.impactQuickCalibrate` | `true` | use the quick (~26 s) calibration sweep instead of the full (~50 s) one |

## Developing and testing

The sources are in `src/`:

| File | Contents |
| --- | --- |
| `extension.ts` | activation, settings, commands |
| `runner.ts` | energy-test process calls |
| `impactRunner.ts` | impact CLI calls |
| `model.ts`, `impactModel.ts` | JSON parsers and formatters |
| `tree.ts` | tree view |
| `resultsPanel.ts`, `impactHtml.ts` | webview HTML |

The tests in `test/` use `node:test`, have no VS Code dependency, and mock `child_process.execFile`. They cover:

- report parsing and schema-version rejection (`model.test.ts`);
- whether `--socket` is passed (`runner.test.ts`);
- impact record, compare and status parsing, HTML escaping, the exact CLI flags sent, and how failed workloads are displayed (`impact.test.ts`).

CI (the `vscode` job of `ci.yml`) runs `npm ci` and `npm test` on Node 22. `just test-ext` runs `npm test` locally.

:::note
Numbers from the synthetic backend are plausible but fake. They are good for checking the UI and wiring, and meaningless for claims. Energy-test boundaries are quantized to the sampling interval. See [Energy tests](../energy-tests.md) for the measurement semantics and [Impact estimator](./impact-estimator.md) for what an impact record does and does not claim.
:::
