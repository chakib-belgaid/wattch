import {useId, useState} from 'react';
import Link from '@docusaurus/Link';
import useBaseUrl from '@docusaurus/useBaseUrl';
import Layout from '@theme/Layout';
import Heading from '@theme/Heading';
import corpus from '@site/static/data/research-impact/corpus.json';
import {lineage, profilerEvolution} from '@site/src/data/research-lineage';
import styles from './styles.module.css';

type Tool = keyof typeof corpus.tools;
type Relationship = keyof typeof corpus.relationships;
type Domain = keyof typeof corpus.domains;
type Status = keyof typeof corpus.statuses;
type Entry = Omit<(typeof corpus.entries)[number], 'domains' | 'evidence' | 'origin'> & {
  domains: Domain[];
  origin: keyof typeof corpus.origins;
  evidence: {
    tool: Tool | null;
    relationship: Relationship | null;
    status: Status;
    url: string;
    locator: string;
    detail: string;
    checkedOn: string;
  }[];
};

const entries = (corpus.entries as Entry[]).slice().sort((a, b) => (
  b.year - a.year || a.title.localeCompare(b.title, 'en')
));

const verified = entries.filter(entry =>
  entry.evidence.some(evidence => evidence.status === 'verified'),
);

const predecessorExperiments = verified.filter(entry =>
  entry.origin === 'independent' &&
  entry.evidence.some(evidence => (
    evidence.status === 'verified' &&
    evidence.relationship === 'experimental' &&
    evidence.tool !== 'wattch'
  )),
);

const wattchAdoption = verified.filter(entry =>
  entry.origin === 'independent' &&
  entry.evidence.some(evidence => (
    evidence.status === 'verified' &&
    evidence.tool === 'wattch' &&
    (evidence.relationship === 'experimental' || evidence.relationship === 'dependency')
  )),
).length;

const domainKeys = Object.keys(corpus.domains) as Domain[];
const domainSummaries = domainKeys
  .map(key => {
    const verifiedCount = verified.filter(entry => entry.domains.includes(key)).length;
    const experimentalCount = predecessorExperiments.filter(entry => entry.domains.includes(key)).length;
    return {
      key,
      label: corpus.domains[key],
      verifiedCount,
      experimentalCount,
    };
  })
  .filter(summary => summary.verifiedCount > 0)
  .sort((a, b) => b.experimentalCount - a.experimentalCount || b.verifiedCount - a.verifiedCount);

function normalizedSearch(value: string) {
  return value.normalize('NFKD').replace(/\p{M}/gu, '').toLowerCase();
}

const searchText = new Map(entries.map(entry => [entry.id, normalizedSearch([
  entry.title, ...entry.authors, ...entry.institutions, entry.year, entry.doi, entry.venue,
  ...entry.domains.map(domain => corpus.domains[domain]),
  ...(entry.alternateTitles ?? []), ...(entry.alternateDois ?? []),
  ...entry.evidence.flatMap(evidence => [
    evidence.tool && corpus.tools[evidence.tool],
    evidence.relationship && corpus.relationships[evidence.relationship],
    evidence.detail,
    evidence.locator,
  ]),
].join(' '))]));

function Publication({entry}: {entry: Entry}) {
  return (
    <li className={styles.publication} id={entry.id}>
      <p className={styles.meta}>
        {[entry.year, entry.venue, corpus.origins[entry.origin]].filter(Boolean).join(' · ')}
      </p>
      <Heading as="h3">
        <Link href={entry.url}>{entry.title}</Link>
      </Heading>
      {entry.authors.length > 0 && <p className={styles.authors}>{entry.authors.join(', ')}</p>}
      {entry.institutions.length > 0 && (
        <p className={styles.institutions}>{entry.institutions.join(' · ')}</p>
      )}
      {entry.doi && (
        <p className={styles.doi}>
          <Link href={`https://doi.org/${entry.doi}`}>{entry.doi}</Link>
        </p>
      )}
      {entry.softwareUrl && (
        <p className={styles.meta}>
          <Link href={entry.softwareUrl}>Companion software repository</Link>
        </p>
      )}
      <ul className={styles.domains} role="list" aria-label="Research domains">
        {entry.domains.map(domain => (
          <li key={domain}>{corpus.domains[domain]}</li>
        ))}
      </ul>
      <ul className={styles.evidence} role="list" aria-label="Supporting evidence">
        {entry.evidence.map(evidence => (
          <li key={`${evidence.tool}/${evidence.relationship}`}>
            <p className={styles.evidenceLabel}>
              {evidence.tool ? corpus.tools[evidence.tool] : 'Tool association unresolved'} ·{' '}
              {evidence.relationship ? corpus.relationships[evidence.relationship] : 'Relationship unresolved'}{' '}
              <span className={styles.status} data-verified={evidence.status === 'verified'}>
                {corpus.statuses[evidence.status]}
              </span>
            </p>
            <p>{evidence.detail}</p>
            <p className={styles.source}>
              <Link href={evidence.url}>{evidence.locator}</Link>
              {' · Checked '}
              <time dateTime={evidence.checkedOn}>{evidence.checkedOn}</time>
            </p>
          </li>
        ))}
      </ul>
    </li>
  );
}

interface BibliographyProps {
  selectedDomain: string;
  onSelectDomain: (domain: string) => void;
}

function Bibliography({selectedDomain, onSelectDomain}: BibliographyProps) {
  const [query, setQuery] = useState('');
  const [tool, setTool] = useState('');
  const [relationship, setRelationship] = useState('');
  const [status, setStatus] = useState('');
  const idPrefix = useId();

  const filters = [
    {id: `${idPrefix}-tool`, label: 'Tool', value: tool, setValue: setTool, options: corpus.tools},
    {id: `${idPrefix}-rel`, label: 'Relationship', value: relationship, setValue: setRelationship, options: corpus.relationships},
    {id: `${idPrefix}-domain`, label: 'Domain', value: selectedDomain, setValue: onSelectDomain, options: corpus.domains},
    {id: `${idPrefix}-status`, label: 'Verification', value: status, setValue: setStatus, options: corpus.statuses},
  ];

  const terms = normalizedSearch(query).trim().split(/\s+/).filter(Boolean);
  const results = entries.filter(entry => (
    (!selectedDomain || entry.domains.some(value => value === selectedDomain)) &&
    entry.evidence.some(evidence => (
      (!tool || evidence.tool === tool) &&
      (!relationship || evidence.relationship === relationship) &&
      (!status || evidence.status === status)
    )) &&
    terms.every(term => searchText.get(entry.id)?.includes(term))
  ));

  const hasActiveFilters = Boolean(query) || filters.some(filter => Boolean(filter.value));

  function resetFilters() {
    setQuery('');
    setTool('');
    setRelationship('');
    onSelectDomain('');
    setStatus('');
  }

  return (
    <section id="bibliography" className={styles.section}>
      <Heading as="h2" id="bibliography-title">Research bibliography</Heading>
      <p>
        Each record is generated from the repository’s structured dataset and links directly to the
        passage, artifact, or proposal supporting its classification.
      </p>
      <search className={styles.controls} aria-label="Filter research bibliography">
        <div className={styles.field}>
          <label htmlFor={`${idPrefix}-query`}>Search publications and evidence</label>
          <input
            id={`${idPrefix}-query`}
            name="q"
            type="search"
            value={query}
            onChange={event => setQuery(event.target.value)}
            placeholder="Title, author, institution, DOI, or keyword"
            autoCorrect="off"
            autoCapitalize="none"
            spellCheck={false}
          />
        </div>
        <div className={styles.filters}>
          {filters.map(({id, label, value, setValue, options}) => (
            <div className={styles.field} key={id}>
              <label htmlFor={id}>{label}</label>
              <select
                id={id}
                name={label.toLowerCase()}
                value={value}
                onChange={event => setValue(event.target.value)}>
                <option value="">All</option>
                {Object.entries(options).map(([key, name]) => (
                  <option key={key} value={key}>{name}</option>
                ))}
              </select>
            </div>
          ))}
        </div>
      </search>
      <div className={styles.resultBar}>
        <p role="status" aria-live="polite">
          Showing {results.length} of {entries.length} records
        </p>
        <button
          type="button"
          className="button button--secondary button--sm"
          onClick={resetFilters}
          disabled={!hasActiveFilters}>
          Clear filters
        </button>
      </div>
      {results.length > 0 ? (
        <ul className={styles.publications} role="list">
          {results.map(entry => <Publication entry={entry} key={entry.id} />)}
        </ul>
      ) : (
        <p className={styles.empty}>No records match the current search and filter criteria.</p>
      )}
    </section>
  );
}

export default function ResearchImpact() {
  const [selectedDomain, setSelectedDomain] = useState('');
  const bibUrl = useBaseUrl('/data/research-impact/wattch-research.bib');
  const dataUrl = useBaseUrl('/data/research-impact/corpus.json');

  function filterByDomain(domainKey: Domain) {
    setSelectedDomain(current => (current === domainKey ? '' : domainKey));
    if (typeof document !== 'undefined') {
      document.getElementById('bibliography')?.scrollIntoView({behavior: 'smooth'});
    }
  }

  return (
    <Layout
      title="Research Impact"
      description="The research lineage behind Wattch and verified published evidence for pyRAPL, pyJoules, Jouleit, and JouleHunter.">
      <main>
        <header className={styles.hero}>
          <div className="container">
            <Heading as="h1">Research Impact</Heading>
            <p>
              From measuring Python code windows on a single machine to capturing reproducible,
              protocol-first energy traces for software, ML, and LLM workloads.
            </p>
            <div className={styles.actions}>
              <a className="button button--primary" href="#bibliography">
                Browse the bibliography
              </a>
              <a className="button button--outline button--primary" href={bibUrl} download>
                Download BibTeX
              </a>
            </div>
          </div>
        </header>

        <div className="container">
          <section className={styles.section}>
            <Heading as="h2" id="impact-title">Verified research record</Heading>
            <dl className={styles.metrics}>
              <div>
                <dt>Verified corpus records</dt>
                <dd>{verified.length}</dd>
              </div>
              <div>
                <dt>Independent predecessor studies</dt>
                <dd>{predecessorExperiments.length}</dd>
              </div>
              <div>
                <dt>Research domains covered</dt>
                <dd>{domainSummaries.length}</dd>
              </div>
              <div>
                <dt>Independent Wattch studies</dt>
                <dd>{wattchAdoption}</dd>
              </div>
            </dl>
            <p>
              <strong>Predecessor impact vs. Wattch adoption:</strong> All{' '}
              {predecessorExperiments.length} independent experimental studies measure workloads
              with the historical predecessors (<code>pyRAPL</code>, <code>pyJoules</code>, and{' '}
              <code>Jouleit</code>). Verified corpus records also include comparative evaluations,
              derivative software, planned protocols, and bibliographic mentions. This inventory
              contains{' '}
              {wattchAdoption === 0
                ? '0 verified independent Wattch adoption records'
                : `${wattchAdoption} verified independent Wattch adoption records`}{' '}
              as of <time dateTime={corpus.searchDate}>{corpus.searchDate}</time>.
            </p>
          </section>

          <section className={styles.section}>
            <Heading as="h2" id="lineage-title">Research lineage</Heading>
            <p>
              Wattch consolidates four open-source measurement tools co-developed under the{' '}
              <Link href="https://github.com/powerapi-ng">PowerAPI</Link> ecosystem at Inria and the
              University of Lille into a single privilege-separated, trace-first foundation.
            </p>
            <ol className={styles.timeline} role="list">
              {lineage.map(step => (
                <li key={step.title}>
                  <div className={styles.year}>{step.year}</div>
                  <div>
                    <Heading as="h3">{step.title}</Heading>
                    <p><strong>Objective:</strong> {step.objective}</p>
                    <p><strong>Contributions:</strong> {step.contribution}</p>
                    <p><strong>Technical limitations:</strong> {step.limitations}</p>
                    <p><strong>Evolution into Wattch:</strong> {step.continuity}</p>
                    <ul className={styles.links} role="list" aria-label={`${step.title} sources`}>
                      {step.sources.map(source => (
                        <li key={source.to}>
                          <Link to={source.to}>{source.label}</Link>
                        </li>
                      ))}
                    </ul>
                  </div>
                </li>
              ))}
            </ol>

            <div className={styles.evolutionBox}>
              <Heading as="h3">From JouleHunter to PyWattch EnergyProfiler</Heading>
              <p>
                JouleHunter pioneered energy-weighted Python call-stack profiling by forking{' '}
                <code>pyinstrument</code>. In Wattch, that instrumentation workflow moves into{' '}
                <code>pywattch.profiler.EnergyProfiler</code> (installed via{' '}
                <code>pip install pywattch[profiler]</code>), replacing a privileged profiler fork
                with an unprivileged client over the Wattch daemon socket.
              </p>
              <div className={styles.tableWrap}>
                <table className={styles.evolutionTable}>
                  <caption>Architectural evolution from JouleHunter to pywattch.profiler.EnergyProfiler</caption>
                  <thead>
                    <tr>
                      <th scope="col">Dimension</th>
                      <th scope="col">JouleHunter (2021–22)</th>
                      <th scope="col">PyWattch EnergyProfiler (2026)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {profilerEvolution.map(row => (
                      <tr key={row.aspect}>
                        <th scope="row">{row.aspect}</th>
                        <td>{row.jouleHunter}</td>
                        <td>{row.pyWattch}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </section>

          <section className={styles.section}>
            <Heading as="h2" id="domains-title">Research domains</Heading>
            <p>
              Predecessor tools have been applied across sustainable software engineering, machine
              learning, LLM energy efficiency, autonomous agents, clinical informatics, hardware,
              and robotics. Select a domain to filter the bibliography below.
            </p>
            <ul className={styles.domainGrid} role="list">
              {domainSummaries.map(domain => (
                <li key={domain.key}>
                  <button
                    type="button"
                    className={styles.domainCard}
                    aria-pressed={selectedDomain === domain.key}
                    onClick={() => filterByDomain(domain.key)}>
                    <span className={styles.domainName}>{domain.label}</span>
                    <span className={styles.domainCounts}>
                      {domain.experimentalCount} independent{' '}
                      {domain.experimentalCount === 1 ? 'study' : 'studies'} · {domain.verifiedCount}{' '}
                      verified {domain.verifiedCount === 1 ? 'record' : 'records'}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </section>

          <Bibliography
            selectedDomain={selectedDomain}
            onSelectDomain={setSelectedDomain}
          />

          <section className={styles.section}>
            <Heading as="h2" id="data-title">Data and verification</Heading>
            <p>
              The bibliography is a dated evidence inventory maintained in JSON independently of
              page components. Alternate versions (preprints, conference papers, and journal
              articles) are deduplicated by case-insensitive DOI and normalized title. BibTeX is
              generated automatically at build time from records with at least one verified
              relationship, excluding unverified-only or inaccessible candidates.
            </p>
            <ul className={styles.links} role="list">
              <li>
                <a href={dataUrl} download>Download the evidence dataset (JSON)</a>
              </li>
              <li>
                <a href={bibUrl} download>Download verified references (BibTeX)</a>
              </li>
              <li>
                <Link href="https://github.com/chakib-belgaid/wattch/tree/main/website/research-impact">
                  Verification methodology and tests
                </Link>
              </li>
            </ul>
          </section>
        </div>
      </main>
    </Layout>
  );
}
