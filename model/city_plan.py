"""IST natural-language scenario compiler and grounded explanation generator for citywide Ahmedabad."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import re

from api.traffic import IST
from .city_experiment import validate_citywide_config
from .citygraph import (
    AmbiguousRoadError,
    DirectionError,
    group_named_road_stretches,
    load_city,
    normalize_direction_token,
    normalize_text,
    resolve_direction_arcs,
)

WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

RAIN_KEYWORDS = {
    "dry": 0.0,
    "no rain": 0.0,
    "light rain": 15.0,
    "moderate rain": 35.0,
    "heavy rain": 65.0,
    "heavy rainfall": 65.0,
    "extreme rain": 95.0,
}


def _parse_clock(raw_h: str, raw_m: str | None, ampm: str | None) -> tuple[int, int]:
    h = int(raw_h)
    m = int(raw_m or "0")
    if ampm:
        ap = ampm.lower()
        if ap == "pm" and h < 12:
            h += 12
        elif ap == "am" and h == 12:
            h = 0
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"Invalid IST time {raw_h}:{raw_m or '00'}.")
    return h, m


def resolve_ist_date(text: str, *, now_ist: datetime | None = None) -> tuple[date, str]:
    now = (now_ist or datetime.now(IST)).astimezone(IST)
    today = now.date()
    low = text.lower()

    # 1. ISO date YYYY-MM-DD
    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", low)
    if m:
        d = date(int(m[1]), int(m[2]), int(m[3]))
        return d, f"Explicit date {d.isoformat()} (IST)"

    # 2. DD Month YYYY or Month DD, YYYY
    month_pat = "|".join(MONTHS)
    m = re.search(rf"\b(\d{{1,2}})\s+({month_pat})\s*,?\s*(\d{{4}})\b", low)
    if m:
        d = date(int(m[3]), MONTHS[m[2]], int(m[1]))
        return d, f"Explicit date {d.strftime('%d %b %Y')} (IST)"
    m = re.search(rf"\b({month_pat})\s+(\d{{1,2}})\s*,?\s*(\d{{4}})\b", low)
    if m:
        d = date(int(m[3]), MONTHS[m[1]], int(m[2]))
        return d, f"Explicit date {d.strftime('%d %b %Y')} (IST)"

    # 3. DD/MM/YYYY
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", low)
    if m:
        d = date(int(m[3]), int(m[2]), int(m[1]))
        return d, f"Explicit date {d.isoformat()} (IST)"

    # 4. Relative words
    if re.search(r"\b(today|tonight)\b", low):
        return today, f"Resolved 'today' to {today.strftime('%A, %d %b %Y')} (IST)"
    if re.search(r"\btomorrow\b", low):
        d = today + timedelta(days=1)
        return d, f"Resolved 'tomorrow' to {d.strftime('%A, %d %b %Y')} (IST)"

    wd_pat = "|".join(WEEKDAYS)
    m = re.search(rf"\b(this|next)?\s*({wd_pat})\b", low)
    if m:
        qual = (m[1] or "").strip()
        target_wd = WEEKDAYS[m[2]]
        delta = (target_wd - today.weekday()) % 7
        if delta == 0:
            delta = 7
        d = today + timedelta(days=delta)
        phrase = f"{qual} {m[2]}".strip()
        return d, f"Resolved '{phrase}' to upcoming {d.strftime('%A, %d %b %Y')} (IST)"

    return today, f"Defaulted to today {today.strftime('%A, %d %b %Y')} (IST)"


def resolve_ist_time_window(text: str) -> tuple[str, int, str]:
    low = re.sub(r"[–—]", "-", text.lower())
    # Strip explicit calendar dates so YYYY-MM-DD hyphens (e.g. "2025-12-04") are never parsed as HH-MM ranges
    low = re.sub(r"\b\d{4}-\d{1,2}-\d{1,2}\b", " ", low)
    low = re.sub(r"\b\d{1,2}/\d{1,2}/\d{4}\b", " ", low)

    # Range: from 5:30 PM to 7:30 PM / 17:30 - 19:30 (require colon or am/pm on at least one endpoint)
    tp = r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?"
    for m in re.finditer(rf"(?:from\s+)?{tp}\s*(?:to|-|until|till)\s*{tp}", low):
        if not (m[2] or m[3] or m[5] or m[6]):
            continue
        sh, sm = _parse_clock(m[1], m[2], m[3])
        eh, em = _parse_clock(m[4], m[5], m[6])
        if not m[6] and m[3] == "pm" and eh < 12 and eh <= sh:
            eh += 12
        start_mins = sh * 60 + sm
        end_mins = eh * 60 + em
        dur = end_mins - start_mins
        if dur <= 0:
            dur += 24 * 60
        if not 15 <= dur <= 360:
            raise ValueError(f"Closure duration ({dur} min) must be between 15 and 360 minutes.")
        start_str = f"{sh:02d}:{sm:02d}"
        return start_str, dur, f"Resolved time window {start_str}–{eh:02d}:{em:02d} IST ({dur} min)"

    # Explicit start + duration
    dur = None
    dm = re.search(r"\bfor\s+(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?)\b", low)
    if dm:
        val = float(dm[1])
        dur = int(round(val * 60 if dm[2].startswith("h") else val))
    sm_match = re.search(rf"\b(?:at|from|starting)\s+{tp}\b", low)
    if sm_match:
        sh, sm = _parse_clock(sm_match[1], sm_match[2], sm_match[3])
        start_str = f"{sh:02d}:{sm:02d}"
        final_dur = dur or 120
        return start_str, final_dur, f"Resolved start {start_str} IST for {final_dur} min"

    final_dur = dur or 120
    return "17:30", final_dur, f"Defaulted start to 17:30 IST for {final_dur} min"


def extract_hospital_id(text: str, city: dict, selected_hospital_id: str | None) -> str | None:
    low = normalize_text(text)
    if "selected hospital" in low or "my hospital" in low:
        return selected_hospital_id
    if "nearest hospital" in low:
        return None
    # Avoid selecting a hospital because it shares a word with a road.
    matches = {h["node_id"] for h in city.get("hospitals", [])
               if (name := normalize_text(h.get("name", ""))) and len(name)>4
               and f" {name} " in f" {low} "}
    if len(matches)>1:
        raise ValueError("Multiple hospitals match. Pick the exact target in the hospital selector.")
    if not matches and re.search(r"\bto (?:the )?[a-z]+(?: [a-z]+){0,3} hospital\b",low) and not selected_hospital_id:
        raise ValueError("Pick the named hospital in the hospital selector or specify nearest hospital.")
    return next(iter(matches),selected_hospital_id)


def parse_citywide_question(
    question: str,
    *,
    city: dict | None = None,
    selection_context: dict | None = None,
    now_ist: datetime | None = None,
) -> dict:
    """Compile a citywide natural-language closure prompt into a typed scenario or disambiguation response."""
    if not isinstance(question, str) or not question.strip():
        raise ValueError("Enter a closure question or select a road on the map.")
    city = load_city() if city is None else city
    sel_ctx = selection_context or {}
    low = normalize_text(question)

    # 1. Direction extraction
    req_dir = None
    dir_match = re.search(r"\b(northbound|southbound|eastbound|westbound|nb|sb|eb|wb|both directions|two way)\b", low)
    if dir_match:
        req_dir = normalize_direction_token(dir_match[1])

    # 2. Date & time window in IST
    closure_date, date_note = resolve_ist_date(question, now_ist=now_ist)
    start_time_ist, duration_min, time_note = resolve_ist_time_window(question)

    # 3. Rain, demand, seed, replications
    rain_mm_h = 0.0
    rm = re.search(r"(\d+(?:\.\d+)?)\s*mm\s*/?\s*(?:h|hr|hour)", low)
    if rm:
        rain_mm_h = float(rm[1])
    else:
        for kw, val in RAIN_KEYWORDS.items():
            if kw in low:
                rain_mm_h = val
                break

    demand_scale = 1.0
    dm = re.search(r"(\d+(?:\.\d+)?)\s*x\s*(?:normal\s+)?demand|demand\s*(?:at|of|=)?\s*(\d+(?:\.\d+)?)\s*x", low)
    if dm:
        demand_scale = float(dm[1] or dm[2])

    hosp_id = extract_hospital_id(question, city, sel_ctx.get("hospital_id"))

    base_cfg = {
        "closure_date": closure_date.isoformat(),
        "start_time_ist": start_time_ist,
        "duration_min": duration_min,
        "rain_mm_h": rain_mm_h,
        "demand_scale": demand_scale,
        "seed": int(sel_ctx.get("seed", 2026)),
        "replications": int(sel_ctx.get("replications", 1)),
        "od_origin_id": sel_ctx.get("od_origin_id"),
        "od_dest_id": sel_ctx.get("od_dest_id"),
        "hospital_id": hosp_id,
        "direction": req_dir or sel_ctx.get("direction") or "both",
    }

    # 4. Road / stretch resolution
    uses_map_selection = bool(
        re.search(r"\b(these two junctions|this road|selected road|selected stretch|this bridge|this carriageway)\b", low)
        and (sel_ctx.get("closed_link_ids") or (sel_ctx.get("from_node_id") and sel_ctx.get("to_node_id")))
    )

    # Extract explicit road name phrase if present
    road_phrase = None
    rp = re.search(
        r"(?:close|closing|shut|shutting|block|blocking)\s+(?:the\s+)?(?:(?:northbound|southbound|eastbound|westbound|nb|sb|eb|wb)\s+)?(?:carriageway\s+of\s+|lanes?\s+of\s+)?([a-z0-9.\s'-]+?)(?=\s+(?:between|from|next|this|today|tomorrow|on|for|at|during|in|which|\?|$))",
        question,
        re.IGNORECASE,
    )
    if rp:
        cand = rp[1].strip(" .,-?")
        if cand and cand.lower() not in ("it", "this", "this road", "selected road", "the road", "carriageway", "the carriageway"):
            road_phrase = cand

    if uses_map_selection and (not road_phrase or sel_ctx.get("from_node_id") or sel_ctx.get("closed_link_ids")):
        merged = {**base_cfg}
        if sel_ctx.get("closed_link_ids"):
            merged["closed_link_ids"] = sel_ctx["closed_link_ids"]
        if sel_ctx.get("from_node_id") and sel_ctx.get("to_node_id"):
            merged["from_node_id"] = sel_ctx["from_node_id"]
            merged["to_node_id"] = sel_ctx["to_node_id"]
        if road_phrase:
            merged["road_name_hint"] = road_phrase
        try:
            validated = validate_citywide_config(merged, city=city)
            validated.pop("_selection", None)
            validated.pop("_window", None)
            return {
                "status": "resolved",
                "config": validated,
                "assumptions": [date_note, time_note, "Used the junctions/road currently selected on the map."],
                "candidates": [],
            }
        except DirectionError as exc:
            return {
                "status": "invalid_direction",
                "error": str(exc),
                "valid_directions": exc.valid_choices,
                "assumptions": [date_note, time_note],
            }

    if not road_phrase:
        raise ValueError("Name a road or bridge in Ahmedabad (for example, 'SG Highway' or 'Subhash Bridge') or select a road/junction pair on the map first.")

    stretches = group_named_road_stretches(city, road_phrase)
    if not stretches:
        raise ValueError(f"Road or bridge '{road_phrase}' was not found in the Ahmedabad city graph. Search or click the road directly on the map.")

    # Filter stretches by requested direction if given
    nodes_by_id = {n["id"]: n for n in city["nodes"]}
    links = city["links"]
    if req_dir and req_dir != "both":
        dir_filtered = []
        for st in stretches:
            try:
                resolve_direction_arcs(st["link_indices"], req_dir, links, nodes_by_id)
                dir_filtered.append(st)
            except DirectionError:
                continue
        if not dir_filtered:
            all_valid = sorted({d for st in stretches for d in st["valid_directions"]})
            raise DirectionError(
                f"'{road_phrase}' does not carry legal {req_dir} travel in the matched carriageway(s). Valid directions: {', '.join(all_valid)}.",
                valid_choices=all_valid,
            )
        stretches = dir_filtered

    # If multiple distinct stretches exist OR a single long road > 4 km without clicked endpoints, ask user to disambiguate or click 2 endpoints!
    if len(stretches) > 1 or (stretches[0]["length_km"] > 4.0 and not (sel_ctx.get("from_node_id") and sel_ctx.get("to_node_id"))):
        return {
            "status": "needs_disambiguation",
            "road_query": road_phrase,
            "requested_direction": req_dir,
            "draft_config": base_cfg,
            "assumptions": [date_note, time_note],
            "candidates": stretches[:12],
            "message": (
                f"'{road_phrase}' spans {len(stretches)} candidate carriageway stretch(es) up to {stretches[0]['length_km']} km. "
                "Pick a candidate stretch below or click Start and End junctions directly on the map."
            ),
        }

    # Unambiguous single stretch <= 4 km (like Subhash Bridge, Nehru Bridge, or a short street)
    chosen = stretches[0]
    validated = validate_citywide_config({**base_cfg, "closed_link_ids": chosen["link_ids"]}, city=city)
    validated.pop("_selection", None)
    validated.pop("_window", None)
    return {
        "status": "resolved",
        "config": validated,
        "assumptions": [date_note, time_note, f"Matched '{chosen['label']}' ({chosen['length_km']} km, {chosen['segment_count']} segments)."],
        "candidates": [chosen],
    }
