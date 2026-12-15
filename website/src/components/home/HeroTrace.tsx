import {useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode} from 'react';
import Link from '@docusaurus/Link';
import trace from '@site/src/data/home/hero-trace.json';
import {useInView, useReducedMotion} from './hooks';
import styles from './HeroTrace.module.css';

// The page acts as a Wattch client: it receives raw values (cumulative joule
// counters, instant watts) and derives power and energy itself. Nothing below
// is precomputed in the data file.

type Values = Record<string, number[]>;

function sourceValues(path: string): number[] {
  const source = trace.sources.find(candidate => candidate.path === path);
  if (!source) {
    throw new Error(`hero trace has no source ${path}`);
  }
  return (trace.values as Values)[String(source.id)];
}

const times = trace.timestampsNs.map(ns => (ns - trace.timestampsNs[0]) / 1e9);
const duration = times[times.length - 1];
const packageJ = sourceValues('cpu/package/0/energy');
const dramJ = sourceValues('cpu/package/0/dram/energy');
const gpuW = sourceValues('gpu/0/power');

/** Watts over each sampling interval, from cumulative counter deltas. */
function intervalPower(counter: number[]): number[] {
  return counter.slice(1).map((value, i) => (value - counter[i]) / (times[i + 1] - times[i]));
}

/** Energy since capture start, from a cumulative counter (measured). */
function counterEnergy(counter: number[]): number[] {
  return counter.map(value => value - counter[0]);
}

/** Energy since capture start, trapezoidal integration of instant power (estimated). */
function integratedEnergy(power: number[]): number[] {
  const out = [0];
  for (let i = 1; i < power.length; i += 1) {
    out.push(out[i - 1] + ((power[i] + power[i - 1]) / 2) * (times[i] - times[i - 1]));
  }
  return out;
}

const packageW = intervalPower(packageJ);
const dramW = intervalPower(dramJ);
const packageE = counterEnergy(packageJ);
const gpuE = integratedEnergy(gpuW);

const events = trace.events.map(event => ({
  ...event,
  t: (event.monotonicNs - trace.timestampsNs[0]) / 1e9,
}));
const spawn = events.find(event => event.kind === 'TARGET_SPAWN');
const exit = events.find(event => event.kind === 'TARGET_EXIT');
const milestones = events.filter(event => event.kind === 'MILESTONE');

interface Phase {
  name: string;
  start: number;
  end: number;
  inTarget: boolean;
}

const phases: Phase[] = (() => {
  const out: Phase[] = [];
  const spawnT = spawn?.t ?? 0;
  const exitT = exit?.t ?? duration;
  out.push({name: 'pre-roll', start: 0, end: spawnT, inTarget: false});
  milestones.forEach((milestone, i) => {
    const end = milestones[i + 1]?.t ?? exitT;
    out.push({name: milestone.tag ?? milestone.id, start: milestone.t, end, inTarget: true});
  });
  out.push({name: 'tail', start: exitT, end: duration, inTarget: false});
  return out.filter(phase => phase.end > phase.start);
})();

function indexAt(t: number): number {
  const clamped = Math.min(Math.max(t, 0), duration);
  let i = 0;
  while (i < times.length - 2 && times[i + 1] <= clamped) {
    i += 1;
  }
  return i;
}

function lerpAt(series: number[], t: number): number {
  const i = indexAt(t);
  const span = times[i + 1] - times[i];
  const f = span > 0 ? (Math.min(Math.max(t, 0), duration) - times[i]) / span : 0;
  return series[i] + (series[i + 1] - series[i]) * Math.min(Math.max(f, 0), 1);
}

function energyBetween(series: number[], start: number, end: number): number {
  return lerpAt(series, end) - lerpAt(series, start);
}

// Geometry (SVG user units).
const W = 720;
const LEFT = 40;
const RIGHT = 92;
const plotW = W - LEFT - RIGHT;
const lanes = {
  cpu: {top: 52, height: 88, max: 30, ticks: [0, 15, 30]},
  gpu: {top: 168, height: 88, max: 200, ticks: [0, 100, 200]},
  energy: {top: 284, height: 88, max: 500, ticks: [0, 250, 500]},
};
const H = 404;
type Lane = (typeof lanes)[keyof typeof lanes];

const x = (t: number) => LEFT + (t / duration) * plotW;
const y = (lane: Lane, value: number) => lane.top + lane.height - (value / lane.max) * lane.height;

function stepPath(lane: Lane, perInterval: number[]): string {
  return perInterval
    .map((value, i) => `${i === 0 ? 'M' : 'L'}${x(times[i]).toFixed(1)},${y(lane, value).toFixed(1)}H${x(times[i + 1]).toFixed(1)}`)
    .join('');
}

function linePath(lane: Lane, series: number[]): string {
  return series.map((value, i) => `${i === 0 ? 'M' : 'L'}${x(times[i]).toFixed(1)},${y(lane, value).toFixed(1)}`).join('');
}

const paths = {
  packageW: stepPath(lanes.cpu, packageW),
  dramW: stepPath(lanes.cpu, dramW),
  gpuW: linePath(lanes.gpu, gpuW),
  packageE: linePath(lanes.energy, packageE),
  gpuE: linePath(lanes.energy, gpuE),
};

const LOOP_HOLD_S = 2.2;
const fmt = (value: number, digits = 1) => value.toFixed(digits);

function Series(): ReactNode {
  return (
    <>
      <path d={paths.dramW} className={styles.series3} />
      <path d={paths.packageW} className={styles.series1} />
      <path d={paths.gpuW} className={styles.series2} />
      <path d={paths.packageE} className={styles.series1} />
      <path d={paths.gpuE} className={`${styles.series2} ${styles.estimated}`} />
    </>
  );
}

export default function HeroTrace(): ReactNode {
  const reducedMotion = useReducedMotion();
  const rootRef = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const inView = useInView(rootRef);
  const [t, setT] = useState(duration);
  const [playing, setPlaying] = useState(false);
  const [scrubbing, setScrubbing] = useState(false);
  const userPaused = useRef(false);
  const clipId = useId().replace(/:/g, '');
  const scrubId = useId();

  // Autoplay once motion is allowed; reduced motion shows the whole trace.
  useEffect(() => {
    if (reducedMotion) {
      setPlaying(false);
      setT(duration);
    } else if (!userPaused.current) {
      setT(0);
      setPlaying(true);
    }
  }, [reducedMotion]);

  useEffect(() => {
    if (!playing || scrubbing || !inView) {
      return undefined;
    }
    let frame = 0;
    let last = performance.now();
    let hold = 0;
    const tick = (now: number) => {
      const dt = Math.min((now - last) / 1000, 0.1);
      last = now;
      setT(current => {
        if (current >= duration) {
          hold += dt;
          if (hold >= LOOP_HOLD_S) {
            hold = 0;
            return 0;
          }
          return duration;
        }
        return Math.min(current + dt, duration);
      });
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing, scrubbing, inView]);

  const timeFromPointer = useCallback((clientX: number) => {
    const svg = svgRef.current;
    if (!svg) {
      return null;
    }
    const box = svg.getBoundingClientRect();
    const userX = ((clientX - box.left) / box.width) * W;
    return Math.min(Math.max(((userX - LEFT) / plotW) * duration, 0), duration);
  }, []);

  const readout = useMemo(() => {
    const i = Math.min(indexAt(t), packageW.length - 1);
    return {
      packageW: packageW[i],
      gpuW: lerpAt(gpuW, t),
      packageE: lerpAt(packageE, t),
      gpuE: lerpAt(gpuE, t),
      phase: phases.find(phase => t >= phase.start && t <= phase.end)?.name ?? '',
    };
  }, [t]);

  const playheadX = x(t);

  function togglePlay() {
    if (playing) {
      userPaused.current = true;
      setPlaying(false);
    } else {
      userPaused.current = false;
      if (t >= duration) {
        setT(0);
      }
      setPlaying(true);
    }
  }

  return (
    <figure className={styles.trace} ref={rootRef} aria-labelledby={`${scrubId}-caption`}>
      <div className={styles.titlebar}>
        <span className={styles.runId}>
          <span className={styles.dot} aria-hidden="true" data-live={playing && !scrubbing} />
          {trace.scenarioId}
        </span>
        <span className={styles.meta}>
          {trace.generator} · sampling_mode=SYNTHETIC
        </span>
      </div>

      <dl className={styles.readout} aria-label="Values at the playhead">
        <div>
          <dt>t</dt>
          <dd>{fmt(t, 2)} s</dd>
        </div>
        <div>
          <dt>phase</dt>
          <dd>{readout.phase}</dd>
        </div>
        <div>
          <dt><span className={styles.key1} aria-hidden="true" />cpu.pkg</dt>
          <dd>{fmt(readout.packageW)} W</dd>
        </div>
        <div>
          <dt><span className={styles.key2} aria-hidden="true" />gpu.0</dt>
          <dd>{fmt(readout.gpuW)} W</dd>
        </div>
        <div>
          <dt>E pkg <small>measured</small></dt>
          <dd>{fmt(readout.packageE)} J</dd>
        </div>
        <div>
          <dt>E gpu <small>estimated</small></dt>
          <dd>{fmt(readout.gpuE)} J</dd>
        </div>
      </dl>

      <svg
        ref={svgRef}
        className={styles.chart}
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={`Illustrative energy trace over ${fmt(duration)} seconds: a workload is spawned at ${fmt(spawn?.t ?? 0)} s, runs load_model, prefill and decode phases, and exits at ${fmt(exit?.t ?? duration)} s. CPU package power peaks near 24 W during load_model; GPU power peaks near 180 W during prefill. Accumulated energy: ${fmt(packageE[packageE.length - 1])} J measured on the CPU package, ${fmt(gpuE[gpuE.length - 1])} J estimated on the GPU. A phase table follows the chart.`}
        onPointerMove={event => {
          const next = timeFromPointer(event.clientX);
          if (next !== null) {
            setScrubbing(true);
            setT(next);
          }
        }}
        onPointerLeave={() => setScrubbing(false)}>
        <defs>
          <clipPath id={`past-${clipId}`}>
            <rect x={0} y={0} width={playheadX} height={H} />
          </clipPath>
        </defs>

        {phases.map((phase, i) => (
          <g key={phase.name}>
            <rect
              x={x(phase.start)}
              y={36}
              width={x(phase.end) - x(phase.start)}
              height={lanes.energy.top + lanes.energy.height - 36}
              className={phase.inTarget ? (i % 2 ? styles.bandA : styles.bandB) : styles.bandIdle}
            />
            <text
              x={(x(phase.start) + x(phase.end)) / 2}
              y={30}
              textAnchor="middle"
              className={phase.inTarget ? styles.phaseLabel : styles.phaseLabelMuted}>
              {phase.name}
            </text>
          </g>
        ))}

        {[spawn, exit].filter(Boolean).map(event => (
          <g key={event!.id}>
            <line x1={x(event!.t)} x2={x(event!.t)} y1={14} y2={lanes.energy.top + lanes.energy.height} className={styles.eventLine} />
            <text x={x(event!.t) + 4} y={12} className={styles.eventLabel}>
              {event!.kind}
            </text>
          </g>
        ))}
        {milestones.slice(1).map(event => (
          <line key={event.id} x1={x(event.t)} x2={x(event.t)} y1={36} y2={lanes.energy.top + lanes.energy.height} className={styles.milestoneLine} />
        ))}

        {(Object.entries(lanes) as [keyof typeof lanes, Lane][]).map(([key, lane]) => (
          <g key={key}>
            {lane.ticks.map(tickValue => (
              <g key={tickValue}>
                <line x1={LEFT} x2={W - RIGHT} y1={y(lane, tickValue)} y2={y(lane, tickValue)} className={tickValue === 0 ? styles.axis : styles.grid} />
                <text x={LEFT - 6} y={y(lane, tickValue) + 3.5} textAnchor="end" className={styles.tick}>
                  {tickValue}
                </text>
              </g>
            ))}
          </g>
        ))}
        <text x={LEFT} y={lanes.cpu.top - 4} className={styles.laneTitle}>CPU power · W · from counter deltas</text>
        <text x={LEFT} y={lanes.gpu.top - 4} className={styles.laneTitle}>GPU power · W · instant readings</text>
        <text x={LEFT} y={lanes.energy.top - 4} className={styles.laneTitle}>Energy since capture start · J</text>

        {[0, 1, 2, 3, 4, 5, 6].filter(second => second <= duration).map(second => (
          <text key={second} x={x(second)} y={H - 14} textAnchor="middle" className={styles.tick}>
            {second}s
          </text>
        ))}

        <g className={styles.ghost}>
          <Series />
        </g>
        <g clipPath={`url(#past-${clipId})`}>
          <Series />
        </g>

        <text x={W - RIGHT + 8} y={y(lanes.cpu, packageW[packageW.length - 1]) - 6} className={styles.endLabel}>cpu.pkg</text>
        <text x={W - RIGHT + 8} y={y(lanes.cpu, dramW[dramW.length - 1]) + 10} className={styles.endLabel}>dram (child)</text>
        <text x={W - RIGHT + 8} y={y(lanes.gpu, gpuW[gpuW.length - 1]) + 4} className={styles.endLabel}>gpu.0</text>
        <text x={W - RIGHT + 8} y={y(lanes.energy, gpuE[gpuE.length - 1]) + 4} className={styles.endLabel}>gpu · est.</text>
        <text x={W - RIGHT + 8} y={y(lanes.energy, packageE[packageE.length - 1]) + 4} className={styles.endLabel}>pkg · meas.</text>

        <line x1={playheadX} x2={playheadX} y1={36} y2={lanes.energy.top + lanes.energy.height} className={styles.playhead} />
        <circle cx={playheadX} cy={y(lanes.cpu, readout.packageW)} r={3.5} className={styles.marker1} />
        <circle cx={playheadX} cy={y(lanes.gpu, readout.gpuW)} r={3.5} className={styles.marker2} />
        <circle cx={playheadX} cy={y(lanes.energy, readout.packageE)} r={3.5} className={styles.marker1} />
        <circle cx={playheadX} cy={y(lanes.energy, readout.gpuE)} r={3.5} className={styles.marker2} />
      </svg>

      <div className={styles.controls}>
        <button type="button" className={styles.play} onClick={togglePlay} aria-pressed={playing}>
          {playing ? 'Pause' : t >= duration ? 'Replay' : 'Play'}
        </button>
        <label htmlFor={scrubId} className={styles.srOnly}>
          Trace time in seconds
        </label>
        <input
          id={scrubId}
          type="range"
          min={0}
          max={duration}
          step={trace.tickNs / 1e9}
          value={t}
          className={styles.scrubber}
          onChange={event => {
            userPaused.current = true;
            setPlaying(false);
            setT(Number(event.target.value));
          }}
        />
      </div>

      <details className={styles.table}>
        <summary>Phase table</summary>
        <table>
          <caption className={styles.srOnly}>Energy per phase, derived on this page from the raw trace</caption>
          <thead>
            <tr>
              <th scope="col">Phase</th>
              <th scope="col">Duration</th>
              <th scope="col">CPU package (measured)</th>
              <th scope="col">DRAM, inside package</th>
              <th scope="col">GPU (estimated)</th>
            </tr>
          </thead>
          <tbody>
            {phases.map(phase => (
              <tr key={phase.name}>
                <th scope="row">{phase.name}</th>
                <td>{fmt(phase.end - phase.start)} s</td>
                <td>{fmt(energyBetween(packageE, phase.start, phase.end))} J</td>
                <td>{fmt(energyBetween(counterEnergy(dramJ), phase.start, phase.end))} J</td>
                <td>{fmt(energyBetween(gpuE, phase.start, phase.end))} J</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p>
          Measured counter energy and integrated power estimates are reported side by side and never
          summed, as <code>pywattch</code> does unless sources declare a shared disjoint group.
        </p>
      </details>

      <figcaption id={`${scrubId}-caption`} className={styles.caption}>
        <strong>Illustrative trace, not a hardware measurement.</strong> The values are scripted in a
        deterministic <code>wattch-testd</code> scenario and emitted by the daemon&apos;s dry run;
        watts and joules are derived on this page from raw counter deltas, as a Wattch client
        would.{' '}
        <Link href="https://github.com/chakib-belgaid/wattch/tree/main/website/home-data">
          Scenario and generator
        </Link>
      </figcaption>
    </figure>
  );
}
