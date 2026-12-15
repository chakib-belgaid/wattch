import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import {isPredecessorExperiment, summarizeCorpus} from './summary.mjs';

const corpus = JSON.parse(await readFile(new URL('../static/data/research-impact/corpus.json', import.meta.url), 'utf8'));

test('counts verified records and independent predecessor studies like the Research Impact page', () => {
  const summary = summarizeCorpus(corpus);
  const verified = corpus.entries.filter(entry => entry.evidence.some(evidence => evidence.status === 'verified'));
  const studies = verified.filter(entry =>
    entry.origin === 'independent' &&
    entry.evidence.some(evidence =>
      evidence.status === 'verified' && evidence.relationship === 'experimental' && evidence.tool !== 'wattch'),
  );

  assert.equal(summary.verifiedCount, verified.length);
  assert.equal(summary.predecessorExperimentCount, studies.length);
  assert.equal(summary.searchDate, corpus.searchDate);
  assert.ok(!summary.predecessorTools.includes('Wattch'));
});

test('never counts predecessor evidence as Wattch adoption', () => {
  const entry = corpus.entries.find(isPredecessorExperiment);
  const asWattch = {
    ...entry,
    id: 'wattch-adoption-probe',
    title: 'A probe that used Wattch',
    evidence: entry.evidence.map(evidence => ({...evidence, tool: 'wattch'})),
  };
  const before = summarizeCorpus(corpus).wattchAdoptionCount;
  const after = summarizeCorpus({...corpus, entries: [...corpus.entries, asWattch]}).wattchAdoptionCount;

  assert.equal(after, before + 1);
  assert.equal(isPredecessorExperiment(asWattch), false);
});

test('highlights are verified independent predecessor studies, unique and newest first per domain', () => {
  const summary = summarizeCorpus(corpus);
  const byId = new Map(corpus.entries.map(entry => [entry.id, entry]));
  const ids = summary.highlights.map(highlight => highlight.id);

  assert.equal(new Set(ids).size, ids.length);
  for (const highlight of summary.highlights) {
    const entry = byId.get(highlight.id);
    assert.ok(isPredecessorExperiment(entry), highlight.id);
    assert.ok(entry.domains.includes(highlight.domain), highlight.id);
    assert.ok(highlight.tools.length > 0 && !highlight.tools.includes('Wattch'), highlight.id);
  }
  for (const domain of new Set(summary.highlights.map(highlight => highlight.domain))) {
    const years = summary.highlights.filter(highlight => highlight.domain === domain).map(highlight => highlight.year);
    assert.deepEqual(years, years.slice().sort((a, b) => b - a));
  }
});
