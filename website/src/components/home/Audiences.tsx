import type {ReactNode} from 'react';
import Link from '@docusaurus/Link';
import CodeBlock from '@theme/CodeBlock';
import SectionHeader from './SectionHeader';
import styles from './home.module.css';

interface Audience {
  key: string;
  label: string;
  title: string;
  pitch: string;
  points: ReactNode[];
  example: {language: string; title: string; code: string};
  links: {label: string; to: string}[];
}

const audiences: Audience[] = [
  {
    key: 'researchers',
    label: 'Researchers',
    title: 'Experiments a reviewer can re-run.',
    pitch: 'Raw evidence with explicit measurement boundaries, exported as files you can archive, replay and re-analyse.',
    points: [
      <>Source descriptors state unit, temporality, hierarchy and evidence class for every value.</>,
      <>Milestone-only capture reads counters only at your markers, with no periodic wake-ups.</>,
      <>Deterministic scenarios with truth files validate an analysis before it meets hardware.</>,
    ],
    example: {
      language: 'bash',
      title: 'one condition, one immutable artifact',
      code: `wattch run --run-id base-r01 --interval-ms 0 \\
  --label variant=baseline --label repetition=1 \\
  -- python3 experiment.py
wattch inspect --run runs/base-r01 --json`,
    },
    links: [
      {label: 'Run artifacts', to: '/docs/concepts/run-artifacts'},
      {label: 'Sources and samples', to: '/docs/concepts/sources-and-samples'},
      {label: 'Deterministic testing', to: '/docs/guides/deterministic-testing'},
    ],
  },
  {
    key: 'engineers',
    label: 'Software engineers',
    title: 'Energy in the loop you already run.',
    pitch: 'Profile code, compare implementations and catch energy regressions with tools shaped like the ones you use for time.',
    points: [
      <>A pyJoules-style meter in Python, Java, JavaScript and Go.</>,
      <>An energy profiler that names its attribution model.</>,
      <>Energy tests with joule budgets, a JSON report and CI exit codes.</>,
    ],
    example: {
      language: 'python',
      title: 'tag phases, read joules',
      code: `from pywattch import EnergyMeter

meter = EnergyMeter()
meter.start(tag="load")
data = load()
meter.record(tag="transform")
transform(data)
meter.stop()

for phase in meter.get_trace():
    print(phase.tag, phase.duration_s, phase.total_joules)`,
    },
    links: [
      {label: 'Python client', to: '/docs/guides/python-client'},
      {label: 'Energy tests', to: '/docs/energy-tests'},
      {label: 'Other clients', to: '/docs/guides/other-clients'},
    ],
  },
  {
    key: 'agents',
    label: 'AI agent developers',
    title: 'Physical evidence for coding agents.',
    pitch: 'Give agents measurements through MCP so optimisation claims rest on captured traces, not on guesses.',
    points: [
      <>Five bounded tools: sources, capture start and stop, inspect, validate.</>,
      <>The server never runs commands; the agent runs the workload with its own tools.</>,
      <>Speaks MCP over stdio, independent of model or agent framework.</>,
    ],
    example: {
      language: 'bash',
      title: 'register with an MCP client (Codex shown)',
      code: `cargo build --release -p wattch-mcp
codex mcp add wattch -- "$PWD/target/release/wattch-mcp" \\
  --workspace-root "$PWD" --runs-dir "$PWD/runs"`,
    },
    links: [
      {label: 'MCP adapter', to: '/docs/mcp'},
      {label: 'Impact estimator and agent skill', to: '/docs/guides/impact-estimator#agent-skill'},
    ],
  },
];

export default function Audiences(): ReactNode {
  return (
    <section className={`${styles.section} ${styles.sectionAlt}`} aria-labelledby="audiences">
      <div className="container">
        <SectionHeader index="04" eyebrow="Built for three audiences" id="audiences" title="Start from the question you are asking." />
        <div className={styles.audiences}>
          {audiences.map(audience => (
            <article key={audience.key} className={styles.audience} aria-labelledby={`audience-${audience.key}`}>
              <p className={styles.audienceLabel}>{audience.label}</p>
              <h3 id={`audience-${audience.key}`}>{audience.title}</h3>
              <p>{audience.pitch}</p>
              <ul>
                {audience.points.map((point, i) => (
                  <li key={i}>{point}</li>
                ))}
              </ul>
              <CodeBlock language={audience.example.language} title={audience.example.title}>
                {audience.example.code}
              </CodeBlock>
              <p className={styles.docLinks}>
                {audience.links.map(link => (
                  <Link key={link.to} to={link.to}>
                    {link.label} →
                  </Link>
                ))}
              </p>
            </article>
          ))}
        </div>
      </div>
    </section>
  );
}
