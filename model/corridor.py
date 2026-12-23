"""Shared crossing vocabulary for the simulator, natural-language input and public API."""
from functools import lru_cache
import json
from pathlib import Path
import re


def load_city():
    path = Path(__file__).resolve().parents[1] / "data" / "city.json"
    return json.loads(path.read_text(encoding="utf8"))


def _key(text):
    return " ".join(re.sub(r"[\s_-]+", " ", text.strip().casefold()).split())


def bridge_catalog(city):
    """Read named physical crossings, allowing simple one-link analytic fixtures."""
    raw = city.get("selectable_bridges")
    if raw is None:
        raw = [{"id": road["id"], "name": road.get("name", road["id"]), "aliases": []}
               for road in city["links"] if road["kind"] == "bridge"]
    if not raw:
        raise ValueError("The corridor needs a selectable river crossing.")
    catalog = {}
    names = {}
    for item in raw:
        bridge_id = item["id"]
        if bridge_id in catalog:
            raise ValueError("Crossing identifiers must be unique.")
        aliases = item.get("aliases", [])
        if not isinstance(aliases, list):
            raise ValueError("Crossing aliases must be a list.")
        for term in (bridge_id, item["name"], *aliases):
            token = _key(term)
            if not token or names.setdefault(token, bridge_id) != bridge_id:
                raise ValueError("Crossing names and aliases must be unambiguous.")
        catalog[bridge_id] = {"id": bridge_id, "name": item["name"], "aliases": aliases}
    return catalog


@lru_cache(maxsize=1)
def default_catalog():
    return bridge_catalog(load_city())


def bridge_id(value, catalog):
    if isinstance(value, str):
        token = _key(value)
        for key, item in catalog.items():
            if any(_key(term) == token for term in (key, item["name"], *item["aliases"])):
                return key
    options = ", ".join(x["name"] for x in catalog.values())
    raise ValueError(f"Choose one of these crossings: {options}.")


def bridge_name(value):
    catalog = default_catalog()
    return catalog[bridge_id(value, catalog)]["name"]


def bridge_matches(text, catalog):
    words = {_key(t): item["id"] for item in catalog.values()
             for t in (item["id"], item["name"], *item["aliases"])}
    terms = [r"[\s_-]+".join(re.escape(word) for word in term.split())
             for term in sorted(words, key=len, reverse=True)]
    pattern = r"(?<!\w)(?:" + "|".join(terms) + r")(?!\w)"
    return [(m, words[_key(m.group())]) for m in re.finditer(pattern, text, re.IGNORECASE)]
