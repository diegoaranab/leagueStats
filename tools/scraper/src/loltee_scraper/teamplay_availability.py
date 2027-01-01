"""Public Teamplay availability and professional provenance. Standard library only."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from .build_teamplay import (
    ORACLE_METADATA_FIELDS, TEAMPLAY_RANK_MODE, TEAMPLAY_SCORE_FORMULA, TEAMPLAY_PRO_SCORE_FORMULA,
    TEAMPLAY_BAN_SCORE_FORMULA, TEAMPLAY_BAN_SCORE_METHOD, TEAMPLAY_ELIGIBILITY_RULE,
    compute_solo_strength_score, solo_inputs, teamplay_ban_sort_key,
)
from .data_io import count_champions
from .oracle_season import ACTIVE_SEASON, DRIVE_FILES
from .oracle_teamplay import TEAMPLAY_LEAGUES, parse_patch_key
from .solo_snapshot import digest, numeric, require, strings, utc

AVAILABLE = {"state": "available", "reason": None}
NO_SOURCE = {"state": "unavailable", "reason": "oracle_unavailable"}
NO_EVIDENCE = {"state": "insufficient_data", "reason": "insufficient_professional_evidence"}
BUILD_FAILED = {"state": "unavailable", "reason": "teamplay_generation_failed"}
COVERAGE = ("leagues_used", "patches_used", "total_games_filtered")
CONTEXT = ("ranked_season", "difficulty_observation", "region", "tier", "window")
PROVENANCE = tuple(ORACLE_METADATA_FIELDS.values())


def source_fields(metadata: dict) -> dict:
    return {target: metadata[key] for key, target in ORACLE_METADATA_FIELDS.items()}


def validate_source(meta: dict) -> None:
    source = meta["oracle_source"]
    acquired = utc(meta["oracle_downloaded_at"])
    selected = utc(meta["oracle_selected_at"])
    match = utc(meta["oracle_last_match_at"])
    require(match.year == meta["oracle_season"] and match <= acquired <= selected,
            "Invalid professional source dates")
    require(source in ("google-drive-api-oauth", "cache")
            and type(meta["oracle_content_changed"]) is bool, "Invalid professional source")
    require((source == "cache" and not meta["oracle_content_changed"]
             and (selected - acquired).total_seconds() <= 48 * 3600)
            or (source != "cache" and selected == acquired), "Invalid professional cache age or origin")
    for field, stamp in (("oracle_download_age_seconds", acquired), ("oracle_data_age_seconds", match)):
        require(type(meta[field]) is int and meta[field] == int((selected - stamp).total_seconds()),
                "Inconsistent professional source age")


def placeholder(solo: dict, availability: dict, source: dict, coverage: dict) -> dict:
    # Never copy ranking fields, freshness flags or recommendation rows into a declaration.
    return {
        "meta": {
            **{key: solo["meta"][key] for key in CONTEXT},
            "mode": "teamplay", "availability": availability, "oracle_season": ACTIVE_SEASON.year,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "is_partial": False, "warnings": [], "failed_lanes": [],
            **source, **coverage,
        },
        "data": {lane: [] for lane in solo["data"]},
    }


def validate_declaration(team: dict, solo: dict, lanes: list[str], *, previous=False) -> None:
    meta, data = team["meta"], team["data"]
    state = meta["availability"]
    require(state in (AVAILABLE, NO_SOURCE, NO_EVIDENCE, BUILD_FAILED)
            and meta["mode"] == "teamplay" and "lane_states" in solo["meta"]
            and set(team) == {"meta", "data"}, "Invalid Teamplay declaration")
    require(all(meta[k] == solo["meta"][k] for k in CONTEXT)
            and type(meta["ranked_season"]) is int and type(meta["oracle_season"]) is int
            and meta["oracle_season"] in DRIVE_FILES and meta["oracle_season"] <= ACTIVE_SEASON.year
            and (previous or meta["oracle_season"] == ACTIVE_SEASON.year), "Inconsistent generation or season")
    generated = utc(meta["generated_at_utc"])
    require(generated >= utc(solo["meta"]["generated_at_utc"]), "Teamplay predates Solo")
    keys = {*CONTEXT, "mode", "availability", "oracle_season", "generated_at_utc",
            "is_partial", "warnings", "failed_lanes"}
    if state != NO_SOURCE:
        require(meta["ranked_season"] == meta["oracle_season"], "Mixed ranked and professional seasons")
        validate_source(meta)
        require(utc(meta["oracle_selected_at"]) <= generated, "Teamplay predates source selection")
        keys.update(PROVENANCE)
        if state == AVAILABLE or any(field in meta for field in COVERAGE):
            patches = meta["patches_used"]
            require(meta["leagues_used"] == TEAMPLAY_LEAGUES and strings(patches)
                    and 1 <= len(patches) <= 3 and len(set(patches)) == len(patches)
                    and all(re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", p) for p in patches)
                    and sorted(patches, key=parse_patch_key) == patches
                    and type(meta["total_games_filtered"]) is int and meta["total_games_filtered"] > 0,
                    "Contradictory professional coverage")
            keys.update(COVERAGE)
            if "professional_sample" in meta:
                sample = meta["professional_sample"]
                require(isinstance(sample, dict) and set(sample) == {"last_match_at", "leagues", "incomplete_records"}
                        and type(sample["incomplete_records"]) is bool and strings(sample["leagues"])
                        and sample["leagues"] and sample["leagues"] == sorted(set(sample["leagues"]))
                        and set(sample["leagues"]) <= set(meta["leagues_used"]), "Invalid competitive sample")
                latest = utc(sample["last_match_at"])
                require(latest.year == meta["oracle_season"] and latest <= utc(meta["oracle_last_match_at"]),
                        "Invalid competitive sample date")
                keys.add("professional_sample")
    if state == AVAILABLE:
        require(any(data.values()), "Available Teamplay requires recommendations")
        if "professional_sample" in meta or "solo_inputs" in meta:
            require("professional_sample" in meta and meta.get("solo_inputs") == solo_inputs(solo["meta"]["lane_states"]),
                    "Inconsistent Solo inputs")
            require(meta["is_partial"] == (solo["meta"]["is_partial"] or meta["professional_sample"]["incomplete_records"]),
                    "Inconsistent partial coverage")
    else:
        require(set(meta) == keys and data == {lane: [] for lane in lanes}
                and meta["is_partial"] is False and meta["warnings"] == [] and meta["failed_lanes"] == [],
                "Contradictory unavailable Teamplay payload")


def validate_teamplay(team: dict, solo: dict, lanes: list[str], *, previous=False) -> None:
    meta, data = team["meta"], team["data"]
    source = solo["meta"]
    if "availability" in meta:
        validate_declaration(team, solo, lanes, previous=previous)
        if meta["availability"] != AVAILABLE:
            return
    else:
        require("oracle_season" not in meta and meta.get("oracle_source") in
                ("local", "google-drive-api-oauth", "cache"), "Missing declaration or invalid source")
    require(meta.get("rank_mode") == TEAMPLAY_RANK_MODE
            and meta.get("score_formula") == TEAMPLAY_SCORE_FORMULA
            and meta.get("pro_score_formula") == TEAMPLAY_PRO_SCORE_FORMULA
            and meta.get("teamplay_ban_score_method") == TEAMPLAY_BAN_SCORE_METHOD
            and meta.get("teamplay_ban_score_formula") == TEAMPLAY_BAN_SCORE_FORMULA
            and meta.get("eligibility_rule") == TEAMPLAY_ELIGIBILITY_RULE
            and type(meta["is_partial"]) is bool and strings(meta["warnings"]),
            "Invalid Teamplay scoring contract")
    require(meta["source"] == "Oracle's Elixir + LoLalytics" and meta.get("mode") == "teamplay"
            and "lane_states" not in meta and set(data) == set(lanes), "Invalid Teamplay metadata")
    for field in CONTEXT:
        require(meta.get(field) == source[field], f"Mismatched Teamplay {field}")
    require(strings(meta.get("leagues_used")) and meta["leagues_used"]
            and strings(meta.get("patches_used")) and meta["patches_used"]
            and type(meta.get("total_games_filtered")) is int and meta["total_games_filtered"] > 0,
            "Invalid professional coverage")
    for key in ("oracle_downloaded_at", "oracle_selected_at", "oracle_last_match_at"):
        if meta.get(key) is not None:
            utc(meta[key])
    states = source.get("lane_states", {})
    excluded = [lane for lane in lanes if states and states[lane]["state"] != "fresh"]
    require(meta.get("failed_lanes") == excluded and (not excluded or meta["is_partial"]),
            "Teamplay reports failed lanes inconsistent with Solo")
    empty = {}
    for lane in lanes:
        rows = data[lane]
        require(isinstance(rows, list), "Missing Teamplay lane")
        if lane in excluded:
            require(not rows, "Teamplay contains non-current Solo evidence")
            empty[lane] = "solo_unavailable"
        elif not rows:
            empty[lane] = "no_eligible_pro"
        pool = {row["name"]: row for row in solo["data"][lane]}
        for position, row in enumerate(rows, 1):
            original = pool.pop(row["name"], None)
            require(original and digest({key: row[key] for key in original}) == digest(original),
                    "Duplicate or mismatched Teamplay champion")
            require(type(row.get("teamplay_rank")) is int and row["teamplay_rank"] == position,
                    "Invalid Teamplay rank")
            for field in ("pro_pick_count", "pro_ban_count", "champion_total_role_picks", "pro_flex_roles"):
                require(type(row.get(field)) is int and row[field] >= 0, f"Invalid {field}")
            require(row["pro_pick_count"] and row["pro_pick_count"] + row["pro_ban_count"] >= 5,
                    "Insufficient professional evidence")
            for field in ("solo_strength_score", "pro_role_pick_rate", "role_adjusted_ban_rate",
                          "pro_ban_rate", "role_pick_share", "pro_score", "flex_clash_score", "teamplay_ban_score"):
                require(numeric(row.get(field), high=1), f"Invalid {field}")
            require(row.get("pro_win_rate") is None or numeric(row["pro_win_rate"], high=1),
                    "Invalid pro win rate")
            require(type(row.get("teamplay_ban_rank")) is int, "Invalid ban rank")
            # The blend and both inputs are independently rounded to four decimals.
            games = meta["total_games_filtered"]
            picks, bans, total = row["pro_pick_count"], row["pro_ban_count"], row["champion_total_role_picks"]
            require(picks <= total and picks <= 2 * games and bans <= games and row["pro_flex_roles"] <= 5
                    and row["pro_role_pick_rate"] == round(picks / (2 * games), 4)
                    and row["pro_ban_rate"] == round(bans / games, 4)
                    and row["role_pick_share"] == round(picks / total, 4)
                    and row["role_adjusted_ban_rate"] == round((bans / games) * (picks / total), 4)
                    and row["solo_strength_score"] == round(compute_solo_strength_score(
                        row["filtered_rank"], len(solo["data"][lane])), 4)
                    and abs(row["flex_clash_score"] - .9 * row["pro_score"]
                            - .1 * row["solo_strength_score"]) <= .000101,
                    "Inconsistent professional scores")
        pick_order = sorted(rows, key=lambda r: (-r["flex_clash_score"], -r["pro_score"],
                                                 r["filtered_rank"], r["name"]))
        ban_order = sorted(rows, key=teamplay_ban_sort_key)
        require(rows == pick_order and ban_order == sorted(rows, key=lambda r: r["teamplay_ban_rank"]),
                "Invalid Teamplay ordering")
        require(sorted(row["teamplay_ban_rank"] for row in rows) == list(range(1, len(rows) + 1)),
                "Invalid ban ranks")
    pool_size = sum(len(solo["data"][lane]) for lane in lanes if lane not in excluded)
    require(type(meta.get("excluded_low_evidence_count")) is int and
            meta["excluded_low_evidence_count"] == pool_size - count_champions(data),
            "Inconsistent Teamplay eligibility counts")
    require(type(meta["excluded_zero_pro_count"]) is int
            and 0 <= meta["excluded_zero_pro_count"] <= meta["excluded_low_evidence_count"],
            "Inconsistent zero-evidence count")
    if states:
        require(meta.get("empty_lanes") == empty, "Inconsistent Teamplay lane availability")
    else:
        # Phase 1 reported exclusions only in aggregate and required picks somewhere in each file.
        require("empty_lanes" not in meta and any(data.values()), "Invalid legacy Teamplay coverage")
