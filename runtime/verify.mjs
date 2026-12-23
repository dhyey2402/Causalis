// Compare the citywide Python simulator running under WebAssembly CPython to native CPython execution.
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';
import { performance } from 'node:perf_hooks';
import { loadPyodide } from 'pyodide';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const read = (name) => fs.readFileSync(path.join(root, name), 'utf8');

const py = await loadPyodide({ indexURL: path.join(root, 'runtime/node_modules/pyodide') + '/' });
py.FS.mkdirTree('/app/data');
py.FS.mkdirTree('/app/model');
py.FS.mkdirTree('/app/api');
py.FS.writeFile('/app/data/city.json', read('data/city.json'));
for (const f of fs.readdirSync(path.join(root, 'model')).filter((f) => f.endsWith('.py'))) {
  py.FS.writeFile('/app/model/' + f, read('model/' + f));
}
for (const f of ['__init__.py', 'traffic.py']) {
  const src = path.join(root, 'api', f);
  if (fs.existsSync(src)) py.FS.writeFile('/app/api/' + f, read('api/' + f));
}

py.runPython(`
import sys, json
sys.path.insert(0, '/app')
from model.citygraph import CityGraph, load_city
from model.city_experiment import run_citywide_experiment
from model.city_plan import parse_citywide_question
from api.traffic import fetch_traffic_snapshot
CITY = load_city()
GRAPH = CityGraph(CITY)
`);

// Scenarios to verify end-to-end across native CPython and Pyodide WASM:
const cases = [
  {
    id: 'subhash-bridge-2025-12-04',
    question: 'Close Subhash Bridge on 2025-12-04 from 17:30 to 19:30',
  },
];

const results = [];
for (const item of cases) {
  const nativeRaw = execFileSync(
    'python',
    [
      '-c',
      `
import json
from api.traffic import fetch_traffic_snapshot
from model.citygraph import CityGraph, load_city
from model.city_plan import parse_citywide_question
from model.city_experiment import run_citywide_experiment
c = load_city()
g = CityGraph(c)
p = parse_citywide_question(${JSON.stringify(item.question)}, city=c)
base_cfg = p.get('config') or {**p['draft_config'], 'closed_link_ids': p['candidates'][0]['link_ids']}
cfg = {**base_cfg, 'warmup_min': 30, 'recovery_min': 60, 'replications': 1}
snap = fetch_traffic_snapshot(c, provider_override='modeled')
r = run_citywide_experiment(cfg, city=c, graph=g, traffic_snapshot=snap, capture_frames=True)
print(json.dumps(r, allow_nan=False))
      `.trim(),
    ],
    { cwd: root, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 }
  );
  const native = JSON.parse(nativeRaw);

  py.globals.set('question_text', item.question);
  const t0 = performance.now();
  const wasmRaw = py.runPython(`
p = parse_citywide_question(question_text, city=CITY)
base_cfg = p.get('config') or {**p['draft_config'], 'closed_link_ids': p['candidates'][0]['link_ids']}
cfg = {**base_cfg, 'warmup_min': 30, 'recovery_min': 60, 'replications': 1}
snap = fetch_traffic_snapshot(CITY, provider_override='modeled')
r = run_citywide_experiment(cfg, city=CITY, graph=GRAPH, traffic_snapshot=snap, capture_frames=True)
json.dumps(r, allow_nan=False)
  `.trim());
  const wasm = JSON.parse(wasmRaw);
  const seconds = (performance.now() - t0) / 1000;

  assert.equal(wasm.id, native.id);
  assert.deepEqual(wasm.config, native.config);
  assert.deepEqual(wasm.exposure, native.exposure);
  assert.deepEqual(wasm.resolved_selection, native.resolved_selection);
  assert.deepEqual(wasm.subnetwork_audit, native.subnetwork_audit);
  assert.deepEqual(wasm.provenance.model_sha256, native.provenance.model_sha256);
  assert.equal(wasm.strategies.length, native.strategies.length);
  for (let i = 0; i < native.strategies.length; i += 1) {
    assert.deepEqual(wasm.strategies[i].metrics, native.strategies[i].metrics);
    assert.deepEqual(wasm.strategies[i].paired, native.strategies[i].paired);
    assert.deepEqual(wasm.strategies[i].recovery, native.strategies[i].recovery);
    assert.deepEqual(wasm.strategies[i].probes, native.strategies[i].probes);
    assert.deepEqual(wasm.strategies[i].frames, native.strategies[i].frames);
  }

  const entry = {
    scenario: item.id,
    run_id: wasm.id,
    policies: wasm.strategies.length,
    frames: wasm.strategies.reduce((n, s) => n + s.frames.length, 0),
    subnetwork_links: wasm.subnetwork_audit.subnetwork_links,
    exact_match: true,
    elapsed_seconds: +seconds.toFixed(3),
  };
  console.log(entry);
  results.push(entry);
}

const proof = {
  runtime: 'Pyodide 0.28.3, Node ' + process.version,
  python_version: py.runPython('sys.version'),
  results,
};
fs.writeFileSync(path.join(root, 'docs', 'checks', 'wasm-validation.json'), JSON.stringify(proof, null, 2) + '\n');
