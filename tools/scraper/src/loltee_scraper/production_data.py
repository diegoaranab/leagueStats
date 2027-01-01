"""Shared production matrix checks for CLI, recovery and dependency-free reuse."""

from collections import Counter
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from types import SimpleNamespace

from .config import DEFAULT_LANES
from .data_io import count_champions, read_json
from .solo_snapshot import (
    digest, original_evidence, require, strings, utc, validate_solo,
)

from .teamplay_availability import AVAILABLE, COVERAGE, PROVENANCE
from .teamplay_snapshot import protect, summary, validate_snapshot

MODES = ("solo", "teamplay")


def validate_entry(entry: dict, dataset: dict, modern: bool) -> None:
    meta = dataset["meta"]
    state = meta.get("availability")
    require(("availability" not in entry and "availability" not in meta) or
            entry["mode"] == "teamplay" and isinstance(state, dict) and entry["availability"] == state,
            "Inconsistent manifest availability")
    expected = "partial" if meta["is_partial"] else "ok"
    has_recovery = "recovery" in dataset
    require(has_recovery == ("recovery" in entry) and (not has_recovery or state),
            "Mismatched recovery contract")
    if state:
        require(set(entry) - {"recovery"} == {"mode", "region", "tier", "window", "path", "status", "availability",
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


def protect_team(root, relative, team, solo, context, lanes):
    path = root / "teamplay" / relative
    if not path.exists() or not (root / relative).exists():
        return
    try:
        prior = read_json(path)
        pool = read_json(root / relative)
        validate_solo(pool, context, lanes, previous=True)
        validate_snapshot(prior, pool, lanes, previous=True)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        if isinstance(exc.__cause__, OSError):
            raise
        print(f"::warning::Invalid prior pair {relative}: {exc}")
        return
    protect(team, solo, prior, pool)


def inspect_publication(root, inputs, *, previous=False, solo_only=False):
    dimensions = {key + "s": sorted({solo["meta"][key] for solo in inputs.values()})
                  for key in ("region", "tier", "window")}
    return inspect_matrix(SimpleNamespace(
        root=root, lanes=DEFAULT_LANES, previous=previous, protect_root=None, solo_only=solo_only,
        complete=False, require_teamplay=False, generated=not previous, **dimensions,
    ))


def inspect_matrix(args):
    if not args.root.is_dir() or args.root.is_symlink():
        raise OSError("Unsafe matrix root")
    for path in args.root.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise OSError("Unsafe matrix path")
    pairs = {}
    historical = served = current_lanes = 0
    bases = set()
    modes = ("solo",) if args.solo_only else MODES
    manifest = read_json(args.root / "manifest.json")
    require(manifest["meta"]["source"] == "loltee_scraper", "Unexpected manifest source")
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
                    validate_snapshot(dataset, solo, args.lanes, previous=args.previous)
                    pairs[relative] = (dataset, solo)
                    if args.protect_root:
                        protect_team(args.protect_root, relative, dataset, solo, context, args.lanes)
                    if "recovery" in dataset:
                        basis = dataset["recovery"]["basis"]
                        if basis is not None:
                            bases.add(digest([[basis[l]["picks"], basis[l]["bans"]] for l in args.lanes]))
                        totals = summary(dataset, solo)
                        require(digest(entry["recovery"]) == digest(totals), "Wrong recovery summary")
                        historical += len(totals["historical_lanes"])
                        served += totals["served_count"]
                    else:
                        served += entry["champion_count"]
                    current_lanes += sum(bool(rows) for rows in dataset["data"].values())
                    info = dataset["meta"]
                    state = info.get("availability")
                    if args.generated:
                        require(state and "recovery" in dataset, "Missing generated Teamplay availability or recovery")
                    sources.add(digest([bool(state), "recovery" in dataset, info.get("oracle_season"),
                                        *(info.get(k) for k in (*PROVENANCE, *COVERAGE, "professional_sample"))]))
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
        if "availability" in info:
            require(utc(manifest["meta"]["generated_at_utc"]) == max(
                utc(t["meta"]["generated_at_utc"]) for t, _ in pairs.values()), "Mismatched publication time")
        require(len(sources) == 1 and len(bases) <= 1, "Mixed Teamplay generations or professional sources")
        if availability["unavailable"]:
            require(len(reasons) == 1 and len(availability) == 1, "Mixed Teamplay failure declarations")
        require(team_count or reasons, "No usable Teamplay evidence or explicit declaration")
        if args.require_teamplay:
            require(team_count, "No recoverable Teamplay evidence here")
    for file in args.root.rglob("*"):
        if not file.is_dir():
            relative = file.relative_to(args.root).as_posix()
            require(relative in expected_files or (not args.solo_only and not args.generated
                    and "availability" not in info and relative in backups), "Unexpected file in publication")
    if args.complete:
        require(len(counts) == 1, "Cannot replace unrecoverable storage with partial acquisition")

    return Matrix(pairs, counts, availability, reasons, info, team_count, served, historical,
                  current_lanes, expected_count)


@dataclass
class Matrix:
    pairs: dict
    counts: Counter
    availability: Counter
    reasons: set
    info: dict
    team_count: int
    served: int
    historical: int
    current_lanes: int
    expected_count: int
