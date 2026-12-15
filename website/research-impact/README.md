# Wattch research evidence

[`corpus.json`](../static/data/research-impact/corpus.json) is the single source of truth for the public Research Impact page, aggregate metrics, domain filters, and generated BibTeX export. The December 15, 2026 inventory documents the four predecessor tools (`pyRAPL`, `pyJoules`, `Jouleit`, `JouleHunter`) and tracks Wattch’s own independent adoption separately. It covers the seven supplied seed references plus additional works verified from primary full-text sources across OpenAlex, Crossref, ACM, IEEE, Springer Nature, JOSS, PubMed, ACL Anthology, Schloss Dagstuhl LIPIcs, arXiv, HAL, OpenReview, GitHub, and university archives.

## Search and screening

1. Search for `pyRAPL`, `PyRAPL`, `pyrapl`, `pyJoules`, `PyJoule`, `jouleit`, `JouleIt`, `joulehunter`, and `Joule Hunter`, paired with repository URLs (`github.com/powerapi-ng/<repo>`), PyPI package URLs, and domain terms (`energy`, `LLM`, `agent`, `benchmark`, `software`, `profiling`, `hardware`). Search `pywattch` with `Wattch` and `Belgaid` for direct Wattch adoption. Generic RAPL, PowerAPI, or NVML matches require explicit named-tool evidence.
2. Verify every DOI against Crossref/OpenAlex/DataCite and inspect primary source text (methods, tables, artifacts, proposals, or official repository abstracts for embargoed theses) before assigning any `verified` relationship. Direct Google Scholar queries and an OpenReview author response for an anonymous agentic-workflows submission were inaccessible; the latter remains in the corpus as `inaccessible` and is excluded from verified counts and BibTeX. Several publisher PDFs behind bot challenges (e.g., HAL/SBC/ACM proceedings mirrors not open-access elsewhere) were not promoted to verified status without primary text inspection.
3. Searches across OpenAlex, HAL, GitHub, and academic indexes found **0 independent external publications** verifying usage of `JouleHunter` beyond Belgaid’s 2022 University of Lille doctoral thesis. That negative finding is preserved transparently rather than inferred from forks or stars.
4. Deduplicate alternate versions by case-insensitive DOI and normalized title (`bibliography.mjs` enforces this in CI). Preprints superseded by peer-reviewed publications are consolidated onto the canonical published record with the preprint DOI in `alternateDois` (e.g., Alizadeh et al., *Empirical Software Engineering* 2026; Wilkins et al., *ACM SIGEnergy* 2024; Zhou et al., *IEEE TCAD* 2023; Raffin & Trystram, *IEEE TPDS* 2025).

The counts describe this reviewed corpus only. They are not estimates of total citations, package downloads, or global adoption.

## Evidence classes

| Classification | Evidence required |
| --- | --- |
| Experimental usage | A primary source identifies the tool as used to obtain measurements in an executed experiment. |
| Methodological dependency | A research method or artifact explicitly requires, imports, or invokes the identified software. |
| Derivative software or technological inspiration | The new project names the predecessor as a fork, source dependency, or design inspiration. |
| Planned research usage | A proposal or registered report explicitly names the tool in a planned measurement protocol. |
| Comparative evaluation | The work directly evaluates the tool or uses it as a measurement baseline. |
| Bibliographic mention | The work identifies, catalogs, or discusses the tool without direct experimental use established in the inspected source. |

`verified` confirms the specific relationship from an inspected primary source. `unverified` indicates that available material did not establish it (such as papers naming `pyRAPL` when describing `CodeCarbon`, whose own RAPL reader does not necessarily invoke the `pyRAPL` package). `inaccessible` indicates that the primary evidence could not be inspected. For origin, `project` covers work by a known contributor to the four predecessor projects; `independent` covers external teams; `unknown` marks anonymous or unresolved authorship.

## Maintaining the dataset

Add one entry per work in [`corpus.json`](../static/data/research-impact/corpus.json) with a stable `id`, title, authors in published order, year, publication type, venue, known institutions, canonical URL, resolvable DOI or `null`, origin, and domains. Use `alternateTitles` and `alternateDois` for known aliases, and `softwareUrl` for an associated repository. Each evidence item records `tool`, `relationship`, `status`, HTTPS `url`, `locator`, `detail`, and `checkedOn` date.

From `website/`, run `npm run research:test` and `npm run build`. The build runs `npm run research:bibliography`, which validates uniqueness and schema invariants and regenerates `static/data/research-impact/wattch-research.bib` from records with at least one `verified` evidence item. Public study counts count each independent work once when it has verified `experimental` usage of a predecessor tool; Wattch’s own adoption count is computed separately from `tool === 'wattch'`.
