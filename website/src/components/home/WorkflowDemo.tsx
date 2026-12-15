import {useId, useRef, useState, type KeyboardEvent, type ReactNode} from 'react';
import Link from '@docusaurus/Link';
import CodeBlock from '@theme/CodeBlock';
import ThemedImage from '@theme/ThemedImage';
import run from '@site/src/data/home/measure-run.json';
import profileRun from '@site/src/data/home/profile-pyinstrument.json';
import SectionHeader from './SectionHeader';
import Terminal from './Terminal';
import styles from './home.module.css';

// Every command and output below was run on 2026-12-15 against
// `wattch-powerd 0.5.3 --backend synthetic` (Linux, no privileges) and pasted
// verbatim. Synthetic counters advance by a seeded random step per read, so
// the energy values follow wall time and do not respond to the workload.

const RECORDED = 'Recorded with wattch 0.5.3 against wattch-powerd --backend synthetic.';

const measureCommands = `wattch-powerd --backend synthetic &   # real counters: sudo wattch-powerd --backend linux-rapl
wattch run --run-id sha-r01 --interval-ms 20 --label variant=baseline -- python3 bench.py
wattch inspect --run runs/sha-r01`;

const measureOutput = `captured 46 batches / 184 samples into /home/me/project/runs/sha-r01 (command exit 0)

run: sha-r01 (node local-node)
batches: 46  samples: 184  event_batches: 3  events: 3
command: COMPLETE  exit_code: 0  signal: none
id   samples    first_seq    last_seq     gaps     span_ms
1    46         0            45           0        907.5
2    46         0            45           0        907.5
3    46         0            45           0        907.5
4    46         0            45           0        907.5`;

const profileCommands = `pip install "pywattch[profiler]"
pyinstrument -r pywattch.pyinstrument_renderer.EnergyRenderer app.py`;

// Plain Python: no Wattch import. The renderer brings the energy meter.
const profileCode = `import time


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


main()`;

// EnergyProfiler.render_text() goes through the same pyinstrument renderer
// as the command line (JoulesRenderer), so the Python API prints the same tree.
const profileApiCode = `from pywattch import EnergyProfiler

with EnergyProfiler() as ep:
    main()

print(ep.render_text())  # the same pyinstrument tree, in joules
report = ep.to_dict()    # every frame, unfiltered, for scripts`;

const testCode = `from pywattch.energytest import energy_test

CORPUS = "make energy a first-class software metric " * 50_000

@energy_test(budget_joules=1.0, repeat=3)
def tokenize_split():
    for _ in range(3):
        CORPUS.split()

@energy_test(budget_joules=1.0, repeat=3)
def tokenize_regex():
    import re
    for _ in range(3):
        re.findall(r"\\w+", CORPUS)`;

const testOutput = `$ python -m pywattch.energytest run --root tests
OVER_BUDGET  energy_test_tokenize.py::tokenize_regex  1.648014 J  128.9 ms
    median energy 1.648014 J exceeds budget 1.000000 J
PASS         energy_test_tokenize.py::tokenize_split  0.414181 J  34.4 ms

2 tests: 1 passed, 0 failed, 0 error, 1 over budget
$ echo $?
1`;

function MeasureChart(): ReactNode {
  const [hover, setHover] = useState<number | null>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const t0 = run.samples[0][0];
  const points = run.samples.slice(1).map(([ns, value], i) => {
    const [prevNs, prevValue] = run.samples[i];
    // MICROJOULE counter delta over the interval, in watts.
    return {start: (prevNs - t0) / 1e9, end: (ns - t0) / 1e9, watts: (value - prevValue) / 1e6 / ((ns - prevNs) / 1e9)};
  });
  const end = points[points.length - 1].end;
  const maxW = Math.ceil(Math.max(...points.map(point => point.watts)) / 5) * 5;
  const W = 520;
  const H = 150;
  const L = 34;
  const R = 12;
  const T = 22;
  const B = 24;
  const x = (s: number) => L + (s / end) * (W - L - R);
  const y = (w: number) => T + (H - T - B) - (w / maxW) * (H - T - B);
  const path = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${x(p.start).toFixed(1)},${y(p.watts).toFixed(1)}H${x(p.end).toFixed(1)}`).join('');
  const events = run.events.map(event => ({...event, t: (event.monotonicNs - t0) / 1e9}));
  const active = hover === null ? null : points[hover];

  return (
    <figure className={styles.miniChart}>
      <svg
        ref={svgRef}
        viewBox={`0 0 ${W} ${H}`}
        role="img"
        aria-label={`CPU package power derived from ${run.samples.length} raw counter samples of run ${run.runId}, between ${Math.min(...points.map(p => p.watts)).toFixed(1)} and ${Math.max(...points.map(p => p.watts)).toFixed(1)} watts, with TARGET_SPAWN, TARGET_EXEC and TARGET_EXIT markers.`}
        onPointerMove={event => {
          const box = svgRef.current?.getBoundingClientRect();
          if (!box) return;
          const s = ((((event.clientX - box.left) / box.width) * W - L) / (W - L - R)) * end;
          const index = points.findIndex(p => s >= p.start && s < p.end);
          setHover(index >= 0 ? index : null);
        }}
        onPointerLeave={() => setHover(null)}>
        {[0, maxW / 2, maxW].map(w => (
          <g key={w}>
            <line x1={L} x2={W - R} y1={y(w)} y2={y(w)} className={w === 0 ? styles.chartAxis : styles.chartGrid} />
            <text x={L - 5} y={y(w) + 3.5} textAnchor="end" className={styles.chartTick}>{w}</text>
          </g>
        ))}
        <text x={L} y={12} className={styles.chartTick}>W · {run.source.path} · from counter deltas</text>
        {events.map((event, i) => (
          <g key={event.id}>
            <line x1={x(event.t)} x2={x(event.t)} y1={T} y2={H - B} className={styles.chartEvent} />
            <text x={x(event.t) + (i === 1 ? 4 : -4)} y={H - 8} textAnchor={i === 1 ? 'start' : 'end'} className={styles.chartEventLabel}>
              {event.kind.replace('TARGET_', '')}
            </text>
          </g>
        ))}
        <path d={path} className={styles.chartLine} />
        {active && (
          <g>
            <line x1={x((active.start + active.end) / 2)} x2={x((active.start + active.end) / 2)} y1={T} y2={H - B} className={styles.chartCrosshair} />
            <text x={W - R} y={12} textAnchor="end" className={styles.chartReadout}>
              {active.start.toFixed(2)}–{active.end.toFixed(2)} s · {active.watts.toFixed(1)} W
            </text>
          </g>
        )}
      </svg>
      <figcaption>
        Plotted on this page from <code>runs/{run.runId}/raw.trace.wch</code>: watts derived
        client-side from microjoule counter deltas. Synthetic backend: the shape is realistic, the
        values do not respond to the workload.
      </figcaption>
    </figure>
  );
}

interface Workflow {
  key: string;
  label: string;
  verb: string;
  summary: ReactNode;
  input: ReactNode;
  output: ReactNode;
  visual?: ReactNode;
  reading: ReactNode[];
  docs: {label: string; to: string}[];
}

const workflows: Workflow[] = [
  {
    key: 'measure',
    label: 'Measure',
    verb: 'Run any program and keep its raw energy trace.',
    summary: (
      <>
        <code>wattch run</code> wraps an arbitrary command, brackets it with daemon-stamped events
        and writes an immutable run artifact. <code>wattch inspect</code> replays it offline.
      </>
    ),
    input: <CodeBlock language="bash" title="shell">{measureCommands}</CodeBlock>,
    output: <CodeBlock language="text" title="output">{measureOutput}</CodeBlock>,
    visual: <MeasureChart />,
    reading: [
      <><strong>184 samples, 4 sources.</strong> Each sample carries only a source id, sequence number, timestamp and raw value; units and hierarchy live in <code>sources.json</code>.</>,
      <><strong>3 events.</strong> <code>TARGET_SPAWN</code>, <code>TARGET_EXEC</code> and <code>TARGET_EXIT</code> bracket the command on the daemon&apos;s clock.</>,
      <><strong>gaps 0.</strong> Sequence numbers never skipped. The CLI reports evidence and integrity; joules are computed by clients.</>,
    ],
    docs: [
      {label: 'CLI reference', to: '/docs/reference/cli'},
      {label: 'Run artifacts', to: '/docs/concepts/run-artifacts'},
    ],
  },
  {
    key: 'profile',
    label: 'Profile',
    verb: 'Associate measured energy with the code that ran.',
    summary: (
      <>
        pyinstrument&apos;s own command line with a Wattch renderer: your program runs unchanged,
        an <code>EnergyMeter</code> covers the same interval, and the call tree is printed in joules
        instead of seconds. From Python, <code>EnergyProfiler</code> prints the same tree.
      </>
    ),
    input: (
      <>
        <CodeBlock language="bash" title="shell">{profileCommands}</CodeBlock>
        <CodeBlock language="python" title="app.py (no Wattch import)">{profileCode}</CodeBlock>
        <CodeBlock language="python" title="or from Python: the same tree">{profileApiCode}</CodeBlock>
      </>
    ),
    output: (
      <Terminal
        title={<>output · pyinstrument {profileRun.pyinstrument}, pywattch {profileRun.pywattch}</>}
        ansi={profileRun.output}
      />
    ),
    reading: [
      <><strong>4.1915 J total.</strong> Only top-level domains are summed: core and DRAM are children of the package, so they are listed but not double-counted.</>,
      <><strong>time_share_estimate.</strong> Each frame gets the measured total times its share of time on the stack. That is why <code>sleep</code> gets 1.3758 J; the output says it is not a per-function measurement.</>,
      <><strong>Still pyinstrument.</strong> Highlighted frames are your code. Its display options keep working: <code>--show</code>, <code>--hide</code>, <code>-p flat</code>.</>,
      <><strong>One renderer, two ways in.</strong> <code>EnergyProfiler.render_text()</code> uses the same renderer and passes its display options through (<code>flat</code>, <code>time</code>, <code>color</code>); <code>to_dict()</code> keeps the raw, unfiltered tree.</>,
    ],
    docs: [
      {label: 'pyinstrument renderer', to: '/docs/guides/profiler#from-the-pyinstrument-command-line'},
      {label: 'Python API', to: '/docs/guides/profiler#usage'},
    ],
  },
  {
    key: 'test',
    label: 'Test',
    verb: 'Fail the build when energy exceeds a budget.',
    summary: (
      <>
        Energy tests are unit-test-shaped: decorate a function with a joule budget and repeats. The
        runner reports the median run and exits non-zero on any failure, so it drops into CI as-is.
      </>
    ),
    input: <CodeBlock language="python" title="tests/energy_test_tokenize.py">{testCode}</CodeBlock>,
    output: <CodeBlock language="text" title="output">{testOutput}</CodeBlock>,
    visual: (
      <figure className={styles.screenshot}>
        <ThemedImage
          alt="VS Code Energy Tests view listing passed tests and a results tab with wall time, total energy and per-domain joules"
          loading="lazy"
          width={2400}
          height={930}
          sources={{
            light: require('@site/../docs/assets/screenshots/vscode-energy-tests.light.png').default,
            dark: require('@site/../docs/assets/screenshots/vscode-energy-tests.dark.png').default,
          }}
        />
        <figcaption>The same runner inside VS Code (repository demo tests, synthetic backend).</figcaption>
      </figure>
    ),
    reading: [
      <><strong>OVER_BUDGET.</strong> The median of three repeats, 1.648 J, exceeds <code>budget_joules=1.0</code>.</>,
      <><strong>Exit status 1.</strong> Any failure, error or blown budget fails the job, like a failing unit test.</>,
      <><strong>Mechanism, not a benchmark.</strong> On the synthetic backend energy follows wall time; this shows the gate, not a measured difference between <code>split</code> and a regex.</>,
    ],
    docs: [
      {label: 'Energy tests', to: '/docs/energy-tests'},
      {label: 'VS Code extension', to: '/docs/guides/vscode-extension'},
    ],
  },
];

export default function WorkflowDemo(): ReactNode {
  const [active, setActive] = useState(0);
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const baseId = useId();

  function onKeyDown(event: KeyboardEvent<HTMLButtonElement>) {
    const last = workflows.length - 1;
    const next =
      event.key === 'ArrowRight' ? (active === last ? 0 : active + 1)
      : event.key === 'ArrowLeft' ? (active === 0 ? last : active - 1)
      : event.key === 'Home' ? 0
      : event.key === 'End' ? last
      : null;
    if (next !== null) {
      event.preventDefault();
      setActive(next);
      tabRefs.current[next]?.focus();
    }
  }

  return (
    <section className={`${styles.section} ${styles.sectionAlt}`} aria-labelledby="in-action">
      <div className="container">
        <SectionHeader index="02" eyebrow="See Wattch in action" id="in-action" title="Measure, profile, test.">
          <p>
            Three workflows on one daemon. Real commands and APIs from the repository, with their
            recorded output. {RECORDED}
          </p>
        </SectionHeader>

        <div className={styles.tabs} role="tablist" aria-label="Wattch workflows">
          {workflows.map((workflow, i) => (
            <button
              key={workflow.key}
              ref={element => {
                tabRefs.current[i] = element;
              }}
              type="button"
              role="tab"
              id={`${baseId}-tab-${workflow.key}`}
              aria-selected={active === i}
              aria-controls={`${baseId}-panel-${workflow.key}`}
              tabIndex={active === i ? 0 : -1}
              className={styles.tab}
              onClick={() => setActive(i)}
              onKeyDown={onKeyDown}>
              <span className={styles.tabLabel}>{workflow.label}</span>
              <span className={styles.tabVerb}>{workflow.verb}</span>
            </button>
          ))}
        </div>

        {workflows.map((workflow, i) => (
          <div
            key={workflow.key}
            role="tabpanel"
            id={`${baseId}-panel-${workflow.key}`}
            aria-labelledby={`${baseId}-tab-${workflow.key}`}
            hidden={active !== i}
            className={styles.panel}>
            <p className={styles.panelSummary}>{workflow.summary}</p>
            <div className={styles.panelGrid}>
              <div className={styles.panelCode}>
                {workflow.input}
                {workflow.output}
              </div>
              <div className={styles.panelSide}>
                {workflow.visual}
                <h3 className={styles.readingTitle}>How to read it</h3>
                <ol className={styles.reading}>
                  {workflow.reading.map((item, j) => (
                    <li key={j}>{item}</li>
                  ))}
                </ol>
                <p className={styles.docLinks}>
                  {workflow.docs.map(doc => (
                    <Link key={doc.to} to={doc.to}>
                      {doc.label} →
                    </Link>
                  ))}
                </p>
              </div>
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}
