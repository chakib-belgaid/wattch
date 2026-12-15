import {useEffect, useRef, useState, type ReactNode} from 'react';
import Link from '@docusaurus/Link';
import SectionHeader from './SectionHeader';
import {useInView, useReducedMotion} from './hooks';
import styles from './home.module.css';

type Owner = 'agent' | 'wattch' | 'alpha';

interface Step {
  title: string;
  owner: Owner;
  ownerLabel: string;
  detail: ReactNode;
}

const steps: Step[] = [
  {
    title: 'Propose',
    owner: 'agent',
    ownerLabel: 'your agent',
    detail: <>The coding agent proposes a code change. Any model, any framework that speaks MCP.</>,
  },
  {
    title: 'Execute',
    owner: 'agent',
    ownerLabel: 'your agent',
    detail: <>The agent runs the workload with its own shell. <code>wattch-mcp</code> never accepts a program or command, by design.</>,
  },
  {
    title: 'Capture',
    owner: 'wattch',
    ownerLabel: 'Wattch · implemented',
    detail: <><code>wattch_capture_start</code> and <code>wattch_capture_stop</code> bracket the run with daemon-stamped window markers and write an immutable artifact.</>,
  },
  {
    title: 'Evaluate',
    owner: 'alpha',
    ownerLabel: 'Wattch · partly alpha',
    detail: <><code>wattch_inspect</code> returns counts, events and gaps for the artifact. Energy comparisons come from <code>wattch-impact compare</code> (alpha), which reports two estimates, uncertainty and a validity verdict.</>,
  },
  {
    title: 'Refine',
    owner: 'agent',
    ownerLabel: 'your agent',
    detail: <>The agent keeps, reverts or revises the change based on the evidence, and abstains when the verdict is <code>DEGRADED</code> or <code>INVALID</code>.</>,
  },
];

const R = 112;
const C = 150;
const angle = (i: number) => (-90 + (360 / steps.length) * i) * (Math.PI / 180);
const point = (a: number, r = R) => ({x: C + r * Math.cos(a), y: C + r * Math.sin(a)});

function arc(i: number): string {
  const gap = 0.36;
  const a0 = angle(i) + gap;
  const a1 = angle(i + 1) - gap;
  const p0 = point(a0);
  const p1 = point(a1);
  return `M${p0.x.toFixed(1)},${p0.y.toFixed(1)} A${R},${R} 0 0 1 ${p1.x.toFixed(1)},${p1.y.toFixed(1)}`;
}

export default function AgentLoop(): ReactNode {
  const [active, setActive] = useState(2);
  const [paused, setPaused] = useState(false);
  const reducedMotion = useReducedMotion();
  const ref = useRef<HTMLDivElement>(null);
  const inView = useInView(ref);

  useEffect(() => {
    if (reducedMotion || paused || !inView) {
      return undefined;
    }
    const timer = window.setInterval(() => setActive(current => (current + 1) % steps.length), 2600);
    return () => window.clearInterval(timer);
  }, [reducedMotion, paused, inView]);

  const step = steps[active];

  return (
    <section className={styles.section} aria-labelledby="agents">
      <div className="container">
        <SectionHeader index="05" eyebrow="Energy-aware AI agents" id="agents" title="Let agents optimise against measurements, not intuition.">
          <p>
            Coding agents already iterate on tests and benchmarks. Wattch adds physical energy evidence
            to that loop through a standard interface, without depending on a particular model or
            agent framework.
          </p>
        </SectionHeader>

        <div className={styles.agentGrid} ref={ref}>
          <div className={styles.loop} onMouseEnter={() => setPaused(true)} onMouseLeave={() => setPaused(false)}>
            <svg viewBox="0 0 300 300" aria-hidden="true">
              <defs>
                <marker id="loop-arrow" viewBox="0 0 8 8" refX="6" refY="4" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                  <path d="M0,0 L8,4 L0,8 z" className={styles.loopArrowHead} />
                </marker>
              </defs>
              {steps.map((s, i) => (
                <path key={s.title} d={arc(i)} className={styles.loopArc} data-active={i === active} markerEnd="url(#loop-arrow)" />
              ))}
              <text x={C} y={C - 6} textAnchor="middle" className={styles.loopCenter}>evidence-driven</text>
              <text x={C} y={C + 12} textAnchor="middle" className={styles.loopCenter}>loop</text>
            </svg>
            <ol className={styles.loopSteps}>
              {steps.map((s, i) => {
                const p = point(angle(i));
                return (
                  <li key={s.title} style={{left: `${(p.x / 300) * 100}%`, top: `${(p.y / 300) * 100}%`}}>
                    <button
                      type="button"
                      className={styles.loopStep}
                      data-owner={s.owner}
                      data-active={i === active}
                      aria-pressed={i === active}
                      onClick={() => setActive(i)}
                      onFocus={() => {
                        setPaused(true);
                        setActive(i);
                      }}
                      onBlur={() => setPaused(false)}>
                      <span className={styles.loopIndex}>{i + 1}</span>
                      {s.title}
                    </button>
                  </li>
                );
              })}
            </ol>
          </div>

          <div className={styles.loopDetail}>
            <div aria-live="polite" className={styles.loopNow}>
              <p className={styles.loopOwner} data-owner={step.owner}>
                Step {active + 1} · {step.ownerLabel}
              </p>
              <h3>{step.title}</h3>
              <p>{step.detail}</p>
            </div>

            <div className={styles.nowNext}>
              <div>
                <h4>Available today</h4>
                <ul>
                  <li>
                    <Link to="/docs/mcp">
                      <code>wattch-mcp</code>
                    </Link>
                    : an unprivileged MCP stdio server with bounded captures and file access confined to the
                    workspace.
                  </li>
                  <li>Daemon-stamped capture windows that separate agent coordination from research markers.</li>
                  <li>
                    An{' '}
                    <Link to="/docs/guides/impact-estimator#agent-skill">agent skill file</Link> for
                    A/B comparisons and budgets with <code>wattch-impact</code> (alpha), with rules to report
                    uncertainty and validity.
                  </li>
                </ul>
              </div>
              <div>
                <h4>Direction, not built</h4>
                <ul>
                  <li>Autonomous optimisation loops that propose, measure and keep changes without a human.</li>
                  <li>Energy estimates exposed through MCP. Today the adapter returns artifacts and integrity summaries only.</li>
                  <li>AI-specific spans such as requests, tokens, tool calls and agent steps in traces.</li>
                </ul>
              </div>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
