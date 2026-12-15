#!/usr/bin/env node
// Extracts one source's raw samples and the daemon-stamped events from a
// `wattch run` artifact into src/data/home/measure-run.json, for the
// "Measure" demo on the homepage.
//
// It decodes the WCH0 frames of raw.trace.wch and events.trace.wch (16-byte
// little-endian header: magic, wire major, wire minor, frame kind, flags,
// payload length; JSON payload). Values stay raw: the homepage derives watts
// from counter deltas client-side.
//
// Usage, from website/:
//
//   npm run home:measure-run -- /path/to/runs/<run-id> [source_path]

import {readFileSync, writeFileSync} from 'node:fs';
import {dirname, join, relative} from 'node:path';
import {fileURLToPath} from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const outPath = join(here, '..', 'src', 'data', 'home', 'measure-run.json');

const [runDir, sourcePath = 'cpu/package/0/energy'] = process.argv.slice(2);
if (!runDir) {
  console.error('usage: extract-run.mjs <run-dir> [source_path]');
  process.exit(2);
}

function decodeFrames(path, expectedKind) {
  const bytes = readFileSync(path);
  const payloads = [];
  let offset = 0;
  while (offset < bytes.length) {
    if (bytes.toString('latin1', offset, offset + 4) !== 'WCH0') {
      throw new Error(`${path}: bad magic at byte ${offset}`);
    }
    const kind = bytes.readUInt16LE(offset + 8);
    const length = bytes.readUInt32LE(offset + 12);
    const start = offset + 16;
    if (kind !== expectedKind) {
      throw new Error(`${path}: frame kind ${kind}, expected ${expectedKind}`);
    }
    payloads.push(JSON.parse(bytes.toString('utf8', start, start + length)));
    offset = start + length;
  }
  return payloads;
}

const manifest = JSON.parse(readFileSync(join(runDir, 'manifest.json'), 'utf8'));
const source = manifest.sources.find(candidate => candidate.source_path === sourcePath);
if (!source) {
  throw new Error(`no source ${sourcePath} in ${runDir}`);
}

const samples = decodeFrames(join(runDir, 'raw.trace.wch'), 10)
  .flatMap(batch => batch.samples)
  .filter(sample => sample.source_id === source.local_source_id)
  .map(sample => [sample.monotonic_ns, sample.value.value]);

const events = decodeFrames(join(runDir, 'events.trace.wch'), 11)
  .flatMap(batch => batch.events)
  .map(event => ({id: event.event_id, kind: event.kind, monotonicNs: event.monotonic_ns}));

const out = {
  note:
    'Extracted by website/home-data/extract-run.mjs from a wattch run artifact recorded ' +
    'against wattch-powerd --backend synthetic: real CLI, protocol and artifact; ' +
    'synthetic counter values that do not respond to the workload.',
  runId: manifest.run_id,
  wattchVersion: manifest.wattch_version ?? null,
  backend: source.backend,
  source: {
    path: source.source_path,
    unit: source.unit,
    temporality: source.temporality,
    samplingMode: source.sampling_mode,
  },
  samples,
  events,
};

writeFileSync(outPath, `${JSON.stringify(out)}\n`);
console.log(`wrote ${relative(process.cwd(), outPath)}: ${samples.length} samples, ${events.length} events`);
