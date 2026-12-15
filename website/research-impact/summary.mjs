// Compact, build-time summary of the research corpus for the homepage.
//
// The counting rules mirror src/pages/research-impact/index.tsx exactly, so
// the homepage and the Research Impact page always show the same figures.
// Only this small summary reaches the homepage bundle, not the corpus.

const HIGHLIGHT_DOMAINS = ['llm', 'ml', 'software'];
const HIGHLIGHTS_PER_DOMAIN = 2;

function isVerified(entry) {
  return entry.evidence.some(evidence => evidence.status === 'verified');
}

/** Independent work that ran experiments with a predecessor (not Wattch). */
export function isPredecessorExperiment(entry) {
  return (
    isVerified(entry) &&
    entry.origin === 'independent' &&
    entry.evidence.some(
      evidence =>
        evidence.status === 'verified' &&
        evidence.relationship === 'experimental' &&
        evidence.tool !== 'wattch',
    )
  );
}

/** Independent work that used Wattch itself in experiments or as a dependency. */
export function isWattchAdoption(entry) {
  return (
    isVerified(entry) &&
    entry.origin === 'independent' &&
    entry.evidence.some(
      evidence =>
        evidence.status === 'verified' &&
        evidence.tool === 'wattch' &&
        (evidence.relationship === 'experimental' || evidence.relationship === 'dependency'),
    )
  );
}

function byRecency(a, b) {
  return b.year - a.year || a.title.localeCompare(b.title, 'en');
}

export function summarizeCorpus(corpus) {
  const entries = corpus.entries.slice().sort(byRecency);
  const verified = entries.filter(isVerified);
  const predecessorExperiments = verified.filter(isPredecessorExperiment);
  const domainKeys = Object.keys(corpus.domains);

  const domains = domainKeys
    .map(key => ({
      key,
      label: corpus.domains[key],
      verifiedCount: verified.filter(entry => entry.domains.includes(key)).length,
      experimentalCount: predecessorExperiments.filter(entry => entry.domains.includes(key)).length,
    }))
    .filter(domain => domain.verifiedCount > 0)
    .sort((a, b) => b.experimentalCount - a.experimentalCount || b.verifiedCount - a.verifiedCount);

  const chosen = new Set();
  const highlights = [];
  for (const domain of HIGHLIGHT_DOMAINS) {
    const picks = predecessorExperiments
      .filter(entry => entry.domains.includes(domain) && !chosen.has(entry.id))
      .slice(0, HIGHLIGHTS_PER_DOMAIN);
    for (const entry of picks) {
      chosen.add(entry.id);
      const tools = [
        ...new Set(
          entry.evidence
            .filter(evidence => evidence.status === 'verified' && evidence.relationship === 'experimental')
            .map(evidence => corpus.tools[evidence.tool]),
        ),
      ];
      highlights.push({
        id: entry.id,
        title: entry.title,
        year: entry.year,
        venue: entry.venue,
        url: entry.url,
        domain,
        domainLabel: corpus.domains[domain],
        tools,
      });
    }
  }

  const predecessorTools = Object.entries(corpus.tools)
    .filter(([key]) => key !== 'wattch')
    .map(([, label]) => label);

  return {
    searchDate: corpus.searchDate,
    verifiedCount: verified.length,
    predecessorExperimentCount: predecessorExperiments.length,
    domainCount: domains.length,
    wattchAdoptionCount: verified.filter(isWattchAdoption).length,
    venueCount: new Set(predecessorExperiments.map(entry => entry.venue).filter(Boolean)).size,
    predecessorTools,
    domains,
    highlights,
  };
}
