import {useEffect, useRef, useState, type ReactNode} from 'react';
import Link from '@docusaurus/Link';
import truth from '@site/../crates/wattch-testd/tests/fixtures/truth/low_priority_dvfs.truth.json';
import scenario from '@site/../examples/scenarios/causal_low_priority_dvfs.json';
import SectionHeader from './SectionHeader';
import {useInView} from './hooks';
import styles from './home.module.css';

interface Practice {
  metric: string;
  measured: string;
  attributed: string;
  gated: string;
}

const established: Practice[] = [
  {metric: 'Correctness', measured: 'unit and integration tests', attributed: 'failing test → code path', gated: 'required checks in CI'},
  {metric: 'Execution time', measured: 'timers, benchmarks', attributed: 'CPU profilers', gated: 'latency budgets'},
  {metric: 'Memory', measured: 'RSS and heap statistics', attributed: 'allocation profilers', gated: 'memory limits'},
];

const energy = {
  metric: 'Energy',
  measured: {tool: 'wattch run', note: 'raw, replayable trace', to: '/docs/reference/cli'},
  attributed: {tool: 'EnergyProfiler', note: 'time-share estimate per frame', to: '/docs/guides/profiler'},
  gated: {tool: '@energy_test', note: 'budget_joules, non-zero exit', to: '/docs/energy-tests'},
};

// The "time is not energy" comparison comes straight from a deterministic
// scenario and the truth file its Rust tests assert against.
const tickS = scenario.tick_ns / 1e9;
const seconds = (window: {start_tick: number; end_tick: number}) => (window.end_tick - window.start_tick) * tickS;
const arms = [
  {regime: 'Dynamic frequency', run: 'normal priority', window: truth.windows.dynamic_normal, joules: truth.expected.dynamic_normal_joules},
  {regime: 'Dynamic frequency', run: 'low priority', window: truth.windows.dynamic_low_priority, joules: truth.expected.dynamic_low_priority_joules},
  {regime: 'Fixed frequency', run: 'normal priority', window: truth.windows.fixed_normal, joules: truth.expected.fixed_normal_joules},
  {regime: 'Fixed frequency', run: 'low priority', window: truth.windows.fixed_low_priority, joules: truth.expected.fixed_low_priority_joules},
].map(arm => ({...arm, seconds: seconds(arm.window)}));
const maxSeconds = Math.max(...arms.map(arm => arm.seconds));
const maxJoules = Math.max(...arms.map(arm => arm.joules));

function TimeVersusEnergy(): ReactNode {
  return (
    <figure className={styles.dvfs}>
      <table className={styles.dvfsTable}>
        <caption>
          Same work ({truth.expected.work_units_per_arm} units), four runs. Which one used less energy?
        </caption>
        <thead>
          <tr>
            <th scope="col">Run</th>
            <th scope="col">Wall time</th>
            <th scope="col">Energy</th>
          </tr>
        </thead>
        <tbody>
          {arms.map((arm, i) => {
            const pair = arms[i % 2 === 0 ? i + 1 : i - 1];
            const lessEnergy = arm.joules < pair.joules;
            return (
              <tr key={`${arm.regime}-${arm.run}`} data-first={i % 2 === 0}>
                <th scope="row">
                  <span className={styles.dvfsRegime}>{arm.regime}</span>
                  {arm.run}
                </th>
                <td>
                  <span className={styles.barTrack} aria-hidden="true">
                    <span className={styles.barTime} style={{width: `${(arm.seconds / maxSeconds) * 100}%`}} />
                  </span>
                  <span className={styles.barValue}>{arm.seconds.toFixed(0)} s</span>
                </td>
                <td>
                  <span className={styles.barTrack} aria-hidden="true">
                    <span className={styles.barEnergy} style={{width: `${(arm.joules / maxJoules) * 100}%`}} />
                  </span>
                  <span className={styles.barValue}>
                    {arm.joules.toFixed(1)} J{lessEnergy && <span className={styles.winner}> · less energy</span>}
                  </span>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <figcaption>
        The slower run wins under dynamic frequency and loses at fixed frequency: wall time alone
        predicts the wrong winner in one of the two regimes. Scripted values from the deterministic
        scenario{' '}
        <Link href="https://github.com/chakib-belgaid/wattch/blob/main/examples/scenarios/causal_low_priority_dvfs.json">
          <code>causal_low_priority_dvfs.json</code>
        </Link>
        , checked against its truth file by <code>wattch-testd</code>&apos;s tests. Not a hardware
        measurement.
      </figcaption>
    </figure>
  );
}

export default function MissingMetric(): ReactNode {
  const matrixRef = useRef<HTMLDivElement>(null);
  const visible = useInView(matrixRef, '0px 0px -15% 0px');
  // The reveal is armed only after hydration, so readers without JavaScript
  // always see the full table.
  const [armed, setArmed] = useState(false);
  useEffect(() => setArmed(true), []);

  return (
    <section className={styles.section} aria-labelledby="missing-metric">
      <div className="container">
        <SectionHeader index="01" eyebrow="The missing software metric" id="missing-metric" title="Software engineering measures everything except the joules.">
          <p>
            Every serious codebase already measures, attributes and gates correctness, execution time
            and memory. Energy is the physical cost of running that code, and it is rarely part of the
            same workflow. Wattch adds it with the same three verbs.
          </p>
        </SectionHeader>

        <div className={styles.matrix} ref={matrixRef} data-visible={visible} data-armed={armed}>
          <table>
            <caption className={styles.srOnly}>How each software metric is measured, attributed and gated</caption>
            <thead>
              <tr>
                <th scope="col">Metric</th>
                <th scope="col">Measured</th>
                <th scope="col">Attributed to code</th>
                <th scope="col">Gated in CI</th>
              </tr>
            </thead>
            <tbody>
              {established.map(row => (
                <tr key={row.metric}>
                  <th scope="row">{row.metric}</th>
                  <td>{row.measured}</td>
                  <td>{row.attributed}</td>
                  <td>{row.gated}</td>
                </tr>
              ))}
              <tr className={styles.energyRow}>
                <th scope="row">
                  {energy.metric}
                  <span className={styles.energyTag}>with Wattch</span>
                </th>
                {[energy.measured, energy.attributed, energy.gated].map(cell => (
                  <td key={cell.tool}>
                    <Link to={cell.to}>
                      <code>{cell.tool}</code>
                    </Link>
                    <span>{cell.note}</span>
                  </td>
                ))}
              </tr>
            </tbody>
          </table>
        </div>

        <div className={styles.split}>
          <div className={styles.prose}>
            <h3>Why execution time is not enough</h3>
            <p>
              Energy is power integrated over time, and power is not constant. The same seconds can cost
              very different joules:
            </p>
            <ul>
              <li>
                <strong>Frequency and sleep states.</strong> DVFS, package C-states and wakeups change the
                watts drawn, not only the duration (
                <Link to="/docs/decisions/0004-cgroup-telemetry-and-impact-estimator">ADR 0004</Link>).
              </li>
              <li>
                <strong>Accelerators and memory.</strong> GPU and DRAM energy accrue outside CPU time, in
                their own hardware domains (
                <Link to="/docs/concepts/sources-and-samples">sources and samples</Link>).
              </li>
              <li>
                <strong>Shared domains.</strong> A RAPL package counts everything running on it, so a
                measurement must state its boundary instead of claiming per-process energy (
                <Link to="/docs/guides/profiler#limits">profiler limits</Link>).
              </li>
            </ul>
          </div>
          <TimeVersusEnergy />
        </div>
      </div>
    </section>
  );
}
