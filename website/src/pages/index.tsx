import type {ReactNode} from 'react';
import clsx from 'clsx';
import Link from '@docusaurus/Link';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';
import Layout from '@theme/Layout';
import Heading from '@theme/Heading';
import HomepageFeatures from '@site/src/components/HomepageFeatures';

import styles from './index.module.css';

function HomepageHeader() {
  const {siteConfig} = useDocusaurusContext();
  return (
    <header className={clsx('hero hero--primary', styles.heroBanner)}>
      <div className="container">
        <Heading as="h1" className="hero__title">
          {siteConfig.title}
        </Heading>
        <p className="hero__subtitle">{siteConfig.tagline}</p>
        <div className={styles.buttons}>
          <Link
            className="button button--secondary button--lg"
            to="/docs/getting-started/quick-start">
            Quick start
          </Link>
          <Link
            className={clsx("button button--outline button--lg", styles.heroOutline)}
            to="/docs/intro">
            What is Wattch?
          </Link>
        </div>
      </div>
    </header>
  );
}

export default function Home(): ReactNode {
  return (
    <Layout
      title="Energy measurement for software and AI workloads"
      description="Wattch reads hardware energy counters through a small privileged daemon and streams raw, timestamped samples to unprivileged tools.">
      <HomepageHeader />
      <main>
        <div className={styles.question}>
          <p>Wattch is built around one question:</p>
          <pre>What did this software version cause the system to do?</pre>
        </div>
        <HomepageFeatures />
      </main>
    </Layout>
  );
}
