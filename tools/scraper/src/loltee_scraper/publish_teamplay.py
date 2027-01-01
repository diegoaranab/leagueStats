"""Assemble one publication from a validated, immutable Solo artifact and a resolution report."""

from __future__ import annotations

import argparse
import shutil
import tempfile
from dataclasses import asdict
from pathlib import Path

from .build_teamplay import build_teamplay_dataset
from .config import DEFAULT_LANES
from .data_io import count_champions, read_json, write_json
from .manifest import sort_manifest_entries
from .oracle_download import validate_oracle_csv
from .oracle_season import ACTIVE_SEASON as ORACLE
from .oracle_teamplay import InsufficientEvidence, load_oracle_teamplay_snapshot
from .production_data import inspect_publication
from .ranked_season import ACTIVE_SEASON as RANKED
from .solo_snapshot import digest, require, utc, validate_solo
from .teamplay_availability import (
    AVAILABLE, BUILD_FAILED, COVERAGE, NO_EVIDENCE, NO_SOURCE,
    placeholder, source_fields, validate_source, validate_teamplay,
)

from .teamplay_history import recover
from .teamplay_snapshot import attempt, check_scores, scoring_basis, summary

# Catch only inside professional computation. Reads, writes, input validation and
# final artifact verification must never turn into a successful degradation.
COMPUTATION_ERRORS = (ArithmeticError, LookupError, TypeError, ValueError, RuntimeError, AttributeError)


def resolve_inputs(csv: Path, metadata: dict) -> tuple[dict | None, dict]:
    selected = utc(metadata["selected_at"])
    if metadata["state"] == "FAILED":
        require(metadata["source"] == "none" and metadata["checksum_verified"] is False
                and metadata["cache_updated"] is False and metadata["attempts"]
                and all(a["outcome"] == "rejected" for a in metadata["attempts"])
                and all(metadata[k] is None for k in (
                    "sha256", "downloaded_at", "last_match_at", "download_age_seconds", "data_age_seconds",
                    "row_count", "valid_record_count", "game_count", "size_bytes", "content_changed")),
                "Invalid failed Oracle resolution")
        return NO_SOURCE, {}
    require((metadata["state"], metadata["source"]) in (
        ("FRESH", "google-drive-api-oauth"), ("CACHED", "cache")
    ) and metadata["checksum_verified"] is True, "Unverified Oracle resolution")
    fields = source_fields(metadata)
    validate_source({**fields, "oracle_season": ORACLE.year})
    # An artifact changed after a successful resolution is an integrity failure.
    report = validate_oracle_csv(csv, expected_year=ORACLE.year, not_after=selected)
    require(all(metadata[k] == value for k, value in asdict(report).items()), "Oracle artifact changed")
    if RANKED.year != ORACLE.year:
        return NO_SOURCE, {}
    return None, fields


def compute(inputs: dict, csv: Path, metadata: dict) -> dict:
    failure, source = resolve_inputs(csv, metadata)
    coverage = {}
    if not failure:
        try:
            pro = load_oracle_teamplay_snapshot(
                csv, expected_year=ORACLE.year, not_after=utc(metadata["selected_at"]),
            )
        except InsufficientEvidence:
            failure = NO_EVIDENCE
        except COMPUTATION_ERRORS as exc:
            print(f"::warning::Competitive aggregation failed ({type(exc).__name__})")
            failure = BUILD_FAILED

    if not failure:
        coverage = {key: getattr(pro, key) for key in COVERAGE} | pro.sample()
        staged = {}
        for path, solo in inputs.items():
            context = {key: solo["meta"][key] for key in ("region", "tier", "window")}
            try:
                team = build_teamplay_dataset(solo_dataset=solo, pro_snapshot=pro,
                                              oracle_metadata=metadata, **context)
                # Validate even an empty computed result before classifying scarcity.
                require("availability" not in team["meta"] and all(
                    team["meta"][key] == value for key, value in {**source, **coverage}.items()
                ), "Builder changed professional provenance")
                validate_teamplay(team, solo, DEFAULT_LANES)
                if any(team["data"].values()):
                    team["meta"].update(availability=AVAILABLE, oracle_season=ORACLE.year)
                else:
                    team = placeholder(solo, NO_EVIDENCE, source, coverage)
                validate_teamplay(team, solo, DEFAULT_LANES)
                basis = scoring_basis(solo, pro) if team["meta"]["availability"] == AVAILABLE else None
                check_scores(team, solo, basis)
                team["recovery"] = dict(version=1, basis=basis)
                digest(team)
            except COMPUTATION_ERRORS as exc:
                print(f"::warning::Teamplay computation failed for {path} ({type(exc).__name__})")
                failure = BUILD_FAILED
                staged.clear()
                break
            staged[path] = team
        if not failure:
            return staged

    print(f"::warning::Teamplay unavailable ({failure['reason']})")
    return {path: dict(placeholder(solo, failure, source, coverage), recovery=dict(version=1, basis=None))
            for path, solo in inputs.items()}


def publish(solo_root: Path, output: Path, csv: Path, metadata_path: Path, *,
            previous_root: Path | None = None, revision: str | None = None) -> None:
    if previous_root:
        for path in (output, solo_root):
            require(not path.resolve().is_relative_to(previous_root.resolve())
                    and not previous_root.resolve().is_relative_to(path.resolve()), "Overlapping storage")
    require(not output.is_symlink() and not output.exists() and not output.resolve().is_relative_to(solo_root.resolve()),
            "Publication requires an isolated empty destination")
    manifest = read_json(solo_root / "manifest.json")
    inputs = {}
    for entry in manifest["datasets"]:
        context = tuple(entry[key] for key in ("region", "tier", "window"))
        region, tier, window = context
        relative = Path(region, tier, f"{window}.json")
        require(entry["mode"] == "solo" and relative not in inputs and
                entry["path"] == f"/data/{relative}" and (solo_root / relative).resolve().is_relative_to(
                    solo_root.resolve()), "Unexpected Solo path")
        solo = read_json(solo_root / relative)
        validate_solo(solo, context, DEFAULT_LANES)
        require(entry["sha256"] == digest(solo), "Solo checksum mismatch")
        inputs[relative] = solo
    require(any(item["state"] == "fresh" for solo in inputs.values()
                for item in solo["meta"]["lane_states"].values()), "No fresh Solo evidence")
    inspect_publication(solo_root, inputs, solo_only=True)
    teams = compute(inputs, csv, read_json(metadata_path))

    recover(teams, inputs, previous_root, revision)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        stage = Path(directory) / "data"
        shutil.copytree(solo_root, stage)
        entries = list(manifest["datasets"])
        for entry in manifest["datasets"]:
            path = Path(entry["path"].removeprefix("/data/"))
            solo = read_json(stage / path)
            require(digest(solo) == entry["sha256"] == digest(inputs[path]), "Solo changed during generation")
            team = teams[path]
            validate_teamplay(attempt(team), solo, DEFAULT_LANES)
            meta = team["meta"]
            write_json(stage / "teamplay" / path, team)
            status = "partial" if meta["is_partial"] else "ok"
            if meta["availability"] != AVAILABLE:
                status = meta["availability"]["state"]
            entries.append({
                **{key: meta[key] for key in ("mode", "region", "tier", "window", "generated_at_utc",
                                              "availability", "failed_lanes", "warnings", "is_partial")},
                "path": f"/data/teamplay/{path}", "status": status,
                "recovery": summary(team, solo),
                "champion_count": count_champions(team["data"]), "sha256": digest(team),
            })
        manifest["datasets"] = sort_manifest_entries(entries)
        manifest["supported"]["modes"] = ["solo", "teamplay"]
        manifest["meta"]["generated_at_utc"] = max(t["meta"]["generated_at_utc"] for t in teams.values())
        write_json(stage / "manifest.json", manifest)
        inspect_publication(stage, inputs)
        stage.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("solo-root", "output-root", "oe-csv", "oracle-metadata"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--previous-root", type=Path)
    parser.add_argument("--revision", help="Pinned production-data SHA, absent on first publication")
    args = parser.parse_args()
    publish(args.solo_root, args.output_root, args.oe_csv, args.oracle_metadata,
            previous_root=args.previous_root, revision=args.revision)
