import type {ReactNode} from 'react';
import Link from '@docusaurus/Link';
import useBaseUrl from '@docusaurus/useBaseUrl';
import {usePluginData} from '@docusaurus/useGlobalData';
import {lineage} from '@site/src/data/research-lineage';
import type {summarizeCorpus} from '@site/research-impact/summary.mjs';
import SectionHeader from './SectionHeader';
import styles from './home.module.css';

type ResearchSummary = ReturnType<typeof summarizeCorpus>;

const steps = lineage.map(step => {
  const [name, role] = step.title.split(' · ');
  return {year: step.year, name, role};
});

export default function Heritage(): ReactNode {
  const summary = usePluginData('wattch-research-summary') as ResearchSummary;
  const bibUrl = useBaseUrl('/data/research-impact/wattch-research.bib');
  const predecessors = summary.predecessorTools.join(', ');

  const stats = [
    {value: summary.verifiedCount, label: 'verified corpus records'},
    {value: summary.predecessorExperimentCount, label: 'independent studies that measured with a predecessor'},
    {value: summary.venueCount, label: 'distinct venues among those studies'},
    {value: summary.domainCount, label: 'research domains'},
  ];

  return (
    <section className={styles.section} aria-labelledby="heritage">
      <div className="container">
        <SectionHeader index="07" eyebrow="Research heritage" id="heritage" title="Built on years of research tools that others already rely on.">
          <p>
            Wattch consolidates four open-source measurement tools co-developed in the PowerAPI
            ecosystem at Inria and the University of Lille into one privilege-separated, trace-first
            foundation.
          </p>
        </SectionHeader>

        <ol className={styles.lineage}>
          {steps.map((step, i) => (
            <li key={step.name} data-current={i === steps.length - 1}>
              <span className={styles.lineageYear}>{step.year}</span>
              <strong>{step.name}</strong>
              <span className={styles.lineageRole}>{step.role}</span>
            </li>
          ))}
        </ol>

        <div className={styles.impact}>
          <div>
            <p className={styles.impactLabel}>
              Historical impact of Wattch&apos;s predecessors ({predecessors}), not adoption of Wattch
            </p>
            <dl className={styles.stats}>
              {stats.map(stat => (
                <div key={stat.label}>
                  <dd>{stat.value}</dd>
                  <dt>{stat.label}</dt>
                </div>
              ))}
            </dl>
            <p className={styles.impactNote}>
              Independent studies using Wattch itself: <strong>{summary.wattchAdoptionCount}</strong> as of{' '}
              <time dateTime={summary.searchDate}>{summary.searchDate}</time>. Figures are computed at build
              time from the same verified corpus as the Research Impact page.
            </p>
            <p className={styles.docLinks}>
              <Link to="/research-impact">Research Impact and evidence →</Link>
              <a href={bibUrl} download>
                Download BibTeX
              </a>
            </p>
          </div>

          <div>
            <h3 className={styles.highlightsTitle}>Selected studies that measured with a predecessor</h3>
            <ul className={styles.highlights}>
              {summary.highlights.map(item => (
                <li key={item.id}>
                  <span className={styles.highlightMeta}>
                    {item.domainLabel} · {item.year} · {item.tools.join(', ')}
                  </span>
                  <Link href={item.url}>{item.title}</Link>
                  <span className={styles.highlightVenue}>{item.venue}</span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      </div>
    </section>
  );
}
