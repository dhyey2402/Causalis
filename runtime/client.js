// On-demand WebAssembly CPython worker for static/offline fallback.
let worker;
let requestId = 0;
const pending = new Map();

function stop(reason) {
  if (worker) worker.terminate();
  worker = undefined;
  for (const request of pending.values()) request.reject(new Error(reason));
  pending.clear();
}

function dispatch(kind, payload, onProgress) {
  if (!worker) {
    worker = new Worker(new URL('./worker.js', import.meta.url));
    worker.onmessage = ({ data }) => {
      const request = pending.get(data.id);
      if (!request) return;
      if (data.event === 'progress') {
        request.onProgress?.(data.value);
        return;
      }
      pending.delete(data.id);
      if (data.event === 'error') request.reject(new Error(data.message));
      else request.resolve(data.value);
    };
    worker.onerror = (event) => stop(event.message || 'Simulation worker could not start.');
  }
  const id = ++requestId;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject, onProgress });
    try {
      worker.postMessage({ id, kind, payload });
    } catch (error) {
      pending.delete(id);
      reject(error);
    }
  });
}

export function browserPlan(question, selectionContext) {
  return dispatch('plan', { question, selection_context: selectionContext ?? null });
}
export function browserRun(config, onProgress, question) {
  return dispatch('run', { config, question }, onProgress);
}
export function cancelBrowserRun() {
  stop('Simulation cancelled.');
}
