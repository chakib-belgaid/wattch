import type {ReactNode} from 'react';
import clsx from 'clsx';
import Link from '@docusaurus/Link';
import Heading from '@theme/Heading';
import styles from './styles.module.css';

type FeatureItem = {
  title: string;
  to: string;
  description: ReactNode;
};

const FeatureList: FeatureItem[] = [
  {
    title: 'One privileged daemon',
    to: '/docs/powerd',
    description: (
      <>
        <code>wattch-powerd</code> reads RAPL, perf RAPL, Apple powermetrics
        and Linux OS telemetry. Your CLI, tests and profiler never run as root.
      </>
    ),
  },
  {
    title: 'Raw evidence first',
    to: '/docs/concepts/sources-and-samples',
    description: (
      <>
        Every sample points to a source descriptor that states its unit,
        temporality, hierarchy and evidence class. Traces are replayable.
      </>
    ),
  },
  {
    title: 'Protocol first',
    to: '/docs/protocol-v0',
    description: (
      <>
        A versioned binary framed protocol over a local Unix socket, with
        compact hot-path samples and daemon-stamped events.
      </>
    ),
  },
  {
    title: 'Unprivileged clients',
    to: '/docs/guides/python-client',
    description: (
      <>
        The <code>wattch</code> CLI, the <code>pywattch</code> Python client
        with a pyJoules-style API, an energy profiler, and energy tests.
      </>
    ),
  },
  {
    title: 'Deterministic by design',
    to: '/docs/guides/deterministic-testing',
    description: (
      <>
        <code>wattch-testd</code> serves scripted scenarios over the same
        protocol, so protocol and client work needs no hardware.
      </>
    ),
  },
  {
    title: 'Agent-ready',
    to: '/docs/mcp',
    description: (
      <>
        <code>wattch-mcp</code> gives local coding agents a narrow,
        unprivileged route to captures and immutable run artifacts.
      </>
    ),
  },
];

function Feature({title, to, description}: FeatureItem) {
  return (
    <div className={clsx('col col--4', styles.feature)}>
      <Heading as="h3">
        <Link to={to}>{title}</Link>
      </Heading>
      <p>{description}</p>
    </div>
  );
}

export default function HomepageFeatures(): ReactNode {
  return (
    <section className={styles.features}>
      <div className="container">
        <div className="row">
          {FeatureList.map((props) => (
            <Feature key={props.title} {...props} />
          ))}
        </div>
      </div>
    </section>
  );
}
