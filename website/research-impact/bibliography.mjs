import {readFile, writeFile} from 'node:fs/promises';
import {pathToFileURL} from 'node:url';

const corpusFile = new URL('../static/data/research-impact/corpus.json', import.meta.url);
const bibliographyFile = new URL('wattch-research.bib', corpusFile);

const bibTypes = {
  article: 'article',
  conference: 'inproceedings',
  preprint: 'misc',
  software: 'misc',
  proposal: 'misc',
  report: 'techreport',
  phd: 'phdthesis',
  masters: 'mastersthesis',
  bachelors: 'misc',
};

function normalizedTitle(title) {
  return title.normalize('NFKD').toLowerCase().replace(/\p{M}/gu, '').replace(/[^\p{L}\p{N}]+/gu, '');
}

function requireValue(condition, message) {
  if (!condition) throw new Error(message);
}

function isDate(value) {
  const parsed = new Date(value);
  return /^\d{4}-\d{2}-\d{2}$/.test(value) && !Number.isNaN(parsed.getTime()) && parsed.toISOString().startsWith(value);
}

function isPublicUrl(value) {
  return typeof value === 'string' && URL.canParse(value) && new URL(value).protocol === 'https:';
}

export function validateCorpus(corpus) {
  requireValue(corpus.schemaVersion === 1 && isDate(corpus.searchDate), 'Invalid corpus version or search date');
  const ids = new Set();
  const dois = new Set();
  const titles = new Set();
  for (const entry of corpus.entries) {
    const {id, title, doi} = entry;
    requireValue(/^[a-z][a-z0-9-]+$/.test(id) && !ids.has(id), `Invalid or duplicate ID: ${id}`);
    ids.add(id);
    for (const name of [title, ...(entry.alternateTitles ?? [])]) {
      const titleKey = normalizedTitle(name);
      requireValue(titleKey && !titles.has(titleKey), `Empty or duplicate normalized title: ${name}`);
      titles.add(titleKey);
    }
    requireValue(doi === null || typeof doi === 'string', `Invalid DOI type: ${id}`);
    requireValue(entry.alternateDois === undefined || Array.isArray(entry.alternateDois), `Invalid alternateDois type: ${id}`);
    const allDois = [...(doi === null ? [] : [doi]), ...(entry.alternateDois ?? [])];
    for (const identifier of allDois) {
      requireValue(typeof identifier === 'string' && /^10\.\d{4,9}\/\S+$/.test(identifier), `Invalid DOI: ${identifier}`);
      const doiKey = identifier.toLowerCase();
      requireValue(!dois.has(doiKey), `Invalid or duplicate DOI: ${identifier}`);
      dois.add(doiKey);
    }
    requireValue(Object.hasOwn(bibTypes, entry.kind) && isPublicUrl(entry.url), `Invalid kind or URL: ${id}`);
    requireValue(entry.softwareUrl === undefined || isPublicUrl(entry.softwareUrl), `Invalid software URL: ${id}`);
    requireValue(Object.hasOwn(corpus.origins, entry.origin), `Invalid origin: ${id}`);
    requireValue(Number.isInteger(entry.year) && entry.year >= 1900, `Invalid year: ${id}`);
    requireValue(Array.isArray(entry.authors) && entry.authors.every(author => author.trim()), `Invalid authors: ${id}`);
    requireValue(Array.isArray(entry.institutions) && entry.institutions.every(name => name.trim()), `Invalid institutions: ${id}`);
    requireValue(entry.venue === null || entry.venue.trim(), `Invalid venue: ${id}`);
    requireValue(entry.domains.length && entry.domains.every(domain => Object.hasOwn(corpus.domains, domain)), `Invalid domains: ${id}`);
    requireValue(entry.evidence.length, `Missing evidence: ${id}`);
    const relationships = new Set();
    for (const evidence of entry.evidence) {
      const {tool, relationship, status, checkedOn, url, locator, detail} = evidence;
      const key = `${tool}/${relationship}`;
      requireValue(tool === null || Object.hasOwn(corpus.tools, tool), `Invalid tool: ${id}`);
      requireValue(relationship === null || Object.hasOwn(corpus.relationships, relationship), `Invalid relationship: ${id}`);
      requireValue(Object.hasOwn(corpus.statuses, status) && !relationships.has(key), `Invalid status or duplicate evidence: ${id}`);
      requireValue(status !== 'verified' || (tool && relationship), `Verified evidence needs a tool and relationship: ${id}`);
      requireValue(isDate(checkedOn) && isPublicUrl(url) && locator.trim() && detail.trim(), `Incomplete evidence: ${id}`);
      relationships.add(key);
    }
  }
}

function escapeBibTeX(value) {
  const escapes = {'\\': '\\textbackslash{}', '{': '\\{', '}': '\\}', '#': '\\#', '%': '\\%', '&': '\\&', '_': '\\_', '$': '\\$', '~': '\\textasciitilde{}', '^': '\\textasciicircum{}'};
  return value.replace(/[\\{}#%&_$~^]/g, character => escapes[character]);
}

export function renderBibliography(corpus) {
  validateCorpus(corpus);
  const records = corpus.entries.filter(entry => entry.evidence.some(evidence => evidence.status === 'verified'));
  const output = records.map(entry => {
    const venueField = {article: 'journal', conference: 'booktitle', phd: 'school', masters: 'school', report: 'institution'};
    const fields = {
      title: `{${escapeBibTeX(entry.title)}}`,
      author: entry.authors.map(escapeBibTeX).join(' and '),
      year: String(entry.year),
      [venueField[entry.kind] ?? 'howpublished']: entry.venue && escapeBibTeX(entry.venue),
      doi: entry.doi,
      url: entry.url,
    };
    const lines = Object.entries(fields).filter(([, value]) => value).map(([field, value]) => `  ${field} = {${value}},`);
    return `@${bibTypes[entry.kind]}{${entry.id},\n${lines.join('\n')}\n}`;
  });
  return `% Wattch research impact bibliography. Generated from corpus.json.\n% Includes records with a verified relationship, including plans and mentions.\n\n${output.join('\n\n')}\n`;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const corpus = JSON.parse(await readFile(corpusFile, 'utf8'));
  await writeFile(bibliographyFile, renderBibliography(corpus));
}
