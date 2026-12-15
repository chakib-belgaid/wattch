import type {ReactNode} from 'react';
import Link from '@docusaurus/Link';
import CodeBlock from '@theme/CodeBlock';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';
import SectionHeader from './SectionHeader';
import styles from './home.module.css';

const quickStart = `cargo install wattch-cli wattch-powerd
export XDG_RUNTIME_DIR="\${XDG_RUNTIME_DIR:-$(mktemp -d)}"
wattch-powerd --backend synthetic &      # no privileges, any OS
wattch sources
wattch run --run-id first -- sleep 0.5
wattch inspect --run runs/first`;

const installs: {what: string; how: ReactNode}[] = [
  {what: 'Linux x86_64, aarch64', how: <>Release archive with systemd units, or <code>cargo install wattch-cli wattch-powerd</code></>},
  {what: 'macOS, Apple silicon', how: <>Release archive; <code>sudo wattch-powerd --backend apple-powermetrics</code></>},
  {what: 'Python', how: <><code>pip install pywattch</code> (add <code>[profiler]</code> for the profiler)</>},
  {what: 'JavaScript', how: <><code>npm install wattch-client</code></>},
  {what: 'Java', how: <><code>io.github.chakib-belgaid:wattch-client</code> on Maven Central</>},
  {what: 'Go', how: <><code>go get github.com/chakib-belgaid/wattch/clients/go@latest</code></>},
  {what: 'VS Code', how: <>&ldquo;Wattch Energy &amp; Impact&rdquo; on the Marketplace or Open VSX</>},
  {what: 'Measurement machine', how: <>Bootable testbed image from the release page</>},
];

export default function GetStarted(): ReactNode {
  const {siteConfig} = useDocusaurusContext();
  const {repoUrl} = siteConfig.customFields as {repoUrl: string};

  const links = [
    {label: 'Quick start', to: '/docs/getting-started/quick-start'},
    {label: 'Documentation', to: '/docs/intro'},
    {label: 'GitHub repository', href: repoUrl},
    {label: 'Contribution guide', to: '/docs/development/contributing'},
    {label: 'Research Impact', to: '/research-impact'},
    {label: 'Issue tracker', href: `${repoUrl}/issues`},
  ];

  return (
    <section className={`${styles.section} ${styles.sectionAlt}`} aria-labelledby="get-started">
      <div className="container">
        <SectionHeader index="08" eyebrow="Installation and contribution" id="get-started" title="Measure something in ten minutes." />

        <div className={styles.startGrid}>
          <div>
            <CodeBlock language="bash" title="quick start, no hardware counters needed">
              {quickStart}
            </CodeBlock>
            <p className={styles.startNote}>
              Swap <code>--backend synthetic</code> for <code>linux-rapl</code>,{' '}
              <code>linux-perf-rapl</code>, <code>nvidia-nvml</code> or{' '}
              <code>apple-powermetrics</code> on a real host; nothing else changes.{' '}
              <Link to="/docs/getting-started/installation">Installation guide →</Link>
            </p>
          </div>
          <div className={styles.tableScroll}>
            <table className={styles.installTable}>
              <caption className={styles.srOnly}>Installation options by platform and language</caption>
              <tbody>
                {installs.map(row => (
                  <tr key={row.what}>
                    <th scope="row">{row.what}</th>
                    <td>{row.how}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className={styles.contribute}>
          <div>
            <h3>Measure it yourself. Then tell us.</h3>
            <p>
              Wattch improves with independent evidence. Run the{' '}
              <Link to="/docs/powerd#live-verification-checklist-perf-vs-powercap">perf RAPL</Link> or{' '}
              <Link to="/docs/powerd#live-verification-checklist-nvidia-nvml">NVML</Link> live
              verification checklists on your hardware, propose a backend for accelerators we do not
              cover yet, or report where a measurement surprised you.
            </p>
          </div>
          <nav aria-label="Project links">
            <ul className={styles.linkGrid}>
              {links.map(link => (
                <li key={link.label}>
                  {'to' in link ? <Link to={link.to}>{link.label}</Link> : <Link href={link.href}>{link.label}</Link>}
                </li>
              ))}
            </ul>
          </nav>
        </div>
      </div>
    </section>
  );
}
