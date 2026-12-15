import type {ReactNode} from 'react';
import Head from '@docusaurus/Head';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';
import useBaseUrl from '@docusaurus/useBaseUrl';
import Layout from '@theme/Layout';
import Hero from '@site/src/components/home/Hero';
import MissingMetric from '@site/src/components/home/MissingMetric';
import WorkflowDemo from '@site/src/components/home/WorkflowDemo';
import ArchitectureMap from '@site/src/components/home/ArchitectureMap';
import Audiences from '@site/src/components/home/Audiences';
import AgentLoop from '@site/src/components/home/AgentLoop';
import Rigor from '@site/src/components/home/Rigor';
import Heritage from '@site/src/components/home/Heritage';
import GetStarted from '@site/src/components/home/GetStarted';
import styles from '@site/src/components/home/home.module.css';

const description =
  'Open-source infrastructure for measuring, profiling and testing the energy consumption of software and AI workloads: a privileged acquisition daemon, a versioned protocol, replayable raw traces and unprivileged clients.';

function StructuredData(): ReactNode {
  const {siteConfig} = useDocusaurusContext();
  const {wattchVersion, repoUrl} = siteConfig.customFields as {wattchVersion: string; repoUrl: string};
  const pageUrl = `${siteConfig.url}${useBaseUrl('/')}`;
  const data = {
    '@context': 'https://schema.org',
    '@type': 'SoftwareSourceCode',
    name: 'Wattch',
    description,
    url: pageUrl,
    codeRepository: repoUrl,
    license: 'https://www.apache.org/licenses/LICENSE-2.0',
    version: wattchVersion,
    programmingLanguage: ['Rust', 'Python', 'Java', 'JavaScript', 'Go'],
    runtimePlatform: ['Linux', 'macOS'],
    keywords: 'energy measurement, RAPL, NVML, powermetrics, energy profiling, energy regression testing, MCP',
    author: {'@type': 'Person', name: 'Chakib Belgaid'},
  };
  return (
    <Head>
      <meta property="og:type" content="website" />
      <script type="application/ld+json">{JSON.stringify(data)}</script>
    </Head>
  );
}

export default function Home(): ReactNode {
  return (
    <Layout title="Make energy a first-class software metric" description={description}>
      <StructuredData />
      <main className={styles.home}>
        <Hero />
        <MissingMetric />
        <WorkflowDemo />
        <ArchitectureMap />
        <Audiences />
        <AgentLoop />
        <Rigor />
        <Heritage />
        <GetStarted />
      </main>
    </Layout>
  );
}
