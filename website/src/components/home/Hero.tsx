import type {ReactNode} from 'react';
import Link from '@docusaurus/Link';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';
import HeroTrace from './HeroTrace';
import styles from './home.module.css';

export default function Hero(): ReactNode {
  const {siteConfig} = useDocusaurusContext();
  const {wattchVersion, protocolVersion, repoUrl} = siteConfig.customFields as {
    wattchVersion: string;
    protocolVersion: string;
    repoUrl: string;
  };
  const protocolMinor = protocolVersion.split('.').slice(0, 2).join('.');

  return (
    <header className={styles.hero}>
      <div className={`container ${styles.heroGrid}`}>
        <div className={styles.heroText}>
          <ul className={styles.status} aria-label="Project status">
            <li>
              <Link href={`${repoUrl}/releases`}>
                <span className={styles.statusKey}>release</span> v{wattchVersion}
              </Link>
            </li>
            <li>
              <Link to="/docs/protocol-v0">
                <span className={styles.statusKey}>protocol</span> {protocolMinor}
              </Link>
            </li>
            <li>
              <Link href={`${repoUrl}/blob/main/LICENSE`}>
                <span className={styles.statusKey}>license</span> Apache-2.0
              </Link>
            </li>
            <li>
              <Link to="/docs/getting-started/installation">
                <span className={styles.statusKey}>platforms</span> Linux x86_64 · aarch64 · macOS arm64
              </Link>
            </li>
          </ul>

          <h1 className={styles.h1}>Make energy a first-class software metric.</h1>
          <p className={styles.subtitle}>
            Open-source infrastructure for measuring, profiling and testing the energy consumption of
            software and AI workloads.
          </p>

          <div className={styles.ctas}>
            <Link className={styles.ctaPrimary} to="/docs/getting-started/quick-start">
              Get started
            </Link>
            <Link className={styles.ctaSecondary} href={repoUrl}>
              Explore GitHub
            </Link>
          </div>

          <p className={styles.heroCommand}>
            <span aria-hidden="true">$ </span>
            <code>wattch run --run-id r01 -- python3 train.py</code>
          </p>
          <p className={styles.heroNote}>
            One privileged daemon reads RAPL, NVML, Apple <code>powermetrics</code> and OS counters.
            Your CLI, tests, profiler and agents stay unprivileged and receive raw, timestamped
            evidence they can replay.
          </p>
        </div>

        <div className={styles.heroVisual}>
          <HeroTrace />
        </div>
      </div>
    </header>
  );
}
