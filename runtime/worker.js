// Same-origin WebAssembly CPython worker running the exact citywide Python modules.
let ready;
let queue = Promise.resolve();

function rel(path) {
  return new URL(path.replace(/^\//, ''), new URL('..', location.href)).href;
}

async function getBytes(url) {
  const response = await fetch(rel(url));
  if (!response.ok) throw new Error('Could not load ' + url + ' (' + response.status + ').');
  return new Uint8Array(await response.arrayBuffer());
}

async function getJson(url) {
  const response = await fetch(rel(url));
  if (!response.ok) throw new Error('Could not load ' + url + ' (' + response.status + ').');
  return response.json();
}

async function start() {
  importScripts(rel('runtime/python/pyodide.js'));
  const py = await loadPyodide({ indexURL: rel('runtime/python/') });
  const manifest = await getJson('runtime/manifest.json');
  py.FS.mkdirTree('/app/model');
  py.FS.mkdirTree('/app/api');
  py.FS.mkdirTree('/app/data');
  await Promise.all(
    manifest.files.map(async ({ url, path }) => {
      const bytes = await getBytes(url);
      py.FS.writeFile('/app/' + path, bytes);
    })
  );
  py.runPython(
    "import sys, json\n" +
      "sys.path.insert(0, '/app')\n" +
      "from model.citygraph import CityGraph, load_city\n" +
      "from model.city_experiment import run_citywide_experiment\n" +
      "from model.city_plan import parse_citywide_question\n" +
      "from api.traffic import fetch_traffic_snapshot\n" +
      "CITY = load_city()\n" +
      "GRAPH = CityGraph(CITY)\n"
  );
  return py;
}

async function execute({ id, kind, payload }) {
  if (!ready) ready = start().catch((error) => { ready = undefined; throw error; });
  const py = await ready;
  py.globals.set('request_json', JSON.stringify(payload));
  py.globals.set('report_progress', (completed, total, strategy, seed) =>
    postMessage({ id, event: 'progress', value: { completed, total, strategy, seed } })
  );
  try {
    const body =
      kind === 'plan'
        ? "result = parse_citywide_question(request['question'], city=CITY, selection_context=request.get('selection_context'))"
        : "snap = None\n" +
          "result = run_citywide_experiment(request['config'], city=CITY, graph=GRAPH, traffic_snapshot=snap, progress=report_progress)\n" +
          "result['question'] = request.get('question')";
    const result = py.runPython(
      "request = json.loads(request_json)\n" + body + "\njson.dumps(result, allow_nan=False)"
    );
    postMessage({ id, event: 'result', value: JSON.parse(result) });
  } finally {
    py.runPython("globals().pop('result', None); globals().pop('request', None); globals().pop('snap', None)");
  }
}

onmessage = ({ data }) => {
  queue = queue.then(() => execute(data)).catch((error) => {
    const lines = String(error.message || error).trim().split('\n');
    const detail = lines.filter((line) => line.trim()).pop() || 'Simulation failed.';
    postMessage({ id: data.id, event: 'error', message: detail });
  });
};
