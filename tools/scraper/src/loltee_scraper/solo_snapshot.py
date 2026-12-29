"""Solo publication and recovery contract. Also used on runners without Playwright."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timedelta
from typing import Any, Sequence
from urllib.parse import parse_qs, urlsplit

from .config import DEFAULT_LANES, SUPPORTED_REGIONS, SUPPORTED_TIERS, WINDOW_PATCH_QUERY_VALUES
from .difficulty_scoring import HALF_LIFE_DAYS, MIN_HISTORY_SAMPLES, RETENTION_DAYS
from .ranked_season import ACTIVE_SEASON, LEGACY_YEAR, RankedSeason

ALLOWED_TIERS = {"S+", "S", "S-", "A+", "A", "A-", "B+"}
MIN_PICK_RATE = 1.0
DIFFICULTY_METHOD = "lane_relative_robust_recency_mastery_gap_pct_tertiles_v2"
OUTLIER_METHOD = "median_mad_3sigma_winsorization"
RANK_MODE = "original_rank_plus_filtered_rank"
DIFFICULTY_COLORS = {"easy": "#5BC0FF", "medium": "#FFD54F", "hard": "#FF5A5F"}
DIFFICULTY_ORDER = {"easy": 1, "medium": 2, "hard": 3}
INSUFFICIENT = {"insufficient_source", "no_eligible"}
FAILURES = {
    "access", "timeout", "navigation", "context", "structure", "columns",
    "empty_extraction", "malformed_number", "malformed_row", "duplicate",
    "rank_gap", "incomplete_load", "extraction",
}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def utc(value: Any) -> datetime:
    require(isinstance(value, str) and "T" in value, "Expected UTC timestamp")
    parsed = datetime.fromisoformat(value)
    require(parsed.utcoffset() == timedelta(0), "Expected UTC offset")
    return parsed


def digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def strings(values: Any) -> bool:
    return isinstance(values, list) and all(isinstance(value, str) for value in values)


def numeric(value: Any, *, low: float = 0, high: float = 100, integer: bool = False) -> bool:
    return (
        (type(value) is int or (not integer and type(value) is float))
        and low <= value <= high and math.isfinite(value)
    )


def matches_context(url: str, context: tuple[str, str, str], lane: str, *, build: bool = False) -> bool:
    region, tier, window = context
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != "lolalytics.com":
        return False
    query = parse_qs(parsed.query, keep_blank_values=True)
    expected = {"tier": [tier], "region": [region]}
    # Links to the champion's primary role omit lane. Check the row icon too.
    if not build or "lane" in query:
        expected["lane"] = [lane]
    patch = WINDOW_PATCH_QUERY_VALUES[window]
    if patch:
        expected["patch"] = [patch]
    if build:
        return query == expected and parsed.path.startswith("/lol/") and parsed.path.endswith("/build/")
    return query == expected and parsed.path == "/lol/tierlist/"


def validate_rows(rows: list, context: tuple[str, str, str], lane: str) -> None:
    names = set()
    last_rank = 0
    for position, row in enumerate(rows, 1):
        require(isinstance(row, dict) and row.get("lane") == lane, "Incorrect champion lane")
        name = row.get("name")
        require(isinstance(name, str) and name.strip() == name and name and "|" not in name,
                "Invalid champion name")
        require(name.casefold() not in names, f"Duplicate champion {name}")
        names.add(name.casefold())
        require(type(row.get("rank")) is int and row["rank"] > last_rank, "Invalid original rank")
        last_rank = row["rank"]
        require(type(row.get("filtered_rank")) is int and row["filtered_rank"] == position,
                "Invalid filtered rank")
        require(row.get("tier") in ALLOWED_TIERS, "Invalid champion tier")
        for key in ("icon_url", "champion_url"):
            value = row.get(key)
            require(value is None or isinstance(value, str) and value.startswith("https://"),
                    f"Invalid {key}")
        if row.get("champion_url"):
            require(matches_context(row["champion_url"], context, lane, build=True),
                    "Champion link has incorrect context")
        for key in ("win_rate", "pick_rate", "ban_rate"):
            require(numeric(row.get(key)), f"Invalid {key}")
        require(row["pick_rate"] >= MIN_PICK_RATE and type(row.get("pbi")) is int, "Invalid pick/PBI")
        require(row.get("win_delta") is None or numeric(row["win_delta"], low=-100), "Invalid win delta")
        require("delta" in row and (row["delta"] is None or numeric(row["delta"], low=-100)),
                "Invalid delta")
        for key in ("best_win_est", "mastery_gap_raw", "mastery_gap_pct", "difficulty_score"):
            require(key in row and (row[key] is None or numeric(row[key])), f"Invalid {key}")
        require((row["delta"] is None) == (row["best_win_est"] is None)
                and (row["delta"] is None) == (row["mastery_gap_raw"] is None),
                "Incomplete mastery fields")
        samples = row.get("difficulty_history_samples")
        require(numeric(samples, integer=True, high=RETENTION_DAYS) and
                row.get("difficulty_history_applied") is (samples >= MIN_HISTORY_SAMPLES),
                "Invalid smoothing evidence")
        label = row.get("difficulty")
        require({"difficulty", "difficulty_order", "difficulty_color"} <= row.keys()
                and (label in DIFFICULTY_ORDER if samples else label is None)
                and (row["difficulty_score"] is not None) == bool(samples)
                and (row["mastery_gap_pct"] is not None) == bool(samples)
                and row["difficulty_color"] == DIFFICULTY_COLORS.get(label)
                and (row["difficulty_order"] is None or type(row["difficulty_order"]) is int)
                and row["difficulty_order"] == DIFFICULTY_ORDER.get(label),
                "Invalid difficulty")


def _observation(obs: dict, acquired: datetime) -> None:
    require(isinstance(obs, dict) and set(obs) == {"source", "batch", "date"} and (
        obs["batch"] is None or isinstance(obs["batch"], str) and obs["batch"].strip()
    ) and obs.get("date") == acquired.date().isoformat(), "Invalid observation date or batch")


def _evidence(meta: dict, lane: str, rows: list, acquired: str, warnings: list) -> dict:
    original = {
        "acquired_at_utc": acquired,
        "ranked_season": meta["ranked_season"],
        "difficulty_observation": {
            **meta["difficulty_observation"], "date": utc(acquired).date().isoformat(),
        },
        "warnings": warnings,
    }
    return {**original, "sha256": _checksum(meta, lane, original, rows)}


def _checksum(meta: dict, lane: str, original: dict, rows: list) -> str:
    return digest([meta["region"], meta["tier"], meta["window"], lane, original, rows])


def _validate_state(meta: dict, lane: str, rows: list, state: dict) -> None:
    require(isinstance(state, dict) and set(state) == {"state", "reason", "evidence", "diagnostics"},
            f"Invalid {lane} state")
    status, reason, evidence = state["state"], state["reason"], state["evidence"]
    counts = state["diagnostics"]
    require(isinstance(counts, dict) and set(counts) == {
        "observed", "valid", "malformed", "rejected", "accepted"
    } and all(type(n) is int and n >= 0 for n in counts.values())
        and counts["observed"] == counts["valid"] + counts["malformed"]
        and counts["valid"] == counts["rejected"] + counts["accepted"], "Invalid source counts")
    if status == "fresh":
        require(reason is None and rows and not counts["malformed"] and
                counts["accepted"] == len(rows), "Invalid fresh lane")
    else:
        require(reason in INSUFFICIENT | FAILURES, "Invalid recovery reason")
        if reason in INSUFFICIENT:
            require(not counts["malformed"] and not counts["accepted"]
                    and bool(counts["valid"]) == (reason == "no_eligible"), "Unverified scarcity")
        if status != "historical":
            expected = "insufficient_data" if reason in INSUFFICIENT else "unavailable"
            require(status == expected and not rows and evidence is None, "Invalid empty lane")
            return
    require(rows and isinstance(evidence, dict) and set(evidence) == {
        "acquired_at_utc", "ranked_season", "difficulty_observation", "warnings", "sha256"
    }, "Missing original evidence")
    original = evidence.copy()
    checksum = original.pop("sha256")
    require(checksum == _checksum(meta, lane, original, rows), "Lane checksum mismatch")
    acquired = utc(original["acquired_at_utc"])
    generated = utc(meta["generated_at_utc"])
    year = original["ranked_season"]
    obs = original["difficulty_observation"]
    _observation(obs, acquired)
    require(strings(original["warnings"]) and type(year) is int and LEGACY_YEAR <= year <= meta["ranked_season"]
            and obs.get("source") in ("fresh", "transition") and acquired <= generated,
            "Invalid evidence provenance")
    batch = meta["difficulty_observation"]["batch"]
    if status == "fresh":
        require(year == meta["ranked_season"] and obs["batch"] == batch and
                (meta["difficulty_observation"]["source"] in ("mixed", obs["source"])),
                "Mismatched fresh acquisition")
    else:
        require(acquired < generated and (batch is None or obs["batch"] != batch),
                "Historical evidence belongs to the current attempt")


def validate_solo(dataset: dict, context: tuple[str, str, str], lanes: Sequence[str],
                  *, season: RankedSeason = ACTIVE_SEASON, previous: bool = False) -> None:
    """Check the complete file before accepting any lane for publication or reuse."""
    meta, data = dataset.get("meta"), dataset.get("data")
    require(isinstance(meta, dict) and isinstance(data, dict) and set(data) == set(lanes),
            "Missing Solo metadata or lanes")
    require(meta.get("source") == "LoLalytics" and meta.get("mode", "solo") == "solo" and
            (meta.get("region"), meta.get("tier"), meta.get("window")) == context, "Wrong Solo context")
    require(context[0] in SUPPORTED_REGIONS and context[1] in SUPPORTED_TIERS
            and context[2] in WINDOW_PATCH_QUERY_VALUES and lanes and set(lanes) <= set(DEFAULT_LANES),
            "Unsupported Solo context")
    require(meta.get("difficulty_method") == DIFFICULTY_METHOD and meta.get("rank_mode") == RANK_MODE
            and meta.get("difficulty_history_outlier_method") == OUTLIER_METHOD
            and meta.get("difficulty_history_retention_days") == RETENTION_DAYS
            and meta.get("difficulty_history_min_samples") == MIN_HISTORY_SAMPLES
            and meta.get("difficulty_history_half_life_days") == HALF_LIFE_DAYS
            and meta.get("difficulty_colors") == DIFFICULTY_COLORS, "Unexpected scoring configuration")
    year = meta.get("ranked_season")
    require(type(year) is int and LEGACY_YEAR <= year <= season.year and
            (previous or year == season.year), "Invalid active season")
    generated = utc(meta.get("generated_at_utc"))
    observation = meta.get("difficulty_observation")
    _observation(observation, generated)
    require(strings(meta.get("warnings")) and numeric(meta.get("min_pick_rate")) and
            meta["min_pick_rate"] == MIN_PICK_RATE and
            meta.get("allowed_tiers") == sorted(ALLOWED_TIERS), "Invalid Solo eligibility metadata")
    states = meta.get("lane_states")
    if "lane_states" in meta:
        require(isinstance(states, dict) and set(states) == set(lanes), "Incomplete lane states")
    unavailable = []
    degraded = False
    smoothed = current = 0
    for lane in lanes:
        rows = data[lane]
        require(isinstance(rows, list), "Missing lane array")
        validate_rows(rows, context, lane)
        smoothed += sum(c["difficulty_history_applied"] for c in rows)
        current += sum(c["difficulty_score"] is not None and not c["difficulty_history_applied"] for c in rows)
        if states is None:
            require(rows, "Unexplained empty legacy lane")
            continue
        _validate_state(meta, lane, rows, states[lane])
        if states[lane]["state"] == "unavailable":
            unavailable.append(lane)
        if states[lane]["state"] != "fresh":
            degraded = True
        elif not previous and year == season.year and context[2] not in season.eligible_windows:
            require(states[lane]["evidence"]["difficulty_observation"]["source"] == "transition",
                    "Ineligible ranked window")
    require(type(meta.get("difficulty_history_smoothed_count")) is int and
            type(meta.get("difficulty_history_fallback_count")) is int and
            meta["difficulty_history_smoothed_count"] == smoothed and
            meta.get("difficulty_history_fallback_count") == current, "Inconsistent scoring counts")
    require(meta.get("is_partial") is degraded and meta.get("failed_lanes") == unavailable,
            "Inconsistent Solo availability")
    require(observation.get("source") in (("mixed",) if degraded else ("fresh", "transition")),
            "Inconsistent Solo observation source")


def original_evidence(dataset: dict, lane: str) -> dict | None:
    """Read only a validated snapshot. Phase 1 stamped the whole acquisition together."""
    meta = dataset["meta"]
    if "lane_states" in meta:
        return meta["lane_states"][lane]["evidence"]
    return _evidence(meta, lane, dataset["data"][lane], meta["generated_at_utc"], meta["warnings"])


def resolve_lanes(current: dict, attempts: dict, previous: dict | None = None,
                  *, season: RankedSeason = ACTIVE_SEASON) -> dict:
    """Resolve once, after scoring current rows. Never feed restored rows into scoring."""
    meta, data = current["meta"], current["data"]
    context = (meta["region"], meta["tier"], meta["window"])
    lanes = list(data)
    require("lane_states" not in meta and set(lanes) == set(attempts) and
            meta["difficulty_observation"]["source"] in ("fresh", "transition"),
            "Expected current acquisition")
    if previous is not None:
        validate_solo(previous, context, lanes, season=season, previous=True)
    states = {}
    for lane in lanes:
        attempt = attempts[lane]
        reason = attempt["reason"]
        old = original_evidence(previous, lane) if previous else None
        if reason is None:
            evidence = _evidence(meta, lane, data[lane], attempt["acquired_at_utc"], attempt["warnings"])
            if old:
                require(utc(evidence["acquired_at_utc"]) > utc(old["acquired_at_utc"]),
                        "Stale acquisition would replace newer evidence")
            status = "fresh"
        elif old:
            status, evidence = "historical", old
            data[lane] = previous["data"][lane]
        else:
            status = "insufficient_data" if reason in INSUFFICIENT else "unavailable"
            evidence = None
        states[lane] = {"state": status, "reason": reason, "evidence": evidence,
                        "diagnostics": attempt["diagnostics"]}

    meta["lane_states"] = states
    meta["is_partial"] = any(s["state"] != "fresh" for s in states.values())
    meta["failed_lanes"] = [lane for lane, s in states.items() if s["state"] == "unavailable"]
    if meta["is_partial"]:
        meta["difficulty_observation"] = {**meta["difficulty_observation"], "source": "mixed"}
        applied = [c["difficulty_history_applied"] for rows in data.values() for c in rows
                   if c["difficulty_score"] is not None]
        meta["difficulty_history_smoothed_count"] = sum(applied)
        meta["difficulty_history_fallback_count"] = len(applied) - sum(applied)
    validate_solo(current, context, lanes, season=season)
    return current
