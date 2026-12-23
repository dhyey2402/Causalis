"""Verify the extracted CAUSALIS release and launch the Urban Decision Intelligence & Traffic Simulation Platform."""
from __future__ import annotations

import argparse
from functools import partial
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser

ROOT = Path(__file__).resolve().parent


class StaticNoCacheHandler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def verify_release_files() -> None:
    required = [
        ROOT / "dist" / "index.html",
        ROOT / "data" / "city.json",
        ROOT / "model" / "citygraph.py",
        ROOT / "model" / "city_engine.py",
        ROOT / "model" / "city_experiment.py",
        ROOT / "model" / "city_plan.py",
        ROOT / "api" / "main.py",
    ]
    missing = [str(p.relative_to(ROOT)) for p in required if not p.is_file()]
    if missing:
        raise SystemExit("Missing required release files: " + ", ".join(missing))

    manifest_path = ROOT / "CHECKSUMS.sha256"
    if manifest_path.is_file():
        for line in manifest_path.read_text(encoding="utf8").splitlines():
            line = line.strip()
            if not line:
                continue
            expected, name = line.split("  ", 1)
            target = ROOT / name
            if not target.is_file():
                raise SystemExit(f"Release check failed: missing {name}. Extract the entire ZIP into a fresh folder.")
            if hashlib.sha256(target.read_bytes()).hexdigest() != expected:
                raise SystemExit(f"Release check failed: modified file {name}.")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def has_backend_deps() -> bool:
    return all(importlib.util.find_spec(pkg) is not None for pkg in ("fastapi", "uvicorn", "pydantic"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true", help="Do not open a web browser automatically.")
    parser.add_argument("--static-only", action="store_true", help="Serve built static/WASM dashboard without FastAPI.")
    parser.add_argument("--port", type=int, default=0, help="Bind port (default: auto-select free port).")
    args = parser.parse_args()

    verify_release_files()
    port = args.port or free_port()
    url = f"http://127.0.0.1:{port}/"

    if not args.static_only and has_backend_deps():
        print(f"Starting CAUSALIS — Urban Decision Intelligence & Traffic Simulation Platform (FastAPI backend + SQLite) on {url}", flush=True)
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "api.main:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=str(ROOT),
        )
        try:
            ready = False
            for _ in range(400):
                if proc.poll() is not None:
                    raise SystemExit(f"Backend exited unexpectedly with status {proc.returncode}.")
                try:
                    with urllib.request.urlopen(url + "api/health", timeout=1) as resp:
                        if resp.status == 200:
                            ready = True
                            break
                except Exception:
                    time.sleep(0.15)
            if not ready:
                raise SystemExit("Backend did not pass /api/health within timeout.")
            print("CAUSALIS ready at: " + url, flush=True)
            if not args.no_browser:
                webbrowser.open(url)
            proc.wait()
        except KeyboardInterrupt:
            pass
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        return

    if not args.static_only:
        print(
            "Note: fastapi/uvicorn not installed in this Python interpreter; "
            "starting static WebAssembly fallback (install requirements.txt for persistent DB and live traffic adapters).",
            flush=True,
        )
    handler = partial(StaticNoCacheHandler, directory=str(ROOT / "dist"))
    with ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        print("CAUSALIS ready at: " + url, flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
