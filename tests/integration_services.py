"""Optional acceptance checks against a real local LLM and PostgreSQL.

`annotate` records measurement-linked roles on an existing experiment. `database`
uses an existing PostgreSQL test database and restarts the HTTP application.
Unit-test discovery deliberately does not start either external service.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import error, parse, request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
HTTP = request.build_opener(request.ProxyHandler({}))
QUESTION = ("What if we close Nehru Bridge in Ahmedabad for six hours during heavy rainfall? "
            "How will traffic, ambulance response times, hospital access, and flood evacuation be affected?")


def compact(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("utf8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def call(url, obj=None, timeout=180):
    payload = None if obj is None else compact(obj)
    req = request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with HTTP.open(req, timeout=timeout) as reply:
            return json.load(reply)
    except error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} for {url}: {exc.read(600).decode(errors='replace')}") from exc


def json_pointer(document, pointer):
    value = document
    for token in pointer.lstrip("/").split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        value = value[int(key)] if isinstance(value, list) else value[key]
    return value


@contextlib.contextmanager
def receipts():
    """Pass the real HTTP calls to a loopback LLM and record small response receipts."""
    target = os.environ.get("CAUSALIS_LLM_BASE_URL", "").rstrip("/")
    if parse.urlparse(target).hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("The inference acceptance check requires an explicit loopback CAUSALIS_LLM_BASE_URL.")
    log = []

    class Relay(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            payload = self.rfile.read(int(self.headers["Content-Length"]))
            original = json.loads(payload)
            headers = {"Content-Type": "application/json"}
            if self.headers.get("Authorization"):
                headers["Authorization"] = self.headers["Authorization"]
            req = request.Request(target + "/chat/completions", data=payload, headers=headers)
            try:
                with HTTP.open(req, timeout=60) as reply:
                    body = reply.read()
                    status = reply.status
            except error.HTTPError as exc:
                body, status = exc.read(), exc.code
            response = json.loads(body)
            message = (response.get("choices") or [{}])[0].get("message", {})
            tools = original.get("tools", [])
            schema = original.get("response_format", {}).get("json_schema", {})
            action = schema.get("name") or (tools[0]["function"]["name"] if tools else None)
            tool_calls = message.get("tool_calls", [])
            generated = tool_calls[0]["function"]["arguments"] if tool_calls else message.get("content")
            try:
                choice = json.loads(generated).get("choice")
            except (ValueError, AttributeError, TypeError):
                choice = None
            log.append({"operation": action, "provider_status": status,
                        "completion_id": response.get("id"), "model": response.get("model"),
                        "selected_id": choice, "usage": response.get("usage"),
                        "request_sha256": digest(payload), "response_sha256": digest(body)})
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    relay = ThreadingHTTPServer(("127.0.0.1", 0), Relay)
    thread = threading.Thread(target=relay.serve_forever, daemon=True)
    thread.start()
    key = "CAUSALIS_LLM_BASE_URL"
    previous = os.environ.get(key)
    os.environ[key] = f"http://127.0.0.1:{relay.server_port}/v1"
    try:
        yield log
    finally:
        if previous is None:
            del os.environ[key]
        else:
            os.environ[key] = previous
        relay.shutdown()
        relay.server_close()
        thread.join()


def annotate(args):
    from model.plan import assess
    report = json.loads(args.input.read_text(encoding="utf8"))
    question = args.question or report.get("question") or QUESTION
    with receipts() as log:
        agents = assess(report, question, use_llm=True)
    by_operation = {receipt["operation"]: receipt for receipt in log}
    if set(by_operation) != {"select_planner", "select_critic", "select_explainer"}:
        raise RuntimeError("The provider did not receive all three role requests.")
    for name, role in agents["roles"].items():
        observed = by_operation["select_" + name]
        if role["mode"] == "llm-assisted" and (observed["provider_status"] != 200 or
                role["selection"] != observed["selected_id"] or not observed["completion_id"]):
            raise RuntimeError(f"Unverified generated selection for {name}")
    for fact in [*agents["evidence"], *agents.get("mechanism_checks", [])]:
        for field in fact["refs"]:
            json_pointer(report, field)
    report_payload = {k: v for k, v in report.items() if k != "agents"}
    with args.weights.open("rb") as stream:
        weight_sha = hashlib.file_digest(stream, "sha256").hexdigest()
    provider = {"model_repository": args.repository, "revision": args.revision,
                "weights_sha256": weight_sha, "weights_file": args.weights.name, "runtime": args.runtime}
    metadata = {"provider": provider, "mode": agents["mode"], "actual_calls": len(log),
                "accepted_roles": [r for r, info in agents["roles"].items() if info["mode"] == "llm-assisted"],
                "execution": "Loopback CPU inference on a previously executed simulation report."}
    return {"type": "archived_local_inference", "simulation_id": report["id"], "report_id": report["id"], "config": report["config"],
            "model_sha256": report["provenance"]["model_sha256"], "city_sha256": report["provenance"]["city_sha256"],
            "report_without_agents_sha256": digest(compact(report_payload)),
            "agent_code_sha256": digest((ROOT / "model" / "plan.py").read_bytes()), "question": question,
            "provenance": metadata, "receipts": log, "agents": agents}


def verify(args):
    """Check bindings, every cited value and the accepted role receipts offline."""
    from model.experiment import identity, load_city, model_hash, validate_config
    from model.plan import assess
    report = json.loads(args.input.read_text(encoding="utf8"))
    review = json.loads(args.review.read_text(encoding="utf8"))
    simulation_id, city_sha = identity(validate_config(report["config"]), load_city())
    if (simulation_id != report["id"] or city_sha != report["provenance"]["city_sha256"] or
            model_hash() != report["provenance"]["model_sha256"]):
        raise ValueError("The recorded scenario does not match the current city and simulation source")
    expected = {
        "simulation_id": report["id"], "config": report["config"],
        "model_sha256": report["provenance"]["model_sha256"], "city_sha256": report["provenance"]["city_sha256"],
        "agent_code_sha256": digest((ROOT / "model" / "plan.py").read_bytes()),
        "report_without_agents_sha256": digest(compact({k: v for k, v in report.items() if k != "agents"})),
    }
    for key, value in expected.items():
        if review.get(key) != value:
            raise ValueError(f"Archived review mismatch: {key}")
    agents = review["agents"]
    offline = assess(report, review["question"], use_llm=False)
    for key in ("planner", "critic"):
        if sorted(agents[key]) != sorted(offline[key]):
            raise ValueError(f"Archived {key} text differs from the current validated catalog")
    if agents["explainer"] != [fact["text"] for fact in agents["evidence"]]:
        raise ValueError("The explanation contains text outside the referenced evidence catalog")
    lookup = {f["id"]: f for f in offline["evidence"]}
    if set(lookup) != {f["id"] for f in agents["evidence"]}:
        raise ValueError("Referenced metric coverage differs from the engine's evidence catalog")
    for fact in agents["evidence"]:
        if fact != lookup[fact["id"]]:
            raise ValueError(f"Archived evidence mismatch: {fact['id']}")
        for path in fact["refs"]:
            json_pointer(report, path)
    checks = agents.get("mechanism_checks", [])
    if checks != offline.get("mechanism_checks", []):
        raise ValueError("The archived matched-seed mechanism checks disagree with the simulation")
    for check in checks:
        for path in check["refs"]:
            json_pointer(report, path)
    receipts_by_role = {entry["operation"]: entry for entry in review["receipts"]}
    if (len(receipts_by_role) != 3 or len(review["receipts"]) != 3
            or review["provenance"]["actual_calls"] != 3):
        raise ValueError("Incomplete provider receipt coverage")
    for name, role in agents["roles"].items():
        entry = receipts_by_role["select_" + name]
        if role["mode"] == "llm-assisted" and (entry["provider_status"] != 200 or not entry["completion_id"]
                or role["selection"] != entry["selected_id"] or not entry["usage"]["completion_tokens"]):
            raise ValueError(f"Unverified role selection: {name}")
    pointers = [path for row in [*lookup.values(), *checks] for path in row["refs"]]
    return {"simulation_id": report["id"], "city": report["provenance"]["city"],
            "model_sha256": expected["model_sha256"], "city_sha256": city_sha,
            "agent_code_sha256": expected["agent_code_sha256"], "actual_calls": len(review["receipts"]),
            "binding_matches": True, "evidence_facts": len(lookup),
            "mechanism_checks": len(checks), "metric_pointers": len(pointers), "distinct_pointers": len(set(pointers)),
            "accepted_roles": review["provenance"]["accepted_roles"]}


@contextlib.contextmanager
def application():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen([sys.executable, "-m", "uvicorn", "api.main:app", "--host", "127.0.0.1",
                                "--port", str(port), "--log-level", "warning"], cwd=ROOT)
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError(f"Uvicorn exited with status {process.returncode}")
            try:
                health = call(base + "/api/health", timeout=1)
                break
            except (OSError, RuntimeError):
                time.sleep(.1)
        else:
            raise TimeoutError("API health check failed")
        yield base, health
    finally:
        process.terminate()
        try:
            process.wait(8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def database(args):
    import psycopg
    from model.corridor import bridge_catalog
    url = os.environ.get("DATABASE_URL", "")
    if parse.urlparse(url).scheme not in {"postgresql", "postgres"}:
        raise ValueError("Set DATABASE_URL to an existing PostgreSQL test database for this write check.")
    with psycopg.connect(url) as conn:
        version = conn.execute("SHOW server_version").fetchone()[0]
    with application() as (base, health):
        plan = call(base + "/api/plan", {"question": QUESTION})
        cfg = {**plan["config"], "replications": 2, "seed": args.seed}
        network = json.loads((ROOT / "data" / "city.json").read_text(encoding="utf8"))
        selected_bridge = bridge_catalog(network).get(cfg["bridge"])
        if selected_bridge is None or "nehru" not in selected_bridge["name"].casefold():
            raise RuntimeError("The planner did not select Nehru Bridge in the current network")
        body = {"config": cfg, "question": QUESTION}
        report = call(base + "/api/runs", body)
        fetched = call(base + "/api/runs/" + report["id"])
    with application() as (base, _):
        restored = call(base + "/api/runs/" + report["id"])
        repeated = call(base + "/api/runs", body)
    if any(compact(report) != compact(value) for value in (fetched, restored, repeated)):
        raise RuntimeError("Report changed across a persistence or restart boundary")
    city = report["provenance"]["city"]
    if "ahmedabad" not in city.lower() or report["config"] != cfg or cfg["closure_hours"] != 6:
        raise RuntimeError("The report does not describe the requested Ahmedabad scenario")
    with psycopg.connect(url) as conn:
        row = conn.execute("""SELECT e.payload, r.payload FROM causalis_experiments e
            JOIN causalis_reviews r ON r.base_id=e.base_id WHERE r.id=%s""", (report["id"],)).fetchone()
    if row is None or health.get("storage") != "postgresql":
        raise RuntimeError("Missing PostgreSQL experiment or review")
    stored_base, stored_review = (json.loads(zlib.decompress(data)) for data in row)
    if compact({**stored_base, **stored_review}) != compact(report):
        raise RuntimeError("Direct database read disagrees with the HTTP response")
    if len(report["strategies"]) != 4 or not all(len(s["replicates"]) == 2 for s in report["strategies"]):
        raise RuntimeError("A requested policy or seed is missing")
    role_modes = {key: value["mode"] for key, value in report["agents"]["roles"].items()}
    if args.require_llm and (plan["mode"] != "llm-assisted" or set(role_modes.values()) != {"llm-assisted"}):
        raise RuntimeError(f"Provider fallback detected. Plan {plan['mode']}, roles {role_modes}.")
    return {"postgres_version": version, "api_health": health, "plan_mode": plan["mode"], "city": city,
            "run_id": report["id"], "config": cfg, "policies": [s["id"] for s in report["strategies"]],
            "roles": report["agents"]["roles"], "equal_after_restart": True, "equal_via_direct_sql": True,
            "immutable_post_retry": True,
            "stored_bytes": {"experiment": len(row[0]), "review": len(row[1])},
            "report_sha256": digest(compact(report))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    annotation = sub.add_parser("annotate", help="Run and record the three roles on an executed report")
    annotation.add_argument("--input", type=Path, required=True)
    annotation.add_argument("--weights", type=Path, required=True)
    annotation.add_argument("--repository", required=True)
    annotation.add_argument("--revision", required=True)
    annotation.add_argument("--runtime", required=True)
    annotation.add_argument("--question", help="Optional focus question. Defaults to the archived scenario question.")
    persistence = sub.add_parser("database", help="Save and retrieve an actual API run across an application restart")
    persistence.add_argument("--seed", type=int, default=61024)
    persistence.add_argument("--require-llm", action="store_true")
    verification = sub.add_parser("verify", help="Verify binding, role receipts and numerical citations offline")
    verification.add_argument("--input", type=Path, required=True)
    verification.add_argument("--review", type=Path, required=True)
    for command in (annotation, persistence, verification):
        command.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = {"annotate": annotate, "database": database, "verify": verify}[args.command](args)
    content = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(content, encoding="utf8")
    else:
        print(content, end="")


if __name__ == "__main__":
    main()
