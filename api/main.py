"""FastAPI entry point for CAUSALIS — Urban Decision Intelligence & Traffic Simulation Platform (Ahmedabad)."""
from __future__ import annotations

from concurrent.futures import Future
from contextlib import asynccontextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import threading
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Path as URLPath, Query
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from api.storage import RunStore
from api.traffic import (
    IST,
    configured_traffic_provider,
    fetch_traffic_snapshot,
    fetch_weather_context,
    GraphSpatialIndex,
    load_dotenv,
)
from model.city_engine import _baseline_zone_skims
from model.city_experiment import (
    BUILD_ID,
    REPORT_VERSION,
    city_model_hash,
    digest_obj,
    run_citywide_experiment,
    validate_citywide_config,
)
from model.city_plan import parse_citywide_question
from model.citygraph import (
    AmbiguousRoadError,
    CityGraph,
    DirectionError,
    expand_aliases,
    group_named_road_stretches,
    load_city,
    normalize_text,
    resolve_stretch_between_nodes,
    valid_directions_for_links,
)

ROOT = Path(__file__).resolve().parents[1]


class PlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question: str = Field(min_length=1, max_length=1600)
    selection_context: dict[str, Any] | None = None


class StretchPreviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    from_node_id: str
    to_node_id: str
    road_name_hint: str | None = None
    direction: str | None = None


class RunInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    config: dict[str, Any] | None = None
    question: str | None = Field(default=None, min_length=1, max_length=1600)
    selection_context: dict[str, Any] | None = None


class Busy(Exception):
    pass


class InFlight:
    """Coalesce simultaneous identical jobs and bound independent CPU work."""

    def __init__(self, slots: int):
        self.jobs: dict[str, Future] = {}
        self.lock = threading.Lock()
        self.capacity = threading.BoundedSemaphore(slots)

    def execute(self, key: str, work):
        with self.lock:
            pending = self.jobs.get(key)
            owner = pending is None
            if owner:
                if not self.capacity.acquire(blocking=False):
                    raise Busy()
                pending = Future()
                self.jobs[key] = pending
        if not owner:
            return pending.result()
        try:
            value = work()
            pending.set_result(value)
            return value
        except BaseException as exc:
            pending.set_exception(exc)
            raise
        finally:
            with self.lock:
                self.jobs.pop(key)
                self.capacity.release()


def create_app(
    store: RunStore | None = None,
    simulation=None,
    slots: int | None = None,
    static_dir: str | Path | None = None,
    city_data: dict | None = None,
    traffic_fetcher=None,
    weather_fetcher=None,
) -> FastAPI:
    load_dotenv()
    store = store or RunStore()
    simulate_fn = simulation or run_citywide_experiment
    slots = int(os.getenv("CAUSALIS_SIM_SLOTS", "2")) if slots is None else slots
    if not 1 <= slots <= 32:
        raise ValueError("CAUSALIS_SIM_SLOTS must be between 1 and 32.")
    jobs = InFlight(slots)

    city = city_data if city_data is not None else load_city()
    graph = CityGraph(city)
    spatial_index_ids = {link["id"] for link in city["links"]}
    spatial_index = GraphSpatialIndex(city)
    city_sha = city.get("provenance", {}).get("city_sha256") or digest_obj({"id": city.get("id"), "links": len(city["links"])})
    model_sha = city_model_hash()
    node_by_id = {n["id"]: n for n in city["nodes"]}

    @asynccontextmanager
    async def lifespan(_app):
        store.initialize()
        zones = [graph.node_index[z["node_id"]] for z in (city.get("zones") or []) if z.get("node_id") in graph.node_index]
        if len(zones) >= 8 and len(graph.links) >= 1000:
            threading.Thread(target=lambda: _baseline_zone_skims(graph, zones), daemon=True).start()
        yield

    app = FastAPI(
        title="CAUSALIS · Urban Decision Intelligence & Traffic Simulation Platform",
        version=REPORT_VERSION,
        lifespan=lifespan,
        description="CAUSALIS Urban Decision Intelligence & Traffic Simulation Platform for citywide Ahmedabad traffic closure, diversion, and hospital access analysis over the AMC + buffer road graph.",
    )
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    @app.get("/api/map-config")
    def public_map_config():
        return JSONResponse({"publicKey": os.getenv("MAPTILER_PUBLIC_KEY", "")}, headers={"Cache-Control": "no-store"})

    @app.get("/api/health")
    def health():
        try:
            store.ping()
        except Exception as exc:
            raise HTTPException(503, "Run storage is unavailable.") from exc
        return {
            "status": "ok",
            "version": REPORT_VERSION,
            "build_id": BUILD_ID,
            "dataset_version": city.get("dataset_version", "unknown"),
            "storage": store.backend,
            "traffic_provider": configured_traffic_provider(),
            "agents": "deterministic",
            "graph": {
                "nodes": len(city["nodes"]),
                "links": len(city["links"]),
                "hospitals": len(city.get("hospitals") or []),
                "zones": len(city.get("zones") or []),
                "turn_restrictions": len(city.get("turn_restrictions") or []),
            },
        }

    @app.get("/api/city")
    def get_city():
        return JSONResponse(city)

    @app.get("/api/examples")
    def get_examples():
        ex_path = ROOT / "data" / "ahmedabad" / "historical_examples.json"
        if not ex_path.is_file():
            return {"examples": []}
        return json.loads(ex_path.read_text(encoding="utf8"))

    @app.get("/api/search")
    def search(q: str = Query(min_length=1, max_length=120)):
        stretches = group_named_road_stretches(city, q)
        variants = expand_aliases(q)
        places_hit = [
            p for p in (city.get("places") or [])
            if any(v in normalize_text(f"{p.get('name','')} {p.get('name_gu','')}") for v in variants)
        ][:12]
        hospitals_hit = [
            h for h in (city.get("hospitals") or [])
            if any(v in normalize_text(f"{h.get('name','')} {h.get('name_gu','')}") for v in variants)
        ][:10]
        return {"query": q, "roads": stretches[:16], "places": places_hit, "hospitals": hospitals_hit}

    @app.post("/api/stretch-preview")
    def stretch_preview(body: StretchPreviewInput):
        try:
            indices = resolve_stretch_between_nodes(
                city, body.from_node_id, body.to_node_id, preferred_name=body.road_name_hint
            )
            links = [city["links"][i] for i in indices]
            dir_info = valid_directions_for_links(links, node_by_id)
            return {
                "link_ids": [l["id"] for l in links],
                "link_names": list(dict.fromkeys(l.get("name", "Unnamed road") for l in links)),
                "length_km": round(sum(float(l["length_km"]) for l in links), 3),
                "segment_count": len(links),
                "valid_directions": dir_info["valid_choices"],
                "is_one_way": dir_info["is_one_way"],
            }
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/traffic/status")
    def traffic_status(
        date_ist: str | None = None,
        time_ist: str | None = None,
        provider: str | None = None,
        link_ids: str | None = None,
        target_only: bool = False,
    ):
        dt_ist = datetime.now(IST)
        if date_ist and time_ist:
            try:
                dt_ist = datetime.strptime(f"{date_ist} {time_ist}", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
            except ValueError as exc:
                raise HTTPException(422, "Invalid date_ist or time_ist.") from exc
        targets = [x for x in (link_ids or "").split(",") if x]
        kw = {"spatial_index": spatial_index, "target_dt_ist": dt_ist, "target_link_ids": targets}
        if len(targets) > 1000 or (provider and provider not in ("auto","here","tomtom","modeled","mappls")):
            raise HTTPException(422,"Unsupported provider or too many target IDs.")
        if target_only:
            if not targets or any(t not in spatial_index_ids for t in targets):
                raise HTTPException(422, "Target-only traffic check needs a mapped link ID.")
            kw["target_only"] = True
        if provider:
            kw["provider_override"] = provider
        if traffic_fetcher is not None:
            kw["fetcher"] = traffic_fetcher
        snap = fetch_traffic_snapshot(city, **kw)
        w_kw = {"fetcher": weather_fetcher} if weather_fetcher is not None else {}
        weather = None if target_only else fetch_weather_context(dt_ist, **w_kw)
        return {"traffic": snap, "weather": weather}

    @app.post("/api/plan")
    def plan_question(body: PlanInput):
        try:
            return parse_citywide_question(body.question, city=city, selection_context=body.selection_context)
        except DirectionError as exc:
            raise HTTPException(422, {"message": str(exc), "valid_directions": exc.valid_choices}) from exc
        except AmbiguousRoadError as exc:
            return {"status": "needs_disambiguation", "message": str(exc), "candidates": exc.candidates}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/runs")
    def run_sim(body: RunInput):
        if body.config is None and body.question is None:
            raise HTTPException(422, "Provide a scenario configuration or natural-language question.")
        if body.config is not None:
            raw_cfg = body.config
        else:
            try:
                parsed = parse_citywide_question(body.question or "", city=city, selection_context=body.selection_context)
            except DirectionError as exc:
                raise HTTPException(422, {"message": str(exc), "valid_directions": exc.valid_choices}) from exc
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            if parsed.get("status") != "resolved":
                raise HTTPException(422, parsed)
            raw_cfg = parsed["config"]

        try:
            cfg = validate_citywide_config(raw_cfg, city=city)
        except DirectionError as exc:
            raise HTTPException(422, {"message": str(exc), "valid_directions": exc.valid_choices}) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

        clean_cfg = {k: v for k, v in cfg.items() if not k.startswith("_")}
        target_dt = datetime.fromisoformat(cfg["_window"]["start_dt_iso"])

        t_kw = {
            "target_link_ids": clean_cfg["closed_link_ids"],
            "target_dt_ist": target_dt,
            "provider_override": clean_cfg.get("traffic_provider") if clean_cfg.get("traffic_provider") != "auto" else None,
            "spatial_index": spatial_index,
        }
        if traffic_fetcher is not None:
            t_kw["fetcher"] = traffic_fetcher
        traffic_snap = fetch_traffic_snapshot(city, **t_kw)
        w_kw = {"fetcher": weather_fetcher} if weather_fetcher is not None else {}
        weather_ctx = fetch_weather_context(target_dt, **w_kw)

        snap_fp = digest_obj({
            "classification": traffic_snap.get("data_classification"),
            "status": traffic_snap.get("status"),
            "fallback": traffic_snap.get("fallback_reason"),
            "weather": weather_ctx,
            "provider": traffic_snap.get("provider"),
            "matched_links": traffic_snap.get("matched_links", {}),
            "snapshot_retrieval": traffic_snap.get("queried_at_ist") if traffic_snap.get("matched_links") else None,

            "snapshot_age": traffic_snap.get("age_seconds"),

            "diurnal_factor": traffic_snap.get("diurnal_factor"),
        })
        cache_key = digest_obj([REPORT_VERSION, city_sha, model_sha, clean_cfg, snap_fp])

        def compute():
            existing = store.get_experiment(cache_key)
            if existing is not None:
                return {**existing, "cache_status": "exact_cache_hit"}
            report = simulate_fn(
                clean_cfg,
                city=city,
                graph=graph,
                traffic_snapshot=traffic_snap,
                weather_context=weather_ctx,
            )
            report["question"] = body.question
            if not traffic_snap.get("matched_links"):
                store.put_experiment(cache_key, report)
            return {**report, "cache_status": "computed"}

        existing = store.get_experiment(cache_key)
        if existing is not None:
            return {**existing, "cache_status": "exact_cache_hit"}

        try:
            return jobs.execute(cache_key, compute)
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc
        except Busy as exc:
            raise HTTPException(429, "Simulation slots are busy. Retry shortly.", headers={"Retry-After": "4"}) from exc

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: Annotated[str, URLPath(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_.:-]+$")]):
        report = store.get_report(run_id)
        if report is None:
            raise HTTPException(404, "This run ID was not found.")
        return report

    @app.get("/ahmedabad-map")
    @app.get("/ahmedabad-map/")
    def redirect_legacy_map():
        return RedirectResponse(url="/", status_code=302)

    assets = Path(static_dir) if static_dir else ROOT / "dist"
    if assets.is_dir() and (assets / "index.html").is_file():
        app.mount("/", StaticFiles(directory=assets, html=True), name="dashboard")
    return app


app = create_app()
