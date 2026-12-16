---
title: Documentation site
sidebar_label: Documentation site
description: How this Docusaurus site is built from the repository's docs folder, how to preview it, and how it is published to GitHub Pages.
---

This site is built with [Docusaurus](https://docusaurus.io/) and published to
GitHub Pages at <https://chakibbelgaid.com/wattch/> (the account's custom
domain; <https://chakib-belgaid.github.io/wattch/> redirects there).

## How it is laid out

```text
docs/                  the content: plain Markdown, readable on GitHub too
  intro.md
  changelog.md         release history (Keep a Changelog format)
  getting-started/  concepts/  guides/  reference/  development/
  protocol-v0.md  powerd.md  mcp.md  energy-tests.md   (historical paths, kept)
  decisions/           architecture decision records
  research/            research notes
  superpowers/         internal planning notes (not published)
  agent-skill/         agent skill file (not published)
website/               the Docusaurus app
  docusaurus.config.ts site config; docs plugin reads ../docs
  sidebars.ts          navigation order
  src/pages/index.tsx  landing page
  src/css/custom.css   theme colours
.github/workflows/ci.yml            build check on pull requests (docs job)
.github/workflows/docs-deploy.yml   build and deploy on main
```

`docs/` is the single source of truth. Code comments, the README and
`AGENTS.md` link to files such as `docs/protocol-v0.md` and `docs/powerd.md`,
so those files keep their paths; the sidebar in `website/sidebars.ts`, not the
folder layout, decides where a page appears.

## Preview locally

Needs Node.js 20 or newer.

```bash
cd website
npm ci
npm start
```

`npm start` serves the site at `http://localhost:3000/wattch/` and reloads on
every save in `docs/` or `website/`.

To check exactly what CI checks:

```bash
npm run typecheck
npm run build
npm run serve     # serves the production build from website/build
```

`npm run build` fails on any broken link, broken anchor or broken Markdown
link. That is intentional: fix the link rather than relaxing the setting.

## Add or change a page

1. Write a Markdown file under `docs/`, in the folder that matches its role.
2. Start it with front matter:

   ```markdown
   ---
   title: Running a capture on a shared host
   sidebar_label: Shared hosts
   description: One sentence, used for search results and link previews.
   ---
   ```

   Do not repeat the title as a `#` heading.
3. Add its id (the path under `docs/` without `.md`) to `website/sidebars.ts`.
4. Run `npm run build`.

Writing rules:

- Files are parsed as **CommonMark**, not MDX (`markdown.format: 'detect'`), so
  `<`, `>` and `{` in prose are safe and the files render the same on GitHub.
  Use `.mdx` only if a page truly needs React components.
- Link to other pages with relative paths to the `.md` file
  (`../powerd.md#privilege-model`). Docusaurus rewrites them to site URLs and
  GitHub follows them as files.
- Link to source code with absolute GitHub URLs
  (`https://github.com/chakib-belgaid/wattch/blob/main/crates/...`). A relative
  link to a non-Markdown file breaks the build.
- Admonitions (`:::note`, `:::tip`, `:::warning`, `:::danger`) and
  ` ```mermaid ` diagrams are available.
- Every command and output on a page should be something you ran. Say what
  exists now and what is out of scope.

## Search

Search is provided by
[`@easyops-cn/docusaurus-search-local`](https://github.com/easyops-cn/docusaurus-search-local).
The index is built at build time, so it works only on the production build
(`npm run build && npm run serve`), not under `npm start`.

## Publishing

The check and the deployment are kept apart, as the
[Docusaurus deployment guide](https://docusaurus.io/docs/deployment#triggering-deployment-with-github-actions)
recommends, so pull-request checks never show a skipped deploy job:

- **The `docs` job of `ci.yml`, pull requests** touching `docs/` or
  `website/`: `npm ci`, `npm run typecheck`, `npm run research:test`,
  `npm run build`. Nothing is published.
- **`docs-deploy.yml`, push to `main`** touching `docs/` or `website/` (or a
  manual run from the Actions tab): the same build, then the official
  `actions/upload-pages-artifact` and `actions/deploy-pages` actions publish
  `website/build`.

One-time repository setting, done by a maintainer: **Settings → Pages → Build
and deployment → Source: GitHub Actions.** Without it the deploy job fails
with a "Pages not enabled" error; the build job is unaffected.

The site is a GitHub Pages *project* site served under the account's custom
domain (`url: https://chakibbelgaid.com`, `baseUrl: /wattch/`). If the
repository is renamed or the domain changes, update `url` and `baseUrl` in
`website/docusaurus.config.ts`. A wrong `url` does not break the site; it
breaks canonical links and `sitemap.xml`.

## Figures and screenshots

Every chart and screenshot in the docs comes from Wattch's own synthetic
daemons, never from a real power meter, and each caption says so. That keeps
them reproducible on any machine, CI included.

**Charts** (`docs/assets/figures/*.svg`) are drawn by
`docs/assets/figures/generate.py` from a live `wattch-powerd --backend
synthetic --seed 7` capture and from `wattch-testd --dry-run` output. Each
figure exists as `.light.svg` and `.dark.svg`:

```bash
cargo build -p wattch-powerd -p wattch-testd
python3 -m venv .venv-figures
.venv-figures/bin/pip install -e 'clients/python[profiler]' matplotlib
.venv-figures/bin/python docs/assets/figures/generate.py
```

**Screenshots** (`docs/assets/screenshots/*.png`) are of a real VS Code:
`code-server` (npm, Node 24) with the packaged extension installed, a
workspace holding `examples/energy-tests/energy_test_demo.py`, and
`wattch-powerd --backend synthetic` on its default socket.
`docs/assets/screenshots/capture-vscode.js` drives it with Playwright and
writes a light and a dark capture of each view.

Embed a themed pair so the reader sees the one matching their theme (this also
works on GitHub):

```md
![Alt text](../assets/figures/name.light.svg#gh-light-mode-only)
![Alt text](../assets/figures/name.dark.svg#gh-dark-mode-only)
```

Diagrams that carry no data are Mermaid code blocks (` ```mermaid `), which
the site renders and themes itself.
