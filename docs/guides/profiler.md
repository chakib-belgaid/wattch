---
title: Energy profiler
sidebar_label: Energy profiler
description: Profile Python code with pyinstrument and spread the energy measured by a Wattch daemon over the call tree in proportion to time.
---

`pywattch.profiler.EnergyProfiler` runs a [pyinstrument](https://github.com/joerick/pyinstrument)
sampling profiler and a Wattch `EnergyMeter` over the same interval, then
distributes the measured joules over the call tree in proportion to the time
each frame was on the stack. It answers "where did this run spend its time,
and how much energy does that share of time correspond to?" It does not
measure the energy of individual functions: every per-function number is an
estimate, labelled `time_share_estimate` in the output.

There are two ways in: the `EnergyProfiler` Python API, and a pyinstrument
renderer, `EnergyRenderer`, that plugs into the `pyinstrument` command line
(see [From the pyinstrument command line](#from-the-pyinstrument-command-line)).

## Installation

The profiler needs the `profiler` extra, which installs `pyinstrument>=5.0`:

```bash
cd clients/python
.venv/bin/pip install -e '.[profiler]'
```

Without pyinstrument, `import pywattch` still works, but constructing an
`EnergyProfiler` raises `WattchError: pyinstrument is required for
EnergyProfiler; install with: pip install pywattch[profiler]`.

Like every `pywattch` entry point, the profiler reads energy from a running
daemon. See [Python client](./python-client.md) for starting a daemon and for
how the socket is found.

## Usage

```python
EnergyProfiler(socket_path=None, interval_ms=10, profiler_interval_s=0.001)
```

`interval_ms` is the meter's sampling interval (0, or at least 10 for
`wattch-powerd`). `profiler_interval_s` is pyinstrument's sampling interval.
Use the profiler as a context manager, or call `start()` and `stop()`:

```python
import time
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


with EnergyProfiler() as ep:
    main()

print(ep.render_text(min_fraction=0.01))
report = ep.to_dict()
```

Create a new `EnergyProfiler` for each run. Reusing one instance makes
pyinstrument combine the call trees of all runs, while the energy covers only
the latest run.

## Output

`render_text(min_fraction=0.001, **console_options)` renders the run with
pyinstrument's console renderer, in joules: the same renderer as
[the pyinstrument command line](#from-the-pyinstrument-command-line). Saved as
`app.py` and run against the synthetic daemon (synthetic values, not a real
measurement), the example above prints, after the pyinstrument banner:

```text
Energy: 4.9198 J (attribution: time_share_estimate, not a per-function measurement)
  cpu/package/0/core/energy: 2.6146 J
  cpu/package/0/dram/energy: 0.6889 J
  cpu/package/0/energy: 4.9198 J

4.9198 J <module>  app.py:1
`- 4.9198 J main  app.py:19
   |- 2.4503 J compute  app.py:12
   |- 1.3303 J sleep  <built-in>
   `- 1.1391 J parse  app.py:5
```

The same tree drawn as an icicle, where width is attributed joules (from a
separate run of the same program, so the numbers differ slightly):

![Icicle chart: module and main span the full width; below them compute takes about half, sleep and parse about a quarter each](../assets/figures/profiler-icicle.light.svg#gh-light-mode-only)
![Icicle chart: module and main span the full width; below them compute takes about half, sleep and parse about a quarter each](../assets/figures/profiler-icicle.dark.svg#gh-dark-mode-only)

*Synthetic backend: attribution follows time share, so on synthetic counters the
widths reflect wall time only.*

The pyinstrument banner gives the profiled wall-clock time, the sample count
and the place the profile started. The energy header gives the total and the
joules of each domain. The total counts only top-level domains: the core and
DRAM zones are children of the package zone, so here the total equals the
package zone. Each tree line gives the joules attributed to the frame and its
callees, the function and its `file:line`. The tree goes through pyinstrument's
processors: repeated calls are merged and library frames are grouped. Frames
below `min_fraction` of the root's time are hidden (pyinstrument's
`filter_threshold`).

`console_options` go to pyinstrument's `ConsoleRenderer`: for example
`time="percent_of_total"` prints each frame's share instead of joules, and
`unicode=True`, `color=True` or `flat=True` work as in pyinstrument.

`to_dict()` and `ep.root` keep pyinstrument's raw tree instead, without the
processors and without `min_fraction`, so the machine-readable output loses
no frames.

`to_dict()` returns the same run as plain values (tree trimmed here):

```json
{
  "total_joules": 4.919763,
  "duration_s": 0.3708503530000371,
  "energy_by_domain": {
    "cpu/package/0/energy": 4.919763,
    "cpu/package/0/core/energy": 2.6145709999999998,
    "cpu/package/0/dram/energy": 0.688879
  },
  "attribution": "time_share_estimate",
  "root": {
    "function": "<module>",
    "location": "app.py:1",
    "time_s": 0.37056196899993665,
    "self_time_s": 0.0,
    "self_joules": 0.0,
    "total_joules": 4.919763,
    "children": ["... same keys, recursively ..."]
  }
}
```

The same values are available as `ep.total_joules`, `ep.energy_by_domain` and
`ep.root` (a `FrameEnergy` tree). `ep.root` raises `WattchError` until a run
has finished. If pyinstrument recorded no samples, the root is a single
`<no samples>` node.

## From the pyinstrument command line

`pywattch.pyinstrument_renderer.EnergyRenderer` is a pyinstrument renderer.
Pass its import path to `pyinstrument -r` to profile a script without changing
it:

```bash
pyinstrument -r pywattch.pyinstrument_renderer.EnergyRenderer app.py
```

pyinstrument creates the renderer before it runs the program and renders
after, so the renderer starts an `EnergyMeter` when it is created and stops it
when it renders. Run against the synthetic daemon (synthetic values), the
example above prints:

```text
Energy: 0.0440 J (attribution: time_share_estimate, not a per-function measurement)
  cpu/package/0/dram/energy: 0.0088 J
  cpu/package/0/energy: 0.0440 J

0.0440 J <module>  app.py:1
└─ 0.0440 J main  app.py:15
   ├─ 0.0196 J sleep  <built-in>
   ├─ 0.0177 J compute  app.py:9
   └─ 0.0067 J parse  app.py:3
```

The pyinstrument banner (duration, samples, CPU time) comes before these
lines. The attribution and the tree are the same as
`EnergyProfiler.render_text()`. pyinstrument's own options still apply:
`--show`, `--hide`, `-p flat`, `-p time=percent_of_total`, colour and unicode.

Wattch options go through `-p`:

```bash
pyinstrument -r pywattch.pyinstrument_renderer.EnergyRenderer \
  -p socket_path=/tmp/wattch-powerd.sock -p interval_ms=10 app.py
```

If the daemon cannot be reached, pyinstrument stops before running the
program and prints `Failed to create EnergyRenderer` with the reason.

The renderer also works with `pyinstrument.Profiler` in code. Create it before
the profiler starts:

```python
from pyinstrument import Profiler
from pywattch.pyinstrument_renderer import EnergyRenderer

renderer = EnergyRenderer()  # starts the energy meter
with Profiler() as profiler:
    main()
print(profiler.output(renderer))  # stops the meter
print(renderer.total_joules, renderer.energy_by_domain)
```

Energy is measured live, so a saved session cannot be priced afterwards:
rendering a session that started before the renderer was created, as
`pyinstrument --load` and `--load-prev` do, raises `WattchError`. Use one
renderer per run.

## How the attribution is computed

1. `start()` starts the meter (one phase, tagged `profile`), then pyinstrument.
   `stop()` stops pyinstrument, then the meter.
2. The energy total is the meter trace's `total_joules`. It sums only
   top-level cumulative domains, so nested child zones (RAPL core and DRAM
   under package) are not counted twice. `energy_by_domain` still lists every
   cumulative domain. How the meter turns counters into joules and picks
   top-level domains is described in [Python client](./python-client.md).
3. With `E` the total and `T` the root frame's time, every frame gets
   `total_joules = E * time_s / T` and `self_joules = E * self_time_s / T`.

The module also exposes the pieces separately:
`attribute_energy(root, total_joules)`, `render_frame_tree(root, min_fraction=0.001)`
and the `FrameEnergy` dataclass, which can be used to re-render or test a raw
tree without a daemon. `pywattch.pyinstrument_renderer.JoulesRenderer` renders
a pyinstrument session with joules you pass in
(`JoulesRenderer(total_joules=..., energy_by_domain=...)`); it owns no meter.

## Limits

Read the per-function numbers as "this share of the run's time, priced at the
run's average power". The following limits follow from how the profiler works.

- **Time share is a model.** Energy is attributed by wall time on the stack,
  not by what the code did. A frame that sleeps or waits for I/O gets the same
  joules per second as a hot loop: `time.sleep(0.1)` above received 27.0% of
  the energy.
- **The measured energy is not your process's energy.** An energy domain such
  as a RAPL package covers the whole hardware domain. Other processes, other
  threads and idle power during the run are all spread over your call tree.
- **Only the calling thread is profiled.** pyinstrument samples the thread
  that started the profiler. Work done in other threads appears as the
  waiting frame in that thread (for example `join` from `threading`), not as
  the worker's functions.
- **The energy window is slightly wider than the profile.** The meter starts
  before pyinstrument and stops after it, its boundaries are quantized to
  `interval_ms`, and with periodic sampling its `stop()` waits for one fresh
  sample. An empty `with EnergyProfiler():` block still reports energy while
  its profiled time is close to zero. For short runs this overhead dominates.
- **The total follows the meter's rule.** Cumulative energy counters are
  used when the daemon has any. A daemon with only instant power falls back
  to the integrated estimates (`estimated_energy`); `energy_by_domain` is then
  empty. Measured and estimated joules are never added together. The meter
  ignores `INTERVAL_AVERAGE` sources such as `apple-powermetrics`, so a daemon
  with only those yields 0 J.
- **`to_dict()` is pyinstrument's raw tree.** It converts
  `Session.root_frame()` directly, without pyinstrument's renderer processors.
  A tight loop that calls a built-in can show many sibling entries for the
  same function. `render_text()` merges them.

To check the energy of whole runs rather than frames, see
[Energy tests](../energy-tests.md) (assertions on joules) and the
[impact estimator](./impact-estimator.md) (counterfactual estimates).

Source: [`clients/python/pywattch/profiler.py`](https://github.com/chakib-belgaid/wattch/blob/main/clients/python/pywattch/profiler.py).
