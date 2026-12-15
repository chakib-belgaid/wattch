export interface LineageSource {
  label: string;
  to: string;
}

export interface LineageStep {
  year: string;
  title: string;
  objective: string;
  contribution: string;
  limitations: string;
  continuity: string;
  sources: LineageSource[];
}

export const lineage: LineageStep[] = [
  {
    year: '2019',
    title: 'pyRAPL · Measure a Python code window',
    objective:
      'Make Intel RAPL hardware energy counters accessible around a Python function or code block via a context manager or decorator.',
    contribution:
      'Chakib Belgaid co-developed pyRAPL with Arthur d’Azémar, Guillaume Fieni, and Romain Rouvoy (21 commits by Belgaid, including decorator, timing, and output changes).',
    limitations:
      'Linux and Intel RAPL only; requires process-level read permission on powercap counters; measures whole hardware domains, so concurrent processes and idle power share the window.',
    continuity:
      'Wattch preserves interval marking around code windows, but moves counter reads into a privileged daemon that records timestamped raw samples and source descriptors for offline replay.',
    sources: [
      {label: 'pyRAPL repository', to: 'https://github.com/powerapi-ng/pyRAPL'},
      {label: 'Package metadata', to: 'https://github.com/powerapi-ng/pyRAPL/blob/master/setup.cfg'},
      {label: 'Decorator and output changes', to: 'https://github.com/powerapi-ng/pyRAPL/commit/45d0c8afeb66ff7d8e0dcc80f97d298edcd9f136'},
      {label: 'Wattch architecture', to: '/docs/concepts/architecture'},
    ],
  },
  {
    year: '2019–20',
    title: 'pyJoules · Meter selected devices',
    objective:
      'Extend Python energy metering to selectable Intel RAPL and NVIDIA NVML device domains, tagged execution phases, and pluggable output handlers.',
    contribution:
      'Belgaid is lead author in CITATION.cff alongside Romain Rouvoy and Lionel Seinturier (with Arthur d’Azémar also credited in setup.cfg) and contributed documentation, optional NVML imports, and handler fixes.',
    limitations:
      'Direct in-process counter access still requires privileges; sleep-based polling introduces timing variability (noted in Raffin & Trystram, IEEE TPDS 2025); no immutable raw trace format for post-hoc re-analysis.',
    continuity:
      'PyWattch’s EnergyMeter carries forward the decorator, context manager, and tagged phase workflow over Wattch’s Unix socket protocol, keeping counter permissions inside wattch-powerd.',
    sources: [
      {label: 'pyJoules repository', to: 'https://github.com/powerapi-ng/pyJoules'},
      {label: 'Software citation', to: 'https://github.com/powerapi-ng/pyJoules/blob/master/CITATION.cff'},
      {label: 'Package credits', to: 'https://github.com/powerapi-ng/pyJoules/blob/master/setup.cfg'},
      {label: 'NVML and handler changes', to: 'https://github.com/powerapi-ng/pyJoules/commit/e64237c44b20fe29d75502999d34d4c6765c23a6'},
      {label: 'PyWattch client guide', to: '/docs/guides/python-client'},
    ],
  },
  {
    year: '2020',
    title: 'Jouleit · Wrap a Linux command',
    objective:
      'Measure Intel RAPL hardware-domain energy for any Linux command without modifying source code by reading counters before and after execution.',
    contribution:
      'Belgaid is the primary contributor (26 of 29 commits, lead author in CITATION.cff with Rouvoy and Seinturier), writing the initial executable script, dual-socket aggregation, and CSV output.',
    limitations:
      'Requires privileged access to Linux powercap files per shell invocation; coarse start/stop differences lack continuous traces, wrap metadata, and structured multi-backend descriptors.',
    continuity:
      'Wattch’s unprivileged CLI (wattch run) serves the same command-wrapping workflow while capturing a replayable raw trace with daemon-stamped run markers.',
    sources: [
      {label: 'Jouleit repository', to: 'https://github.com/powerapi-ng/jouleit'},
      {label: 'Software citation', to: 'https://github.com/powerapi-ng/jouleit/blob/master/CITATION.cff'},
      {label: 'First measurement script', to: 'https://github.com/powerapi-ng/jouleit/commit/3ea0af833b59f4d24d459e345b448f27f0adadab'},
      {label: 'Wattch CLI reference', to: '/docs/reference/cli'},
    ],
  },
  {
    year: '2021–22',
    title: 'JouleHunter · Explore Python energy hotspots',
    objective:
      'Help Python developers locate energy-intensive call paths by weighting statistical call-stack samples with energy instead of wall time.',
    contribution:
      'Co-developed by Alex Kaminetzky (53 commits) and Chakib Belgaid (38 commits, lead author in CITATION.cff and package maintainer in setup.cfg) as a fork of Joe Rickerby’s pyinstrument. Belgaid contributed profiler, CLI, Flask/Django integration, testing, and packaging.',
    limitations:
      'Maintaining a hard fork of pyinstrument’s C sampling extension (stat_profile.c) created upstream drift; required direct privilege to read a single Intel RAPL domain; attributed whole-domain energy deltas directly to sampled frames.',
    continuity:
      'Belgaid’s 2022 University of Lille thesis used JouleHunter as Django middleware to locate request hotspots before validating regions with pyJoules—directly motivating Wattch’s separated profiling and metering layers.',
    sources: [
      {label: 'JouleHunter repository', to: 'https://github.com/powerapi-ng/joulehunter'},
      {label: 'Software citation', to: 'https://github.com/powerapi-ng/joulehunter/blob/master/CITATION.cff'},
      {label: 'Energy-sampling conversion', to: 'https://github.com/powerapi-ng/joulehunter/commit/531228b75b09e12e30c8a6cfaf87b14f3ca19052'},
      {label: 'Profiler, CLI, and test changes', to: 'https://github.com/powerapi-ng/joulehunter/commit/c1b417bfa66757090ce7cd187adc1e3cafd1efe3'},
      {label: 'Django case study (thesis)', to: 'https://pepite-depot.univ-lille.fr/LIBRE/EDMADIS/2022/2022ULILB033.pdf#page=88'},
    ],
  },
  {
    year: '2026',
    title: 'Wattch · Protocol-first daemon and unprivileged clients',
    objective:
      'Separate privileged hardware telemetry acquisition from unprivileged metering, profiling, energy testing, and AI-agent reporting through a versioned trace protocol.',
    contribution:
      'Designed and built by Chakib Belgaid as a Rust daemon (wattch-powerd), deterministic test daemon (wattch-testd), CLI, MCP adapter, and unprivileged Python client (pywattch).',
    limitations:
      'Independent adoption is still at zero verified external publications as of December 15, 2026; per-frame attribution in pywattch remains an explicit time-share model rather than per-function hardware measurement.',
    continuity:
      'Unifies all four predecessor workflows behind one privilege boundary: raw evidence first, deterministic simulation via wattch-testd, and replayable traces across Intel/perf RAPL, NVIDIA NVML, and Apple Silicon backends.',
    sources: [
      {label: 'Wattch repository', to: 'https://github.com/chakib-belgaid/wattch'},
      {label: 'Protocol-first decision', to: '/docs/decisions/0001-protocol-first'},
      {label: 'Profiler guide and limits', to: '/docs/guides/profiler'},
      {label: 'EnergyProfiler source', to: 'https://github.com/chakib-belgaid/wattch/blob/main/clients/python/pywattch/profiler.py'},
    ],
  },
];

export const profilerEvolution = [
  {
    aspect: 'Relationship to pyinstrument',
    jouleHunter:
      'Maintained a full fork of pyinstrument including a modified C extension (joulehunter/low_level/stat_profile.c) that swapped time sampling for RAPL counter reads.',
    pyWattch:
      'Composes upstream pyinstrument>=4.6 as an optional dependency (pip install pywattch[profiler]) inside pywattch.profiler.EnergyProfiler—zero fork maintenance.',
  },
  {
    aspect: 'Privilege & hardware boundary',
    jouleHunter:
      'Read a single Linux Intel RAPL sysfs counter directly inside the profiled Python process, requiring elevated permissions.',
    pyWattch:
      'Runs unprivileged by pairing pyinstrument with EnergyMeter over Wattch’s local Unix socket; wattch-powerd isolates counter privileges and supports RAPL, perf RAPL, NVML, and synthetic backends.',
  },
  {
    aspect: 'Attribution honesty & domains',
    jouleHunter:
      'Weighted sampled stack frames with raw single-domain RAPL deltas.',
    pyWattch:
      'Sums only top-level cumulative domains (preventing package/core/DRAM double-counting), distributes interval joules by wall-time share, and explicitly labels every report as time_share_estimate (model-derived, not per-function hardware measurement).',
  },
];
