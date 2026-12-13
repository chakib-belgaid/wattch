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

The profiler is a Python API. There is no command-line entry point.

## Installation

The profiler needs the `profiler` extra, which installs `pyinstrument>=4.6`:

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

`render_text(min_fraction=0.001)` returns a header and a pyinstrument-style
tree. Saved as `app.py` and run against the synthetic daemon (synthetic
values, not a real measurement), the example above prints:

```text
Energy profile: 6.2253 J over 0.484 s (attribution: time_share_estimate, not a per-function measurement)
  cpu/package/0/core/energy: 3.3155 J
  cpu/package/0/dram/energy: 0.8731 J
  cpu/package/0/energy: 6.2253 J

    6.2253 J 100.0%  <module>  (app.py:1)
    6.2253 J 100.0%    main  (app.py:19)
    3.5257 J  56.6%      compute  (app.py:12)
    1.4096 J  22.6%      parse  (app.py:5)
    1.2900 J  20.7%      sleep  (<built-in>:0)
```

The same tree drawn as an icicle, where width is attributed joules (from a
separate run of the same program, so the numbers differ slightly):

![Icicle chart: module and main span the full width; below them compute takes about half, sleep and parse about a quarter each](../assets/figures/profiler-icicle.light.svg#gh-light-mode-only)
![Icicle chart: module and main span the full width; below them compute takes about half, sleep and parse about a quarter each](../assets/figures/profiler-icicle.dark.svg#gh-dark-mode-only)

*Synthetic backend: attribution follows time share, so on synthetic counters the
widths reflect wall time only.*

The header gives the total, the profiled wall-clock time and the joules of each
domain. The total counts only top-level domains: the core and DRAM zones are
children of the package zone, so here the total equals the package zone. Each tree line gives the joules attributed to the frame and its
callees, the share of the root, the function and its `file:line`. Children are
sorted by joules; frames below `min_fraction` of the root's joules are hidden.

`to_dict()` returns the same run as plain values (tree trimmed here):

```json
{
  "total_joules": 6.22535,
  "duration_s": 0.484314028,
  "energy_by_domain": {
    "cpu/package/0/energy": 6.22535,
    "cpu/package/0/core/energy": 3.315539,
    "cpu/package/0/dram/energy": 0.873103
  },
  "attribution": "time_share_estimate",
  "root": {
    "function": "<module>",
    "location": "app.py:1",
    "time_s": 0.48390500099999656,
    "self_time_s": 0.0,
    "self_joules": 0.0,
    "total_joules": 6.225349999999999,
    "children": ["... same keys, recursively ..."]
  }
}
```

The same values are available as `ep.total_joules`, `ep.energy_by_domain` and
`ep.root` (a `FrameEnergy` tree). `ep.root` raises `WattchError` until a run
has finished. If pyinstrument recorded no samples, the root is a single
`<no samples>` node.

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
and the `FrameEnergy` dataclass, which can be used to re-render or test a tree
without a daemon.

## Limits

Read the per-function numbers as "this share of the run's time, priced at the
run's average power". The following limits follow from how the profiler works.

- **Time share is a model.** Energy is attributed by wall time on the stack,
  not by what the code did. A frame that sleeps or waits for I/O gets the same
  joules per second as a hot loop: `time.sleep(0.1)` above received 20.7% of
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
- **The tree is pyinstrument's raw tree.** The profiler converts
  `Session.root_frame()` directly, without pyinstrument's renderer processors.
  A tight loop that calls a built-in can show many sibling rows for the same
  function; raise `min_fraction` to hide them.

To check the energy of whole runs rather than frames, see
[Energy tests](../energy-tests.md) (assertions on joules) and the
[impact estimator](./impact-estimator.md) (counterfactual estimates).

Source: [`clients/python/pywattch/profiler.py`](https://github.com/chakib-belgaid/wattch/blob/main/clients/python/pywattch/profiler.py).
