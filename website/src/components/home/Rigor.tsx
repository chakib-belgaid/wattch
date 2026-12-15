import type {ReactNode} from 'react';
import Link from '@docusaurus/Link';
import SectionHeader from './SectionHeader';
import styles from './home.module.css';

interface Principle {
  title: string;
  body: ReactNode;
  evidence: {label: string; to: string}[];
}

const principles: Principle[] = [
  {
    title: 'Raw evidence before interpretation',
    body: <>The daemon reads, timestamps, sequences and streams. Artifacts hold raw frames: no totals, no unit conversions, no baselines.</>,
    evidence: [{label: 'ADR 0001', to: '/docs/decisions/0001-protocol-first'}, {label: 'Run artifacts', to: '/docs/concepts/run-artifacts'}],
  },
  {
    title: 'Privilege separation',
    body: <>Only <code>wattch-powerd</code> holds root or <code>CAP_PERFMON</code>. Clients pass a socket mode and a kernel peer-credential check.</>,
    evidence: [{label: 'Privilege model', to: '/docs/powerd#privilege-model'}],
  },
  {
    title: 'Explicit measurement boundaries',
    body: <>Each source states its domain, parent and evidence class. Totals sum top-level domains only; estimates are never added to measurements.</>,
    evidence: [{label: 'Sources and samples', to: '/docs/concepts/sources-and-samples'}],
  },
  {
    title: 'Versioned protocols',
    body: <>Every frame carries its wire version. Version 0.4 still decodes traces written by 0.1 to 0.3.</>,
    evidence: [{label: 'Protocol v0', to: '/docs/protocol-v0'}],
  },
  {
    title: 'Reproducible experiments',
    body: <>Immutable run directories with labels and the daemon clock identity, replayed offline by <code>wattch inspect</code>.</>,
    evidence: [{label: 'CLI inspect', to: '/docs/reference/cli#wattch-inspect'}],
  },
  {
    title: 'Deterministic testing',
    body: <><code>wattch-testd</code> scenarios with truth files cover counter wraps, gaps, disappearing sources, clock drift, aliased GPU power and delayed markers.</>,
    evidence: [{label: 'Deterministic testing', to: '/docs/guides/deterministic-testing'}],
  },
  {
    title: 'Quantified instrumentation overhead',
    body: <>Milestone-only capture wakes the daemon only at markers. Observer cost is measured, budgeted and guarded, not assumed to be zero.</>,
    evidence: [{label: 'ADR 0003', to: '/docs/decisions/0003-milestone-mode-and-wrap-count'}, {label: 'ADR 0004', to: '/docs/decisions/0004-cgroup-telemetry-and-impact-estimator'}],
  },
  {
    title: 'Uncertainty and abstention',
    body: <>Impact records carry two estimates, an uncertainty and a <code>VALID</code>, <code>DEGRADED</code> or <code>INVALID</code> verdict with reasons. Unreliable windows are rejected, not silently corrected.</>,
    evidence: [{label: 'Impact estimator', to: '/docs/guides/impact-estimator'}, {label: 'perf RAPL limits', to: '/docs/powerd#perf-rapl-validation-and-limitations'}],
  },
];

type ResultStatus = 'reported' | 'pending';

interface Result {
  claim: string;
  result: ReactNode;
  conditions: ReactNode;
  status: ResultStatus;
  source: {label: string; to: string};
}

const results: Result[] = [
  {
    claim: 'Milestone-only capture, idle cost',
    result: <>−0.011 W, no measurable tax</>,
    conditions: <><code>wattch-powerd</code> 0.3.0, <code>interval_ms=0</code></>,
    status: 'reported',
    source: {label: 'ADR 0004 · Context', to: '/docs/decisions/0004-cgroup-telemetry-and-impact-estimator#context'},
  },
  {
    claim: 'Active impact-capture overhead',
    result: <>+0.262 J one-shot setup, +0.0281 W sustained (SE 0.0081 W)</>,
    conditions: <>13, 26 and 52 s runs; budget ≤ +0.070 W</>,
    status: 'reported',
    source: {label: 'ADR 0004 · Envelope', to: '/docs/decisions/0004-cgroup-telemetry-and-impact-estimator#validated-operating-envelope-v042'},
  },
  {
    claim: 'Scheduler tracing at extreme switch rates',
    result: <>+2.68–3.48 W and 13–17 % lower throughput near 1 M switches/s, hence a guard at 100,000 switches/s</>,
    conditions: <>Guard tripped 3/3 to 4/4 on pipe and thread storms; perturbation knee at 101,574 switches/s</>,
    status: 'reported',
    source: {label: 'ADR 0004', to: '/docs/decisions/0004-cgroup-telemetry-and-impact-estimator'},
  },
  {
    claim: 'Impact estimate, stationary backgrounds',
    result: <>MAE 0.235–0.315 W against independently measured baselines; drift error 4.7–22.9× lower than plain pre/post level</>,
    conditions: <>Idle and moderate backgrounds, <code>cpu_frac ≤ 0.05</code>, 15/15 within the 5 W band</>,
    status: 'reported',
    source: {label: 'ADR 0004 · Envelope', to: '/docs/decisions/0004-cgroup-telemetry-and-impact-estimator#validated-operating-envelope-v042'},
  },
  {
    claim: 'Impact estimate, heavy Turbo regimes',
    result: <>0/7 runs inside the 5 W band, so the estimator abstains: <code>DEGRADED</code> or <code>INVALID</code></>,
    conditions: <><code>cpu_frac &gt; 0.05</code>, single- and multi-core Turbo Boost</>,
    status: 'reported',
    source: {label: 'ADR 0004 · Envelope', to: '/docs/decisions/0004-cgroup-telemetry-and-impact-estimator#validated-operating-envelope-v042'},
  },
  {
    claim: 'perf RAPL against powercap',
    result: <>Not yet performed</>,
    conditions: <>Needs a physical Intel or AMD host, kernel ≥ 5.8</>,
    status: 'pending',
    source: {label: 'Live checklist', to: '/docs/powerd#live-verification-checklist-perf-vs-powercap'},
  },
  {
    claim: 'NVIDIA NVML on hardware',
    result: <>Not yet performed</>,
    conditions: <>RTX 4070-class GPU: update cadence, energy-versus-power consistency, daemon overhead</>,
    status: 'pending',
    source: {label: 'Live checklist', to: '/docs/powerd#live-verification-checklist-nvidia-nvml'},
  },
];

export default function Rigor(): ReactNode {
  return (
    <section className={`${styles.section} ${styles.sectionAlt}`} aria-labelledby="rigor">
      <div className="container">
        <SectionHeader index="06" eyebrow="Engineering rigor" id="rigor" title="Measurement you can inspect, reproduce and challenge.">
          <p>
            Energy numbers are easy to produce and hard to trust. Wattch is built so that every number
            can be traced back to raw evidence, a stated boundary and a documented decision.
          </p>
        </SectionHeader>

        <ol className={styles.principles}>
          {principles.map((principle, i) => (
            <li key={principle.title}>
              <span className={styles.principleIndex}>{String(i + 1).padStart(2, '0')}</span>
              <div>
                <h3>{principle.title}</h3>
                <p>{principle.body}</p>
                <p className={styles.evidenceLinks}>
                  {principle.evidence.map(link => (
                    <Link key={link.to} to={link.to}>
                      {link.label}
                    </Link>
                  ))}
                </p>
              </div>
            </li>
          ))}
        </ol>

        <div className={styles.validation}>
          <div className={styles.validationHead}>
            <h3>Validation record</h3>
            <p>
              <strong>Hardware context:</strong> bare-metal runs on Linux 7.0, Intel Rocket Lake
              i7-11700F (8 cores, 16 threads), HWP <code>powersave</code> /{' '}
              <code>balance_performance</code>.{' '}
              <strong>Limitations:</strong> one machine; the lab datasets are not in this repository, so
              these figures are reported, not reproducible from here; the impact estimator is alpha.
            </p>
          </div>
          <div className={styles.tableScroll}>
            <table className={styles.validationTable}>
              <thead>
                <tr>
                  <th scope="col">What was measured</th>
                  <th scope="col">Result</th>
                  <th scope="col">Conditions</th>
                  <th scope="col">Status</th>
                </tr>
              </thead>
              <tbody>
                {results.map(row => (
                  <tr key={row.claim}>
                    <th scope="row">{row.claim}</th>
                    <td data-label="Result">{row.result}</td>
                    <td data-label="Conditions">{row.conditions}</td>
                    <td data-label="Status">
                      <span className={styles.statusBadge} data-status={row.status === 'pending' ? 'pending' : 'reported'}>
                        {row.status === 'pending' ? 'Pending' : 'Reported'}
                      </span>
                      <Link to={row.source.to} className={styles.sourceLink}>
                        {row.source.label}
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </section>
  );
}
