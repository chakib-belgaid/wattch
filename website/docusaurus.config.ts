import {themes as prismThemes} from 'prism-react-renderer';
import type {Config} from '@docusaurus/types';
import type * as Preset from '@docusaurus/preset-classic';

// Runs in Node.js at build time. No browser APIs here.

const repoUrl = 'https://github.com/chakib-belgaid/wattch';

const config: Config = {
  title: 'Wattch',
  tagline: 'Trace-first energy measurement for software and AI workloads',
  favicon: 'img/favicon.svg',

  future: {
    v4: true,
  },

  // GitHub Pages project site, served on the account's custom domain
  // (chakib-belgaid.github.io/wattch/ redirects here): https://chakibbelgaid.com/wattch/
  url: 'https://chakibbelgaid.com',
  baseUrl: '/wattch/',
  organizationName: 'chakib-belgaid',
  projectName: 'wattch',
  deploymentBranch: 'gh-pages',
  // GitHub Pages redirects /page to /page/ for directories; be explicit.
  trailingSlash: false,

  onBrokenLinks: 'throw',
  onBrokenAnchors: 'throw',

  markdown: {
    // `.md` files are parsed as CommonMark, `.mdx` as MDX. The docs live in
    // the repository's top-level `docs/` folder and must stay readable on
    // GitHub, so they are plain Markdown.
    format: 'detect',
    mermaid: true,
    hooks: {
      onBrokenMarkdownLinks: 'throw',
    },
  },

  i18n: {
    defaultLocale: 'en',
    locales: ['en'],
  },

  presets: [
    [
      'classic',
      {
        docs: {
          // Single source of truth: the repository's docs/ folder.
          path: '../docs',
          routeBasePath: 'docs',
          sidebarPath: './sidebars.ts',
          // Internal agent planning notes and the agent skill file are not
          // user documentation.
          exclude: ['superpowers/**', 'agent-skill/**'],
          // Keep ids and URLs equal to file names (0001-protocol-first,
          // 2026-11-01-...), instead of stripping numeric prefixes.
          numberPrefixParser: false,
          editUrl: ({docPath}) => `${repoUrl}/edit/main/docs/${docPath}`,
        },
        blog: false,
        theme: {
          customCss: './src/css/custom.css',
        },
      } satisfies Preset.Options,
    ],
  ],

  themes: [
    '@docusaurus/theme-mermaid',
    [
      '@easyops-cn/docusaurus-search-local',
      {
        hashed: true,
        indexBlog: false,
        docsRouteBasePath: '/docs',
        docsDir: '../docs',
        highlightSearchTermsOnTargetPage: true,
      },
    ],
  ],

  themeConfig: {
    colorMode: {
      respectPrefersColorScheme: true,
    },
    navbar: {
      title: 'Wattch',
      logo: {
        alt: 'Wattch logo',
        src: 'img/logo.svg',
      },
      // Plain links with explicit active patterns, so exactly one item is
      // highlighted per page. Docusaurus marks every `doc` and `docSidebar`
      // item active on any page of the same sidebar, and all docs share one.
      items: [
        {
          to: '/docs/intro',
          activeBaseRegex: '/docs/(?!reference/cli$|protocol-v0$|decisions(/|$))',
          position: 'left',
          label: 'Docs',
        },
        {
          to: '/docs/reference/cli',
          activeBaseRegex: '/docs/reference/cli$',
          position: 'left',
          label: 'CLI',
        },
        {
          to: '/docs/protocol-v0',
          activeBaseRegex: '/docs/protocol-v0$',
          position: 'left',
          label: 'Protocol',
        },
        {
          to: '/docs/decisions/0001-protocol-first',
          activeBaseRegex: '/docs/decisions(/|$)',
          position: 'left',
          label: 'Decisions',
        },
        {
          to: '/research-impact',
          label: 'Research Impact',
          position: 'left',
        },
        {
          href: repoUrl,
          label: 'GitHub',
          position: 'right',
        },
      ],
    },
    footer: {
      style: 'dark',
      links: [
        {
          title: 'Docs',
          items: [
            {label: 'Introduction', to: '/docs/intro'},
            {label: 'Quick start', to: '/docs/getting-started/quick-start'},
            {label: 'CLI reference', to: '/docs/reference/cli'},
            {label: 'Protocol v0', to: '/docs/protocol-v0'},
          ],
        },
        {
          title: 'Guides',
          items: [
            {label: 'Python client', to: '/docs/guides/python-client'},
            {label: 'Energy tests', to: '/docs/energy-tests'},
            {label: 'Running wattch-powerd', to: '/docs/powerd'},
            {label: 'MCP adapter', to: '/docs/mcp'},
          ],
        },
        {
          title: 'Project',
          items: [
            {label: 'Research Impact', to: '/research-impact'},
            {label: 'GitHub', href: repoUrl},
            {label: 'Issues', href: `${repoUrl}/issues`},
            {label: 'Contributing', to: '/docs/development/contributing'},
          ],
        },
      ],
      copyright: `Wattch is licensed under the Apache License 2.0. Built with Docusaurus.`,
    },
    prism: {
      theme: prismThemes.github,
      darkTheme: prismThemes.dracula,
      additionalLanguages: ['bash', 'rust', 'toml', 'json', 'protobuf', 'ini'],
    },
    mermaid: {
      theme: {light: 'neutral', dark: 'dark'},
    },
  } satisfies Preset.ThemeConfig,
};

export default config;
