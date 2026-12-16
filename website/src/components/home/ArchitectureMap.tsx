import {useState, type ReactNode} from 'react';
import Link from '@docusaurus/Link';
import SectionHeader from './SectionHeader';
import styles from './home.module.css';

type Status = 'implemented' | 'pending' | 'alpha';

interface ArchNode {
  id: string;
  label: string;
  code?: string;
  column: 'sources' | 'privileged' | 'spine' | 'clients' | 'results';
  runsAs: string;
  status: Status;
  statusNote?: string;
  detail: ReactNode;
  to: string;
  links: string[];
}

const statusLabel: Record<Status, string> = {
  implemented: 'Implemented',
  pending: 'Implemented · live validation pending',
  alpha: 'Alpha',
};

const nodes: ArchNode[] = [
  {
    id: 'rapl', label: 'Linux RAPL', code: 'linux-rapl', column: 'sources', runsAs: 'read by root', status: 'implemented',
    detail: <>Intel and AMD powercap energy counters for package, core, DRAM and platform domains: cumulative microjoules with their wrap range and parent domain.</>,
    to: '/docs/powerd', links: ['powerd'],
  },
  {
    id: 'perf', label: 'Linux perf RAPL', code: 'linux-perf-rapl', column: 'sources', runsAs: 'CAP_PERFMON', status: 'pending',
    statusNote: 'The perf-versus-powercap live gate has not been run yet; powercap stays first in auto mode.',
    detail: <>The kernel <code>power</code> PMU, stored as exact 2<sup>-32</sup> J fixed-point counts with in-kernel wrap accumulation.</>,
    to: '/docs/decisions/0002-perf-rapl-and-fixed-point-unit', links: ['powerd'],
  },
  {
    id: 'nvml', label: 'NVIDIA NVML', code: 'nvidia-nvml', column: 'sources', runsAs: 'driver access', status: 'pending',
    statusNote: 'Physical RTX 4070 validation is pending (ADR 0005). Trait-injected tests do not prove sensor accuracy.',
    detail: <>Per-GPU cumulative energy (mJ), board power (mW), clocks, temperature, utilization and VRAM, loaded at runtime so CPU-only hosts still start.</>,
    to: '/docs/decisions/0005-nvidia-nvml-backend', links: ['powerd'],
  },
  {
    id: 'apple', label: 'Apple powermetrics', code: 'apple-powermetrics', column: 'sources', runsAs: 'root', status: 'implemented',
    detail: <>CPU, GPU and ANE power on Apple silicon. Values derived by Apple&apos;s tool are labelled <code>TOOL_DERIVED_ESTIMATE</code>, not hardware counters.</>,
    to: '/docs/powerd', links: ['powerd'],
  },
  {
    id: 'os', label: 'OS telemetry', code: 'linux-os', column: 'sources', runsAs: 'read by the daemon', status: 'implemented',
    detail: <>CPU time, C-state residency and entries, context switches, interrupts, run queue and per-cgroup runtime, as raw cumulative counters and gauges.</>,
    to: '/docs/decisions/0004-cgroup-telemetry-and-impact-estimator', links: ['powerd'],
  },
  {
    id: 'powerd', label: 'Wattch power daemon', code: 'wattch-powerd', column: 'privileged', runsAs: 'root or CAP_PERFMON', status: 'implemented',
    detail: <>Lists and describes sources, reads raw values, timestamps, sequences, batches and streams them. It never aggregates, subtracts baselines or scores impact. Access is a <code>0660</code> socket plus a kernel peer-credential check.</>,
    to: '/docs/powerd', links: ['rapl', 'perf', 'nvml', 'apple', 'os', 'protocol'],
  },
  {
    id: 'testd', label: 'Deterministic daemon', code: 'wattch-testd', column: 'privileged', runsAs: 'unprivileged', status: 'implemented',
    detail: <>Serves scripted scenarios through the same server runtime and protocol: nested RAPL domains, counter wraps, gaps, disappearing sources, clock drift. Clients are tested without hardware.</>,
    to: '/docs/guides/deterministic-testing', links: ['protocol'],
  },
  {
    id: 'protocol', label: 'Versioned protocol', code: 'v0.4 · WCH0 frames', column: 'spine', runsAs: 'local Unix socket', status: 'implemented',
    detail: <>Binary-framed messages with explicit wire versions. Hot-path samples carry only <code>source_id</code>, <code>sequence_no</code>, <code>monotonic_ns</code> and a raw value; meaning lives in source descriptors. Older v0.1–v0.3 traces still decode.</>,
    to: '/docs/protocol-v0', links: ['powerd', 'testd', 'cli', 'pywattch', 'clients', 'mcp', 'traces'],
  },
  {
    id: 'traces', label: 'Raw, replayable traces', code: 'runs/<run-id>/', column: 'spine', runsAs: 'written by clients', status: 'implemented',
    detail: <><code>manifest.json</code>, <code>sources.json</code>, <code>raw.trace.wch</code> and <code>events.trace.wch</code>: raw frames exactly as received, no totals and no unit conversions. Offline replay is the authoritative path.</>,
    to: '/docs/concepts/run-artifacts', links: ['protocol', 'cli', 'mcp'],
  },
  {
    id: 'cli', label: 'CLI', code: 'wattch', column: 'clients', runsAs: 'your user', status: 'implemented',
    detail: <><code>sources</code>, <code>capture</code>, <code>run</code>, <code>inspect</code> and <code>validate</code>: record artifacts, wrap commands with lifecycle events, replay and check them offline.</>,
    to: '/docs/reference/cli', links: ['protocol', 'traces', 'mcp'],
  },
  {
    id: 'pywattch', label: 'Python client', code: 'pywattch', column: 'clients', runsAs: 'your user', status: 'implemented',
    detail: <>Protocol client and a pyJoules-style <code>EnergyMeter</code>, decorator and context manager. Computes joules client-side and never double-counts nested domains.</>,
    to: '/docs/guides/python-client', links: ['protocol', 'profiler', 'energytests', 'impact', 'record'],
  },
  {
    id: 'clients', label: 'Java, JavaScript, Go', code: 'wattch-client', column: 'clients', runsAs: 'your user', status: 'implemented',
    detail: <>Ports of the pywattch core with no runtime dependencies: protocol client, meter, handlers and helpers that measure a function or block.</>,
    to: '/docs/guides/other-clients', links: ['protocol'],
  },
  {
    id: 'impact', label: 'Impact estimator', code: 'wattch-impact', column: 'clients', runsAs: 'your user', status: 'alpha',
    statusNote: 'No validation results in this repository; every record carries a validity verdict and reasons.',
    detail: <>Counterfactual whole-package impact of one command, with two estimates, uncertainty and explicit abstention.</>,
    to: '/docs/guides/impact-estimator', links: ['pywattch', 'vscode'],
  },
  {
    id: 'record', label: 'Energy record', code: 'EnergyRecord', column: 'results', runsAs: 'your user', status: 'implemented',
    statusNote: 'Produced by the Python meter. The impact estimator and the Java, JavaScript and Go clients do not emit it yet.',
    detail: <>One result as versioned JSON: joules for one boundary, measured or estimated, its uncertainty and validity verdict, and every conversion made from it. A CPU package and a GPU give two records, and nothing sums them.</>,
    to: '/docs/decisions/0006-energy-record-and-optional-stages', links: ['pywattch', 'convert'],
  },
  {
    id: 'convert', label: 'Converters', code: 'wattch-convert', column: 'results', runsAs: 'your user', status: 'implemented',
    statusNote: 'Optional. The Electricity Maps plugin is tested against recorded responses only, not the live API.',
    detail: <>Turn a record into kWh or a carbon estimate after the run. Each conversion lists its factors, sources, licences and what the number does not claim, and it cannot change the value or the verdict it converts.</>,
    to: '/docs/guides/converting-energy', links: ['record'],
  },
  {
    id: 'profiler', label: 'Energy profiler', code: 'EnergyRenderer', column: 'results', runsAs: 'your user', status: 'implemented',
    detail: <>pyinstrument plus an <code>EnergyMeter</code> over the same interval. Its command line and the <code>EnergyProfiler</code> API print the same call tree in joules, spread by time share and labelled as an estimate.</>,
    to: '/docs/guides/profiler', links: ['pywattch'],
  },
  {
    id: 'energytests', label: 'Energy regression tests', code: '@energy_test', column: 'results', runsAs: 'your user', status: 'implemented',
    detail: <>Joule budgets, repeats and median selection, a JSON report and a non-zero exit code for CI.</>,
    to: '/docs/energy-tests', links: ['pywattch', 'vscode'],
  },
  {
    id: 'vscode', label: 'VS Code integration', code: 'Wattch Energy & Impact', column: 'results', runsAs: 'your user', status: 'implemented',
    detail: <>Discovers and runs energy tests and impact commands through the Python client and renders their JSON reports.</>,
    to: '/docs/guides/vscode-extension', links: ['energytests', 'impact'],
  },
  {
    id: 'mcp', label: 'MCP server', code: 'wattch-mcp', column: 'results', runsAs: 'your user', status: 'implemented',
    detail: <>A narrow stdio adapter for coding agents: list sources, start and stop captures, inspect and validate artifacts. It never accepts a command to execute.</>,
    to: '/docs/mcp', links: ['protocol', 'traces', 'cli'],
  },
];

const byId = new Map(nodes.map(node => [node.id, node]));

// Links are declared on either end; a connection exists if either side names it.
function connectionsOf(id: string): ArchNode[] {
  const own = new Set(byId.get(id)?.links ?? []);
  return nodes.filter(node => node.id !== id && (own.has(node.id) || node.links.includes(id)));
}

const columns: {key: ArchNode['column']; title: string; note: string}[] = [
  {key: 'sources', title: 'Measurement sources', note: 'hardware and kernel interfaces'},
  {key: 'privileged', title: 'Acquisition', note: 'one small daemon holds the privilege'},
  {key: 'spine', title: 'Protocol and evidence', note: 'the stable boundary'},
  {key: 'clients', title: 'Clients', note: 'read samples over the protocol'},
  {key: 'results', title: 'Results and tools', note: 'records, conversions, editors, agents'},
];

export default function ArchitectureMap(): ReactNode {
  const [selected, setSelected] = useState('powerd');
  const current = byId.get(selected)!;
  const connections = connectionsOf(selected);

  return (
    <section className={styles.section} aria-labelledby="architecture">
      <div className="container">
        <SectionHeader index="03" eyebrow="One infrastructure, multiple workflows" id="architecture" title="Acquire once, with privilege. Interpret anywhere, without it.">
          <p>
            Reading energy counters needs elevated privileges because fine-grained readings are a
            documented side channel (PLATYPUS, CVE-2020-8694). Wattch confines that privilege to one
            daemon that only acquires raw evidence. Everything that interprets it runs as your user.
            Select a component to see what it does and what it connects to.
          </p>
        </SectionHeader>

        <div className={styles.arch}>
          <div className={styles.archZones} aria-hidden="true">
            <span className={styles.zonePrivileged}>privileged · root or CAP_PERFMON</span>
            <span className={styles.zoneUnprivileged}>unprivileged · your user</span>
          </div>
          <div className={styles.archGrid}>
            {columns.map(column => (
              <div key={column.key} className={styles.archColumn} data-column={column.key}>
                <h3 className={styles.archColumnTitle}>
                  {column.title}
                  <span>{column.note}</span>
                </h3>
                <ul role="list">
                  {nodes
                    .filter(node => node.column === column.key)
                    .map(node => (
                      <li key={node.id}>
                        <button
                          type="button"
                          className={styles.archNode}
                          data-selected={selected === node.id}
                          data-unprivileged={node.id === 'testd'}
                          aria-pressed={selected === node.id}
                          onClick={() => setSelected(node.id)}>
                          <span className={styles.archLabel}>{node.label}</span>
                          {node.code && <code>{node.code}</code>}
                          {node.status !== 'implemented' && (
                            <span className={styles.archFlag} data-status={node.status}>
                              {node.status === 'alpha' ? 'alpha' : 'validation pending'}
                            </span>
                          )}
                        </button>
                      </li>
                    ))}
                </ul>
              </div>
            ))}
            <div className={styles.boundary} aria-hidden="true">
              <span>privilege boundary · Unix socket + peer credentials</span>
            </div>
          </div>

          <div className={styles.archDetail} aria-live="polite">
            <p className={styles.archDetailHead}>
              <strong>{current.label}</strong>
              {current.code && <code>{current.code}</code>}
            </p>
            <p>{current.detail}</p>
            <dl className={styles.archFacts}>
              <div>
                <dt>Runs as</dt>
                <dd>{current.runsAs}</dd>
              </div>
              <div>
                <dt>Status</dt>
                <dd>
                  <span className={styles.statusBadge} data-status={current.status}>
                    {statusLabel[current.status]}
                  </span>
                </dd>
              </div>
              <div className={styles.archConnections}>
                <dt>Connects to</dt>
                <dd>
                  {connections.map(node => (
                    <button key={node.id} type="button" onClick={() => setSelected(node.id)}>
                      {node.label}
                    </button>
                  ))}
                </dd>
              </div>
            </dl>
            {current.statusNote && <p className={styles.archNote}>{current.statusNote}</p>}
            <Link to={current.to}>Read the documentation →</Link>
          </div>
        </div>

        <p className={styles.archFootnote}>
          Not built yet, by design kept outside the daemon: GPU and NPU backends beyond NVIDIA, PowerAPI
          and HWPC Sensor adapters, an impact-estimator daemon, one shared meter for every client, HTML
          reports and cluster coordination.
          See <Link to="/docs/intro#what-wattch-is-not-yet">what Wattch is not (yet)</Link>.
        </p>
      </div>
    </section>
  );
}
