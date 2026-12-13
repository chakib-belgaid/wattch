#!/usr/bin/env python3
"""Regenerate the documentation figures from Wattch's own synthetic daemons.

Every figure is drawn from data that the repository's daemons produce. No
hardware power meter is involved, and every figure says so:

- ``wattch-powerd --backend synthetic``: a live capture through ``pywattch``.
  Its counters advance by a seeded random step per read, so the values have a
  realistic shape but do not respond to any workload.
- ``wattch-testd --dry-run``: the byte-for-byte deterministic output of a
  bundled scenario.

Each figure is written twice, ``<name>.light.svg`` and ``<name>.dark.svg``,
and the docs embed them with ``#gh-light-mode-only`` / ``#gh-dark-mode-only``
so the site (and GitHub) show the one matching the reader's theme.

Usage, from the repository root:

    cargo build -p wattch-powerd -p wattch-testd
    python3 -m venv .venv-figures
    .venv-figures/bin/pip install -e 'clients/python[profiler]' matplotlib
    .venv-figures/bin/python docs/assets/figures/generate.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
from contextlib import contextmanager
from pathlib import Path

import matplotlib

matplotlib.use("svg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import Rectangle  # noqa: E402

from pywattch import WattchClient  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent
TARGET = REPO / "target" / "debug"
SEED = 7

# Reference data-viz palette, validated (CVD and normal-vision separation) on
# the docs site's surfaces: light #ffffff, dark #1b1b1d. Slots are used in this
# fixed order; light-mode slots 2-4 are below 3:1 contrast, so every line is
# also labelled directly.
THEMES = {
    "light": {
        "series": ["#257de0", "#f47230", "#00b894", "#f2a600"],
        "text": "#191919",
        "muted": "#666666",
        "grid": "#e6e6e6",
        "axis": "#bdbdbd",
        "surface": "#ffffff",
        "neutral": "#9c9c9c",
        "band": "#f1f1f1",
        "block": "#9dc8f7",
        "block_text": "#191919",
    },
    "dark": {
        "series": ["#338ced", "#e76624", "#00a888", "#d28e05"],
        "text": "#efefef",
        "muted": "#9c9c9c",
        "grid": "#303033",
        "axis": "#56565a",
        "surface": "#1b1b1d",
        "neutral": "#7a7a7a",
        "band": "#26262a",
        "block": "#1b64be",
        "block_text": "#efefef",
    },
}

SYNTHETIC_NOTE = "Synthetic data: wattch-powerd --backend synthetic (seed 7), not a hardware measurement."


# --------------------------------------------------------------------------- #
# Daemons and data
# --------------------------------------------------------------------------- #


@contextmanager
def synthetic_powerd(socket_dir: Path):
    socket = socket_dir / "wattch-powerd.sock"
    proc = subprocess.Popen(
        [
            str(TARGET / "wattch-powerd"),
            "--backend",
            "synthetic",
            "--seed",
            str(SEED),
            "--os-telemetry",
            "off",
            "--socket",
            str(socket),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(100):
            if socket.exists():
                break
            time.sleep(0.05)
        else:
            raise RuntimeError("wattch-powerd did not create its socket")
        yield socket
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def capture_synthetic(socket: Path, duration_s: float = 2.0, interval_ms: int = 10):
    """Return {source_path: [(t_s, value), ...]} for the four synthetic sources."""
    with WattchClient(socket_path=str(socket), client_name="docs-figures") as client:
        by_path = {s.source_path: s for s in client.sources}
        paths = [
            "cpu/package/0/energy",
            "cpu/package/0/core/energy",
            "cpu/package/0/dram/energy",
            "gpu/0/power",
        ]
        ids = {by_path[p].local_source_id: p for p in paths}
        batches = client.capture(
            duration_s=duration_s, interval_ms=interval_ms, source_ids=list(ids)
        )
    series: dict[str, list[tuple[float, float]]] = {p: [] for p in paths}
    t0 = None
    for batch in batches:
        for sample in batch.samples:
            if t0 is None:
                t0 = sample.monotonic_ns
            series[ids[sample.source_id]].append(
                ((sample.monotonic_ns - t0) / 1e9, sample.numeric_value)
            )
    return series


def testd_dry_run(scenario: str):
    """Return {source_id: [(tick, monotonic_ns, value), ...]} and the scenario."""
    path = REPO / "examples" / "scenarios" / scenario
    out = subprocess.run(
        [str(TARGET / "wattch-testd"), "--scenario", str(path), "--dry-run"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    rows: dict[int, list[tuple[int, int, float]]] = {}
    for line in out.splitlines():
        if not line.startswith("{"):
            continue
        batch = json.loads(line)
        tick = batch["batch_sequence_no"]
        for s in batch["samples"]:
            rows.setdefault(s["source_id"], []).append(
                (tick, s["monotonic_ns"], float(s["value"]["value"]))
            )
    return rows, json.loads(path.read_text())


def profile_docs_example(socket: Path) -> dict:
    """Run the profiler guide's example program and return EnergyProfiler.to_dict()."""
    program = textwrap.dedent(
        f"""
        import json, time
        from pywattch import EnergyProfiler


        def parse(n):
            total = 0
            for i in range(n):
                total += i % 7
            return total


        def compute(n):
            total = 0
            for i in range(n):
                total += i * i
            return total


        def main():
            parse(2_000_000)
            compute(4_000_000)
            time.sleep(0.1)


        with EnergyProfiler(socket_path={str(socket)!r}) as ep:
            main()

        print(json.dumps(ep.to_dict()))
        """
    )
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "app.py"
        app.write_text(program)
        out = subprocess.run(
            [sys.executable, "app.py"], cwd=tmp, check=True, capture_output=True, text=True
        ).stdout
    return json.loads(out.strip().splitlines()[-1])


# --------------------------------------------------------------------------- #
# Styling helpers
# --------------------------------------------------------------------------- #


def style(theme: dict) -> None:
    plt.rcParams.update(
        {
            "svg.fonttype": "none",
            "font.family": "sans-serif",
            "font.sans-serif": ["Inter", "Helvetica", "Arial", "DejaVu Sans"],
            "font.size": 11,
            "text.color": theme["text"],
            "axes.labelcolor": theme["muted"],
            "axes.edgecolor": theme["axis"],
            "axes.facecolor": "none",
            "figure.facecolor": "none",
            "savefig.facecolor": "none",
            "xtick.color": theme["muted"],
            "ytick.color": theme["muted"],
            "axes.titlesize": 12,
            "axes.titleweight": "bold",
            "axes.titlecolor": theme["text"],
            "axes.titlelocation": "left",
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.grid": True,
            "axes.grid.axis": "y",
            "axes.axisbelow": True,
            "grid.color": theme["grid"],
            "grid.linewidth": 0.8,
            "lines.linewidth": 2.0,
            "lines.solid_capstyle": "round",
            "legend.frameon": False,
        }
    )


def note(fig, text: str, theme: dict) -> None:
    fig.text(0.01, 0.01, text, fontsize=9, color=theme["muted"], ha="left", va="bottom")


def save(fig, name: str, mode: str) -> None:
    path = OUT / f"{name}.{mode}.svg"
    fig.savefig(path, format="svg", metadata={"Date": None, "Creator": None})
    plt.close(fig)
    print(f"wrote {path.relative_to(REPO)}")


def spread_labels(ys: list[float], min_gap: float) -> list[float]:
    """Nudge end-of-line label positions apart so they never overlap."""
    order = sorted(range(len(ys)), key=lambda i: ys[i])
    placed = list(ys)
    for a, b in zip(order, order[1:]):
        if placed[b] - placed[a] < min_gap:
            placed[b] = placed[a] + min_gap
    return placed


# --------------------------------------------------------------------------- #
# Figures
# --------------------------------------------------------------------------- #

LABELS = {
    "cpu/package/0/energy": "package",
    "cpu/package/0/core/energy": "core",
    "cpu/package/0/dram/energy": "DRAM",
    "gpu/0/power": "GPU",
}


def window_power(series, window_s: float = 0.1):
    """Average watts per window: energy delta / time for counters, mean for instant."""
    out = {}
    for path, points in series.items():
        end = points[-1][0]
        xs, ys = [], []
        start = 0.0
        while start + window_s <= end + 1e-9:
            inside = [p for p in points if start - 1e-9 <= p[0] <= start + window_s + 1e-9]
            if len(inside) >= 2:
                if path == "gpu/0/power":
                    value = sum(v for _, v in inside) / len(inside)
                else:
                    dt = inside[-1][0] - inside[0][0]
                    value = (inside[-1][1] - inside[0][1]) / 1e6 / dt
                xs.append(start + window_s / 2)
                ys.append(value)
            start += window_s
        out[path] = (xs, ys)
    return out


def fig_capture_power(series, mode: str) -> None:
    theme = THEMES[mode]
    style(theme)
    fig, (raw_ax, pw_ax) = plt.subplots(
        2, 1, figsize=(8, 6.2), sharex=True, gridspec_kw={"height_ratios": [1, 1.5]}
    )
    fig.subplots_adjust(left=0.1, right=0.86, top=0.9, bottom=0.12, hspace=0.45)

    pkg = series["cpu/package/0/energy"]
    raw_ax.plot(
        [t for t, _ in pkg],
        [v / 1e6 for _, v in pkg],
        color=theme["series"][0],
    )
    raw_ax.set_title("What the daemon sends: the raw cumulative package counter")
    raw_ax.set_ylabel("raw value (×10⁶ µJ)")
    raw_ax.text(
        pkg[-1][0] + 0.03, pkg[-1][1] / 1e6, "package", color=theme["text"], va="center"
    )

    power = window_power(series)
    ends = []
    for i, path in enumerate(LABELS):
        xs, ys = power[path]
        pw_ax.plot(xs, ys, color=theme["series"][i])
        ends.append((path, xs[-1], ys[-1]))
    placed = spread_labels([e[2] for e in ends], min_gap=1.1)
    for (path, x, _), y in zip(ends, placed):
        pw_ax.text(x + 0.05, y, LABELS[path], color=theme["text"], va="center")
    pw_ax.set_title("What a client derives: average power per 100 ms window")
    pw_ax.set_ylabel("watts")
    pw_ax.set_xlabel("time since first sample (s)")
    pw_ax.set_ylim(bottom=0)
    pw_ax.legend(
        [plt.Line2D([], [], color=c) for c in theme["series"]],
        list(LABELS.values()),
        ncol=4,
        loc="lower left",
        bbox_to_anchor=(0, 1.12),
        fontsize=10,
        handlelength=1.4,
    )
    fig.suptitle(
        "One 2 s capture at a 10 ms interval", x=0.01, ha="left", fontsize=14, fontweight="bold"
    )
    note(fig, SYNTHETIC_NOTE + " Counter deltas → watts in the client.", theme)
    save(fig, "capture-power", mode)


def fig_double_count(series, mode: str) -> None:
    theme = THEMES[mode]
    style(theme)
    joules = {
        p: (series[p][-1][1] - series[p][0][1]) / 1e6
        for p in ["cpu/package/0/energy", "cpu/package/0/core/energy", "cpu/package/0/dram/energy"]
    }
    pkg, core, dram = joules.values()
    fig, ax = plt.subplots(figsize=(8, 3.4))
    fig.subplots_adjust(left=0.2, right=0.97, top=0.7, bottom=0.24)
    ax.grid(False)
    ax.grid(True, axis="x")
    gap = 0.004 * (pkg + core + dram)  # 2px-ish surface gap between stacked fills
    bars = [
        ("top-level total\n(package only)", [("package", pkg, 0)]),
        ("naive sum of\nevery zone", [("package", pkg, 0), ("core", core, 1), ("DRAM", dram, 2)]),
    ]
    for row, (label, parts) in enumerate(reversed(bars)):
        left = 0.0
        for name, value, slot in parts:
            ax.barh(
                row,
                value - gap,
                left=left,
                height=0.55,
                color=theme["series"][slot],
                edgecolor="none",
            )
            left += value
        ax.text(left + 0.01 * pkg, row, f"{left:.2f} J", va="center", color=theme["text"])
    ax.set_yticks([0, 1], [b[0] for b in reversed(bars)])
    ax.set_xlabel("joules over the 2 s capture")
    ax.set_xlim(0, (pkg + core + dram) * 1.12)
    ax.tick_params(axis="y", length=0)
    extra = core + dram
    ax.set_title(
        f"Core and DRAM are children of package: summing every zone\n"
        f"counts {extra:.2f} J twice (+{extra / pkg:.0%})",
        fontsize=11,
        pad=30,
    )
    ax.legend(
        [Rectangle((0, 0), 1, 1, color=c) for c in theme["series"][:3]],
        ["package", "core (child)", "DRAM (child)"],
        ncol=3,
        loc="lower left",
        bbox_to_anchor=(0, 1.0),
        fontsize=10,
        handlelength=1.0,
    )
    note(fig, SYNTHETIC_NOTE, theme)
    save(fig, "nested-double-count", mode)


def unwrap(values: list[float], max_value: float) -> list[float]:
    out, offset, prev = [], 0.0, None
    for v in values:
        if prev is not None and v < prev:
            offset += max_value
        out.append(v + offset)
        prev = v
    return out


def fig_counter_wrap(rows, scenario, mode: str) -> None:
    theme = THEMES[mode]
    style(theme)
    src = next(s for s in scenario["sources"] if s["local_source_id"] == 1)
    ticks = [r[0] for r in rows[1]]
    raw = [r[2] for r in rows[1]]
    fixed = unwrap(raw, src["max_value"])
    fig, ax = plt.subplots(figsize=(8, 3.6))
    fig.subplots_adjust(left=0.1, right=0.83, top=0.82, bottom=0.2)
    ax.axhline(src["max_value"], color=theme["neutral"], linewidth=1, linestyle=(0, (4, 3)))
    ax.text(0, src["max_value"] + 3, f"max_value = {src['max_value']:.0f} J", color=theme["muted"], fontsize=9)
    ax.plot(ticks, fixed, color=theme["series"][1], marker="o", markersize=5)
    ax.plot(ticks, raw, color=theme["series"][0], marker="o", markersize=5)
    ax.text(ticks[-1] + 0.2, fixed[-1], "unwrapped\n(client)", color=theme["text"], va="center")
    ax.text(ticks[-1] + 0.2, raw[-1], "raw value\n(as sent)", color=theme["text"], va="center")
    ax.set_xticks(ticks)
    ax.set_xlabel("tick (10 ms)")
    ax.set_ylabel("joules")
    ax.set_ylim(0, 135)
    ax.set_title("A cumulative counter wraps at max_value; the client adds the range back")
    note(
        fig,
        "Deterministic data: wattch-testd --dry-run, examples/scenarios/quality_faults.json, source 1.",
        theme,
    )
    save(fig, "counter-wrap", mode)


def fig_quality_faults(rows, scenario, mode: str) -> None:
    theme = THEMES[mode]
    style(theme)
    ticks_total = scenario["ticks"]
    tick_ns = scenario["tick_ns"]
    src = {s["local_source_id"]: s for s in scenario["sources"]}
    fig, axes = plt.subplots(2, 3, figsize=(10, 6))
    fig.subplots_adjust(left=0.07, right=0.98, top=0.86, bottom=0.12, hspace=0.6, wspace=0.32)
    blue = theme["series"][0]

    def series(sid):
        return [r[0] for r in rows[sid]], [r[2] for r in rows[sid]]

    def frame(ax, title, ylabel):
        ax.set_title(title, fontsize=11)
        ax.set_ylabel(ylabel)
        ax.set_xlim(-0.5, ticks_total - 0.5)
        ax.set_xticks(range(0, ticks_total, 3))
        ax.set_xlabel("tick")

    # 1. counter wrap
    ax = axes[0][0]
    x, y = series(1)
    ax.plot(x, y, color=blue, marker="o", markersize=4)
    frame(ax, "Counter wrap (source 1)", "J")

    # 2. trace gap
    ax = axes[0][1]
    x, y = series(2)
    skipped = src[2]["emission"]["skip_ticks"]
    ax.axvspan(min(skipped) - 0.5, max(skipped) + 0.5, color=theme["band"], zorder=0)
    ax.text((min(skipped) + max(skipped)) / 2, 2.15, "no\nsamples", ha="center", fontsize=9, color=theme["muted"])
    ax.plot(x, [v / 1e9 for v in y], color=blue, marker="o", markersize=4, linestyle="none")
    frame(ax, "Trace gap (source 2)", "GHz")

    # 3. disappearance
    ax = axes[0][2]
    x, y = series(3)
    last = src[3]["emission"]["stop_after_tick"]
    ax.axvspan(last + 0.5, ticks_total - 0.5, color=theme["band"], zorder=0)
    ax.text((last + ticks_total) / 2, 55.6, "still advertised,\nno samples", ha="center", fontsize=9, color=theme["muted"])
    ax.plot(x, y, color=blue, marker="o", markersize=4)
    ax.set_ylim(50, 57)
    frame(ax, "Source disappears (source 3)", "°C")

    # 4. clock drift
    ax = axes[1][0]
    x = [r[0] for r in rows[5]]
    err = [(r[1] - r[0] * tick_ns) / 1000 for r in rows[5]]
    ax.plot(x, err, color=blue, marker="o", markersize=4)
    frame(ax, "Clock drift + jitter (source 5)", "µs from nominal")

    # 5. sampling alias
    ax = axes[1][1]
    values = src[6]["behavior"]["values"]
    truth = [values[t % len(values)] for t in range(ticks_total)]
    ax.step(range(ticks_total), truth, where="mid", color=theme["neutral"], linewidth=1.2, linestyle=(0, (3, 2)))
    x, y = series(6)
    ax.plot(x, y, color=blue, marker="o", markersize=6, linestyle="none")
    ax.text(-0.3, 122, "dashed: scenario signal\ndots: samples, every 2nd tick", fontsize=9, color=theme["muted"], va="center")
    ax.set_ylim(-8, 140)
    ax.set_yticks([0, 50, 100])
    frame(ax, "Sampling alias (source 6)", "W")

    axes[1][2].axis("off")
    axes[1][2].text(
        0.0,
        0.5,
        "Each panel is one source of the bundled\n"
        "quality_faults scenario, exactly as\n"
        "wattch-testd --dry-run prints it.\n\n"
        "Validators and clients are tested\n"
        "against these faults before any\n"
        "real hardware is involved.",
        va="center",
        fontsize=10,
        color=theme["muted"],
    )
    fig.suptitle(
        "Scripted faults in examples/scenarios/quality_faults.json",
        x=0.01,
        ha="left",
        fontsize=14,
        fontweight="bold",
    )
    note(fig, "Deterministic data: wattch-testd --dry-run (identical on every run).", theme)
    save(fig, "quality-faults", mode)


def fig_profiler(report: dict, mode: str) -> None:
    theme = THEMES[mode]
    style(theme)
    total = report["root"]["total_joules"]
    fig, ax = plt.subplots(figsize=(9, 3.0))
    fig.subplots_adjust(left=0.02, right=0.98, top=0.8, bottom=0.14)
    ax.axis("off")
    rows = []

    def walk(node, x0, depth):
        rows.append((depth, x0, node))
        x = x0
        for child in sorted(node.get("children", []), key=lambda c: -c["total_joules"]):
            if child["total_joules"] / total >= 0.01:
                walk(child, x, depth + 1)
            x += child["total_joules"]

    walk(report["root"], 0.0, 0)
    depth_max = max(d for d, _, _ in rows)
    gap = total * 0.003
    for depth, x0, node in rows:
        width = node["total_joules"]
        y = depth_max - depth
        ax.add_patch(
            Rectangle((x0, y), max(width - gap, 0), 0.86, color=theme["block"], linewidth=0)
        )
        share = width / total
        label = f"{node['function']}  {width:.2f} J · {share:.0%}"
        if share < 0.3:
            label = f"{node['function']}\n{width:.2f} J · {share:.0%}"
        ax.text(x0 + total * 0.008, y + 0.43, label, va="center", fontsize=10, color=theme["block_text"])
    ax.set_xlim(0, total)
    ax.set_ylim(0, depth_max + 1)
    ax.set_title(
        f"EnergyProfiler: {total:.2f} J over {report['duration_s']:.2f} s, attributed by time share (width = joules)",
        fontsize=11,
    )
    note(fig, SYNTHETIC_NOTE + " Program: the example on this page.", theme)
    save(fig, "profiler-icicle", mode)


def main() -> None:
    for binary in ("wattch-powerd", "wattch-testd"):
        if not (TARGET / binary).exists():
            sys.exit(f"missing {TARGET / binary}: run `cargo build -p wattch-powerd -p wattch-testd`")
    with tempfile.TemporaryDirectory(prefix="wattch-figures-") as tmp:
        os.chmod(tmp, 0o700)
        with synthetic_powerd(Path(tmp)) as socket:
            series = capture_synthetic(socket)
            report = profile_docs_example(socket)
    rows, scenario = testd_dry_run("quality_faults.json")
    for mode in THEMES:
        fig_capture_power(series, mode)
        fig_double_count(series, mode)
        fig_counter_wrap(rows, scenario, mode)
        fig_quality_faults(rows, scenario, mode)
        fig_profiler(report, mode)


if __name__ == "__main__":
    main()
