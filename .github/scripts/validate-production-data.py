#!/usr/bin/env python3
"""Validate the public matrix, its internal evidence and any replacement of stored data."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from itertools import product
from pathlib import Path

# Snapshot reuse and persistence run before/without scraper dependency installation.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/scraper/src"))

from loltee_scraper.data_io import count_champions, read_json
from loltee_scraper.solo_snapshot import (
    digest, numeric, original_evidence, require, strings, utc, validate_solo,
)

MODES = ("solo", "teamplay")


def validate_teamplay(team: dict, solo: dict, lanes: list[str]) -> None:
    meta, data = team["meta"], team["data"]
    source = solo["meta"]
    require(meta["source"] == "Oracle's Elixir + LoLalytics" and meta.get("mode") == "teamplay"
            and "lane_states" not in meta and set(data) == set(lanes), "Invalid Teamplay metadata")
    for field in ("ranked_season", "difficulty_observation", "region", "tier", "window"):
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
        require(sorted(row["teamplay_ban_rank"] for row in rows) == list(range(1, len(rows) + 1)),
                "Invalid ban ranks")
    pool_size = sum(len(solo["data"][lane]) for lane in lanes if lane not in excluded)
    require(type(meta.get("excluded_low_evidence_count")) is int and
            meta["excluded_low_evidence_count"] == pool_size - count_champions(data),
            "Inconsistent Teamplay eligibility counts")
    if states:
        require(meta.get("empty_lanes") == empty, "Inconsistent Teamplay lane availability")
    else:
        # Phase 1 reported exclusions only in aggregate and required picks somewhere in each file.
        require("empty_lanes" not in meta and any(data.values()), "Invalid legacy Teamplay coverage")


def validate_entry(entry: dict, dataset: dict, modern: bool) -> None:
    meta = dataset["meta"]
    require(entry.get("status") in ("ok", "partial"),
            f"non-deployable status {entry.get('status')!r}")
    require(entry.get("failed_lanes") == meta.get("failed_lanes"), "Manifest reports failed lanes")
    require(type(meta["is_partial"]) is bool and entry.get("is_partial") is meta["is_partial"]
            and entry["status"] == ("partial" if meta["is_partial"] else "ok")
            and strings(meta["warnings"]) and entry.get("warnings") == meta["warnings"]
            and entry.get("generated_at_utc") == meta["generated_at_utc"], "Inconsistent manifest summary")
    utc(meta["generated_at_utc"])
    require(type(entry.get("champion_count")) is int
            and entry["champion_count"] == count_champions(dataset["data"]), "Wrong champion count")
    checksum = digest(dataset)  # Also rejects infinite numbers in optional fields.
    if modern or "sha256" in entry:
        require(entry.get("sha256") == checksum, "Manifest checksum mismatch")


def protect_previous(path: Path, solo: dict, context: tuple, lanes: list[str]) -> None:
    """A Pages repair must not roll back intact evidence in an otherwise broken archive."""
    if not path.exists():
        return
    try:
        previous = read_json(path)
        validate_solo(previous, context, lanes, previous=True)
    except (ValueError, TypeError, KeyError) as exc:
        if isinstance(exc.__cause__, OSError):
            raise
        print(f"::warning::Invalid earlier file {path}: {exc}")
        return
    for lane in lanes:
        old = original_evidence(previous, lane)
        if old is None:
            continue
        new = original_evidence(solo, lane)
        require(new and (new == old or utc(new["acquired_at_utc"]) > utc(old["acquired_at_utc"])),
                f"Would lose or regress stored {lane} evidence")


def validate(args: argparse.Namespace) -> None:
    manifest = read_json(args.root / "manifest.json")
    utc(manifest["meta"]["generated_at_utc"])
    dimensions = dict(regions=args.regions, tiers=args.tiers, windows=args.windows,
                      lanes=args.lanes, modes=list(MODES))
    for field, expected in dimensions.items():
        actual = manifest["supported"][field]
        require(strings(actual) and sorted(actual) == sorted(expected)
                and len(actual) == len(set(actual)), f"Invalid supported.{field}")
    indexed = {}
    for entry in manifest["datasets"]:
        key = tuple(entry[field] for field in ("mode", "region", "tier", "window"))
        require(key not in indexed, f"Duplicate manifest entry {key}")
        indexed[key] = entry
    expected_count = len(MODES) * len(args.regions) * len(args.tiers) * len(args.windows)
    require(len(indexed) == expected_count, "Wrong dataset count")
    counts = Counter()
    team_count = 0
    generations = set()
    for context in product(args.regions, args.tiers, args.windows):
        region, tier, window = context
        relative = Path(region, tier, f"{window}.json")
        solo = read_json(args.root / relative)
        meta = solo["meta"]
        modern = "lane_states" in meta
        batch = meta["difficulty_observation"]["batch"]
        require(batch, f"{relative}: Missing production batch")
        generations.add((modern, meta["ranked_season"], batch))
        if args.generated:
            require(modern, "New generation must include lane states")
        for mode in MODES:
            path = relative if mode == "solo" else Path("teamplay") / relative
            entry = indexed[(mode, *context)]
            require(entry.get("path") == f"/data/{path.as_posix()}", f"Unexpected path for {path}")
            dataset = solo if mode == "solo" else read_json(args.root / path)
            try:
                if not modern:
                    require(not dataset["meta"].get("failed_lanes"), "Dataset reports failed lanes")
                validate_entry(entry, dataset, modern)
                if mode == "solo":
                    validate_solo(solo, context, args.lanes, previous=args.previous)
                    if args.protect_root:
                        protect_previous(args.protect_root / relative, solo, context, args.lanes)
                    for lane in args.lanes:
                        state = meta["lane_states"][lane]["state"] if modern else "fresh"
                        evidence = original_evidence(solo, lane)
                        if evidence:
                            require(evidence["difficulty_observation"]["batch"], "Missing acquisition batch")
                        counts[state] += 1
                else:
                    validate_teamplay(dataset, solo, args.lanes)
                    team_count += entry["champion_count"]
            except (ValueError, TypeError, KeyError) as exc:
                raise ValueError(f"{path}: {exc}") from exc

    require(len(generations) == 1, "Mixed generation batches or ranked seasons")
    require(counts["fresh"] and team_count, "No fresh Solo or usable Teamplay evidence across matrix")
    if args.complete:
        require(len(counts) == 1, "Cannot replace unrecoverable storage with partial acquisition")
    if len(counts) > 1:
        print(f"::warning::Degraded Solo acquisition {dict(counts)}")
    print(f"Validated {expected_count} deployable production datasets under {args.root}. Solo lanes {dict(counts)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    for name in ("regions", "tiers", "windows", "lanes"):
        parser.add_argument("--" + name, nargs="+", required=True)
    parser.add_argument("--previous", action="store_true", help="Allow prior active seasons for recovery")
    parser.add_argument("--generated", action="store_true", help="Require current output contract")
    parser.add_argument("--complete", action="store_true", help="Require all fresh Solo lanes")
    parser.add_argument("--protect-root", type=Path)
    try:
        validate(parser.parse_args())
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise SystemExit(f"Invalid production data: {exc}") from exc
