import type {SidebarsConfig} from '@docusaurus/plugin-content-docs';

// Doc ids are file paths relative to the repository's docs/ folder, without
// the extension. Existing files keep their historical locations (code and the
// README link to them), so the sidebar, not the folder layout, sets the order.

const sidebars: SidebarsConfig = {
  docs: [
    'intro',
    {
      type: 'category',
      label: 'Getting started',
      collapsed: false,
      items: ['getting-started/installation', 'getting-started/quick-start'],
    },
    {
      type: 'category',
      label: 'Concepts',
      collapsed: false,
      items: [
        'concepts/architecture',
        'concepts/sources-and-samples',
        'concepts/run-artifacts',
      ],
    },
    {
      type: 'category',
      label: 'Guides',
      collapsed: false,
      items: [
        {type: 'doc', id: 'powerd', label: 'Running wattch-powerd'},
        'guides/testbed-image',
        'guides/python-client',
        'guides/other-clients',
        {type: 'doc', id: 'energy-tests', label: 'Energy tests'},
        'guides/vscode-extension',
        'guides/profiler',
        'guides/impact-estimator',
        'guides/converting-energy',
        {type: 'doc', id: 'mcp', label: 'MCP adapter for agents'},
        'guides/deterministic-testing',
      ],
    },
    {
      type: 'category',
      label: 'Reference',
      collapsed: false,
      items: [
        'reference/cli',
        'reference/daemons',
        {type: 'doc', id: 'protocol-v0', label: 'Protocol v0'},
      ],
    },
    {
      type: 'category',
      label: 'Design records',
      link: {
        type: 'generated-index',
        title: 'Architecture decision records',
        description:
          'Why Wattch is built the way it is. Each record states its status, the context, the decision, and its consequences.',
        slug: '/decisions',
      },
      items: [
        {
          type: 'doc',
          id: 'decisions/0001-protocol-first',
          label: '0001 — Protocol-first foundation',
        },
        {
          type: 'doc',
          id: 'decisions/0002-perf-rapl-and-fixed-point-unit',
          label: '0002 — Perf RAPL and fixed-point joules',
        },
        {
          type: 'doc',
          id: 'decisions/0003-milestone-mode-and-wrap-count',
          label: '0003 — Milestone mode and wrap count',
        },
        {
          type: 'doc',
          id: 'decisions/0004-cgroup-telemetry-and-impact-estimator',
          label: '0004 — cgroup telemetry and impact estimator',
        },
        {
          type: 'doc',
          id: 'decisions/0005-nvidia-nvml-backend',
          label: '0005 — NVIDIA NVML backend',
        },
        {
          type: 'doc',
          id: 'decisions/0006-energy-record-and-optional-stages',
          label: '0006 — Energy record and optional stages',
        },
        {
          type: 'doc',
          id: 'architecture-start',
          label: 'Starting architecture (historical)',
        },
      ],
    },
    {
      type: 'category',
      label: 'Research notes',
      link: {
        type: 'generated-index',
        title: 'Research notes',
        description:
          'Primary-source feasibility notes that informed design decisions. They record what was known at the time of writing.',
        slug: '/research',
      },
      items: [
        {
          type: 'doc',
          id: 'research/2026-11-01-perf-rapl-feasibility',
          label: 'perf RAPL feasibility (2026-11)',
        },
      ],
    },
    {
      type: 'category',
      label: 'Development',
      items: ['development/contributing', 'development/releasing', 'development/docs-site'],
    },
    'changelog',
  ],
};

export default sidebars;
