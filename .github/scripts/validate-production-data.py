#!/usr/bin/env python3
"""Validate the public matrix, its internal evidence and any replacement of stored data."""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from itertools import product
from pathlib import Path

# Snapshot reuse and persistence run before/without scraper dependency installation.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/scraper/src"))

from loltee_scraper.data_io import count_champions, read_json
from loltee_scraper.solo_snapshot import (
    digest, original_evidence, require, strings, utc, validate_solo,
)

from loltee_scraper.teamplay_availability import (
    AVAILABLE, COVERAGE, PROVENANCE, validate_teamplay,
)

MODES = ("solo", "teamplay")


def validate_entry(entry: dict, dataset: dict, modern: bool) -> None:
    meta = dataset["meta"]
    state = meta.get("availability")
    require(("availability" not in entry and "availability" not in meta) or
            entry["mode"] == "teamplay" and isinstance(state, dict) and entry["availability"] == state,
            "Inconsistent manifest availability")
    expected = "partial" if meta["is_partial"] else "ok"
    if state:
        require(set(entry) == {"mode", "region", "tier", "window", "path", "status", "availability",
                               "failed_lanes", "warnings", "is_partial", "generated_at_utc",
                               "champion_count", "sha256"}, "Unexpected manifest fields")
        if state != AVAILABLE:
            expected = state["state"]
    require(entry.get("status") in ("ok", "partial", "unavailable", "insufficient_data"),
            f"non-deployable status {entry.get('status')!r}")
    require(entry.get("failed_lanes") == meta.get("failed_lanes"), "Manifest reports failed lanes")
    require(type(meta["is_partial"]) is bool and entry.get("is_partial") is meta["is_partial"]
            and entry["status"] == expected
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
    modes = ("solo",) if args.solo_only else MODES
    manifest = read_json(args.root / "manifest.json")
    utc(manifest["meta"]["generated_at_utc"])
    dimensions = dict(regions=args.regions, tiers=args.tiers, windows=args.windows,
                      lanes=args.lanes, modes=list(modes))
    for field, expected in dimensions.items():
        actual = manifest["supported"][field]
        require(strings(actual) and sorted(actual) == sorted(expected)
                and len(actual) == len(set(actual)), f"Invalid supported.{field}")
    indexed = {}
    for entry in manifest["datasets"]:
        key = tuple(entry[field] for field in ("mode", "region", "tier", "window"))
        require(key not in indexed, f"Duplicate manifest entry {key}")
        indexed[key] = entry
    expected_count = len(modes) * len(args.regions) * len(args.tiers) * len(args.windows)
    require(expected_count > 0 and len(indexed) == expected_count, "Wrong dataset count")
    counts = Counter()
    team_count = 0
    availability = Counter()
    sources = set()
    reasons = set()
    expected_files = {"manifest.json"}
    backups = set()
    info = {}
    generations = set()
    for context in product(args.regions, args.tiers, args.windows):
        region, tier, window = context
        relative = Path(region, tier, f"{window}.json")
        solo = read_json(args.root / relative)
        meta = solo["meta"]
        modern = "lane_states" in meta
        batch = meta["difficulty_observation"]["batch"]
        require(batch, f"{relative}: Missing production batch")
        generations.add((modern, meta["ranked_season"], batch, meta["difficulty_observation"]["date"]))
        if args.generated:
            require(modern, "New generation must include lane states")
        for mode in modes:
            path = relative if mode == "solo" else Path("teamplay") / relative
            expected_files.add(path.as_posix())
            backups.add(path.with_suffix(".last_success.json").as_posix())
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
                    info = dataset["meta"]
                    state = info.get("availability")
                    if args.generated:
                        require(state, "Missing generated Teamplay availability")
                    sources.add(digest([bool(state), *(info.get(k) for k in (*PROVENANCE, *COVERAGE))]))
                    availability[state["state"] if state else (
                        "available" if entry["champion_count"] else "insufficient_data")] += 1
                    if state and state["reason"]:
                        reasons.add(state["reason"])
                    team_count += entry["champion_count"]
            except (ValueError, TypeError, KeyError) as exc:
                raise ValueError(f"{path}: {exc}") from exc

    require(len(generations) == 1, "Mixed generation dates, batches or ranked seasons")
    require(counts["fresh"], "No fresh Solo evidence across matrix")
    if not args.solo_only:
        require(len(sources) == 1, "Mixed Teamplay generations or professional sources")
        if availability["unavailable"]:
            require(len(reasons) == 1 and len(availability) == 1, "Mixed Teamplay failure declarations")
        require(team_count or reasons, "No usable Teamplay evidence or explicit declaration")
        if args.require_teamplay:
            require(team_count, "No recoverable Teamplay evidence here")
    for file in args.root.rglob("*"):
        require(not file.is_symlink(), "Unexpected link in publication")
        if not file.is_dir():
            relative = file.relative_to(args.root).as_posix()
            require(relative in expected_files or (not args.solo_only and not args.generated
                    and "availability" not in info and relative in backups), "Unexpected file in publication")
    if args.complete:
        require(len(counts) == 1, "Cannot replace unrecoverable storage with partial acquisition")
    if len(counts) > 1:
        print(f"::warning::Degraded Solo acquisition {dict(counts)}")
    lines = ["## Validated publication", "- Solo lanes " + ", ".join(
        f"{key} {counts[key]}" for key in ("fresh", "historical", "insufficient_data", "unavailable"))]
    if not args.solo_only:
        degraded = bool(availability["unavailable"] or availability["insufficient_data"])
        reason = ", ".join(sorted(reasons)) or ("limited coverage" if degraded else "none")
        lines.append(f"- Publication degraded {degraded or len(counts) > 1 or info.get('oracle_source') == 'cache'}")
        lines.extend([f"- Teamplay contexts available {availability['available']}, "
                      f"insufficient {availability['insufficient_data']}, unavailable {availability['unavailable']}",
                      f"- Teamplay degraded {degraded} ({reason})"])
        if degraded:
            print(f"::warning::Degraded Teamplay publication ({reason})")
        if "availability" in info:
            patches = ", ".join(info.get("patches_used", [])) or "unknown"
            lines.extend([f"- Patches used {patches}. Eligible games {info.get('total_games_filtered', 'unknown')}",
                          f"- Professional source {info.get('oracle_source', 'none')}. "
                          f"Original download age in seconds {info.get('oracle_download_age_seconds', 'unknown')}"])
        if args.preview:
            eligible = not degraded and len(counts) == 1 and info.get("oracle_source") == "google-drive-api-oauth"
            lines.append(f"- Preview only. Eligible for Oracle activation review {eligible}")
    else:
        lines[0] = "## Solo acquisition validated"
    if args.summary:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            print(*lines, sep="\n", file=summary)
    print(f"Validated {expected_count} deployable production datasets under {args.root}. Solo lanes {dict(counts)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    for name in ("regions", "tiers", "windows", "lanes"):
        parser.add_argument("--" + name, nargs="+", required=True)
    parser.add_argument("--solo-only", action="store_true")
    parser.add_argument("--require-teamplay", action="store_true", help="Inspect usable Git ancestors")
    parser.add_argument("--summary", action="store_true")
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--previous", action="store_true", help="Allow prior active seasons for recovery")
    parser.add_argument("--generated", action="store_true", help="Require current output contract")
    parser.add_argument("--complete", action="store_true", help="Require all fresh Solo lanes")
    parser.add_argument("--protect-root", type=Path)
    try:
        validate(parser.parse_args())
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise SystemExit(f"Invalid production data: {exc}") from exc
