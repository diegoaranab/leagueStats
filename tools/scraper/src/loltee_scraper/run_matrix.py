from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

from .config import DEFAULT_LANES, SUPPORTED_REGIONS, SUPPORTED_TIERS, SUPPORTED_WINDOWS
from .data_io import count_champions
from .difficulty_history import load_history
from .manifest import load_manifest, merge_manifest, write_manifest
from .solo_snapshot import digest
from .scraper import ScrapeConfig, scrape_to_file


def main() -> None:
    parser = argparse.ArgumentParser(description="Run scraper across region/tier/window matrix.")
    parser.add_argument("--output-root", default="apps/web/public/data")
    parser.add_argument("--previous-root", type=Path, help="Isolated validated production data.")
    parser.add_argument("--regions", nargs="+", default=SUPPORTED_REGIONS, choices=SUPPORTED_REGIONS)
    parser.add_argument("--tiers", nargs="+", default=SUPPORTED_TIERS, choices=SUPPORTED_TIERS)
    parser.add_argument("--windows", nargs="+", default=SUPPORTED_WINDOWS, choices=SUPPORTED_WINDOWS)
    parser.add_argument("--lanes", nargs="+", default=DEFAULT_LANES, choices=DEFAULT_LANES)
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--fail-fast", action="store_true")
    parser.add_argument(
        "--difficulty-history-file",
        type=Path,
        help="Optional history file for the configured ranked season (read-only).",
    )
    args = parser.parse_args()

    difficulty_history = None
    if args.difficulty_history_file is not None:
        if not args.difficulty_history_file.is_file():
            parser.error(
                f"explicit difficulty history file does not exist: "
                f"{args.difficulty_history_file}"
            )
        difficulty_history = load_history(args.difficulty_history_file)

    output_root = Path(args.output_root)
    if args.previous_root:
        previous = args.previous_root.resolve()
        if (not previous.is_dir() or previous.is_relative_to(output_root.resolve())
                or output_root.resolve().is_relative_to(previous)):
            parser.error("Previous production data must be readable and isolated from output")
    output_root.mkdir(parents=True, exist_ok=True)

    datasets: List[Dict[str, object]] = []

    for region in args.regions:
        for tier in args.tiers:
            for window in args.windows:
                rel_path = f"{region}/{tier}/{window}.json"
                output_path = output_root / rel_path

                print(f"[INFO] Running scrape for region={region} tier={tier} window={window}")
                entry: Dict[str, object] = {
                    "mode": "solo",
                    "region": region,
                    "tier": tier,
                    "window": window,
                    "path": f"/data/{rel_path}",
                    "status": "ok",
                    "generated_at_utc": None,
                    "is_partial": False,
                    "failed_lanes": [],
                    "warnings": [],
                    "champion_count": 0,
                }

                try:
                    result = scrape_to_file(
                        config=ScrapeConfig(
                            region=region,
                            tier=tier,
                            window=window,
                            lanes=list(args.lanes),
                            output_path=output_path,
                            previous_path=args.previous_root / rel_path if args.previous_root else None,
                        ),
                        headless=not args.headed,
                        difficulty_history=difficulty_history,
                    )
                    meta = result.get("meta", {})
                    entry["generated_at_utc"] = meta.get("generated_at_utc")
                    entry["is_partial"] = bool(meta.get("is_partial"))
                    entry["failed_lanes"] = list(meta.get("failed_lanes", []))
                    entry["warnings"] = list(meta.get("warnings", []))
                    entry["sha256"] = digest(result)
                    entry["champion_count"] = count_champions(result.get("data", {}))
                    if entry["is_partial"]:
                        entry["status"] = "partial"
                except Exception as exc:  # noqa: BLE001
                    entry["status"] = "error"
                    entry["generated_at_utc"] = datetime.now(timezone.utc).isoformat()
                    entry["is_partial"] = True
                    entry["failed_lanes"] = list(args.lanes)
                    entry["warnings"] = [f"Dataset generation failed: {exc}"]
                    entry["error"] = str(exc)
                    print(f"[ERROR] Failed region={region} tier={tier} window={window}: {exc}")
                    if args.fail_fast:
                        raise

                datasets.append(entry)

    manifest_path = output_root / "manifest.json"
    existing_manifest = load_manifest(manifest_path)
    manifest = merge_manifest(
        existing_manifest=existing_manifest,
        new_entries=datasets,
        regions=list(args.regions),
        tiers=list(args.tiers),
        windows=list(args.windows),
        lanes=list(args.lanes),
        modes=["solo"],
    )
    write_manifest(manifest_path, manifest)
    print(f"[DONE] Wrote manifest to {manifest_path}")


if __name__ == "__main__":
    main()
