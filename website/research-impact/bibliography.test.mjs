import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import {renderBibliography, validateCorpus} from './bibliography.mjs';

const corpus = JSON.parse(await readFile(new URL('../static/data/research-impact/corpus.json', import.meta.url), 'utf8'));

test('exports every verified record once, including works with mixed evidence', () => {
  const bibliography = renderBibliography(corpus);
  const expected = corpus.entries
    .filter(entry => entry.evidence.some(evidence => evidence.status === 'verified'))
    .map(entry => entry.id);
  const exported = [...bibliography.matchAll(/^@\w+\{([^,]+),$/gm)].map(match => match[1]);

  assert.deepEqual(exported, expected);
  assert.equal(new Set(exported).size, exported.length);
  assert.ok(corpus.entries.some(entry => !expected.includes(entry.id)));
  assert.match(bibliography, /@phdthesis\{[^,]+,\n(?:.*\n){3}  school = \{/);
  assert.equal(renderBibliography(corpus), bibliography);
});

test('rejects duplicate normalized titles and case-insensitive DOI variants', () => {
  const entry = corpus.entries.find(entry => entry.doi);
  assert.throws(() => validateCorpus({...corpus, entries: [
    entry, {...entry, id: 'duplicate-title', title: entry.title.toUpperCase().replaceAll(' ', '-'), doi: null},
  ]}), /duplicate normalized title/);
  assert.throws(() => validateCorpus({...corpus, entries: [
    entry, {...entry, id: 'duplicate-doi', title: 'Another title', doi: entry.doi.toUpperCase()},
  ]}), /duplicate DOI/);
  assert.throws(() => validateCorpus({...corpus, entries: [
    {...entry, alternateDois: ['10.1234/alternate']},
    {...entry, id: 'duplicate-alias', title: 'An earlier title', doi: '10.1234/ALTERNATE'},
  ]}), /duplicate DOI/);
});

test('a verified relationship requires a known tool, classification and valid date', () => {
  const entry = corpus.entries[0];
  const evidence = entry.evidence.find(evidence => evidence.status === 'verified');

  assert.throws(() => validateCorpus({...corpus, entries: [
    {...entry, evidence: [{...evidence, relationship: null}]},
  ]}), /needs a tool and relationship/);
  assert.throws(() => validateCorpus({...corpus, entries: [
    {...entry, evidence: [{...evidence, checkedOn: '2026-02-31'}]},
  ]}), /Incomplete evidence/);
});

test('rejects invalid DOI types and malformed alternateDois entries', () => {
  const entry = corpus.entries[0];
  assert.throws(() => validateCorpus({...corpus, entries: [
    {...entry, doi: undefined},
  ]}), /Invalid DOI type/);
  assert.throws(() => validateCorpus({...corpus, entries: [
    {...entry, alternateDois: '10.1234/not-an-array'},
  ]}), /Invalid alternateDois type/);
  assert.throws(() => validateCorpus({...corpus, entries: [
    {...entry, alternateDois: [null]},
  ]}), /Invalid DOI/);
});
