#!/usr/bin/env python3
"""Validate the public matrix, its internal evidence and any replacement of stored data."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# Snapshot reuse and persistence run before/without scraper dependency installation.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools/scraper/src"))

from loltee_scraper.production_data import inspect_matrix


def validate(args):
    result = inspect_matrix(args)
    counts, availability, reasons = result.counts, result.availability, result.reasons
    info, expected_count = result.info, result.expected_count
    if len(counts) > 1:
        print(f"::warning::Degraded Solo acquisition {dict(counts)}")
    lines = ["## Validated publication", "- Solo lanes " + ", ".join(
        f"{key} {counts[key]}" for key in ("fresh", "historical", "insufficient_data", "unavailable"))]
    if not args.solo_only:
        degraded = bool(availability["unavailable"] or availability["insufficient_data"]
                        or result.current_lanes != sum(counts.values()))
        lines.append(f"- Teamplay picks current {result.team_count}, served {result.served}. "
                     f"Lanes current {result.current_lanes}, historical {result.historical}")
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
            eligible = (not degraded and not result.historical and len(counts) == 1
                        and info.get("oracle_source") == "google-drive-api-oauth")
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
    except (KeyError, TypeError, ValueError, OverflowError, AttributeError, IndexError) as exc:
        cause = exc
        while cause.__cause__:
            cause = cause.__cause__
        if isinstance(cause, OSError) and not isinstance(cause, FileNotFoundError):
            raise cause
        print(f"Invalid production data: {exc}", file=sys.stderr)
        sys.exit(3)
