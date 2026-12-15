# Homepage data

Everything the homepage plots comes from Wattch's own tools. The files in
`src/data/home/` are generated; regenerate them with the scripts here, never
by hand.

| Output | Source | Command |
|---|---|---|
| `src/data/home/hero-trace.json` | `hero-scenario.json`, run through `wattch-testd --dry-run` | `npm run home:hero-trace` |
| `src/data/home/measure-run.json` | a real `wattch run` artifact | `npm run home:measure-run -- <run-dir>` |
| `static/img/wattch-social-card.png` | `hero-trace.json` + workspace version | `npm run home:social-card` |

## What the data is, and is not

- **Hero trace: illustrative.** `hero-scenario.json` is a scripted
  deterministic scenario (cumulative CPU package and DRAM joules, instant GPU
  watts, five daemon-stamped events). The values are not a hardware
  measurement, and the homepage says so under the chart.
- **Measure demo: a real run on the synthetic backend.** Recorded with
  `wattch 0.5.3` against `wattch-powerd --backend synthetic` at
  `--interval-ms 20`. The frames, sequences and events are real; the values do
  not respond to the workload.
- **Profile output** (`src/data/home/profile-pyinstrument.json`) is the stdout
  of `pyinstrument -r pywattch.pyinstrument_renderer.EnergyRenderer app.py`
  against the same synthetic daemon, with ANSI colours kept; the JSON's
  `note` lists the one line left out. Re-record it with
  `-p color=true -p unicode=true` when stdout is not a terminal.
- **Test output** is pasted from a real `@energy_test` run against the same
  synthetic daemon. `src/components/home/WorkflowDemo.tsx` states the
  conditions next to each demo.
- **Research statistics** are not stored here. `docusaurus.config.ts` computes
  them at build time from the verified corpus with
  `research-impact/summary.mjs`, using the same rules as the Research Impact
  page.

When a backend is validated on hardware, replace the synthetic recordings with
a hardware run and update the captions in the same change.

## Requirements

- `wattch-testd` built (`cargo build --release -p wattch-testd`), or
  `WATTCH_TESTD` set, for the hero trace.
- Playwright with Chromium for the social card. It is not a site dependency.
