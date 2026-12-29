"""Replay frozen Solo inputs with the scraper selected by PYTHONPATH.

Usage: python tools/scraper/tests/replay_difficulty.py DATA_ROOT HISTORY_FILE > scores.json
Compare outputs from separate baseline and candidate interpreters with cmp.
"""

import json
import sys
from pathlib import Path

from loltee_scraper.difficulty_history import load_history
from loltee_scraper.scraper import ScrapeConfig, build_dataset_meta, post_process_data


def main(data_root: Path, history_file: Path) -> None:
    history = load_history(history_file)
    manifest = json.loads((data_root / "manifest.json").read_text())
    results = {}
    for entry in manifest["datasets"]:
        if entry["mode"] != "solo":
            continue
        path = entry["path"].removeprefix("/data/")
        dataset = json.loads((data_root / path).read_text())
        meta = dataset["meta"]
        if meta.get("is_partial") or any(
            state["state"] != "fresh" for state in meta.get("lane_states", {}).values()
        ):
            raise ValueError(f"Replay requires healthy Solo evidence in {path}")
        config = ScrapeConfig(region=meta["region"], tier=meta["tier"], window=meta["window"])
        dataset["meta"] = build_dataset_meta(
            config=config,
            generated_at_utc=meta["generated_at_utc"],
            failed_lanes=meta["failed_lanes"],
            warnings=meta["warnings"],
        )
        # Pre-season-aware interpreters only supported the legacy 2026 input.
        if meta.get("ranked_season", 2026) != dataset["meta"].get("ranked_season", 2026):
            raise ValueError(f"Cannot replay a different season in {path}")
        for lane in dataset["data"].values():
            for champion in lane:
                for field in list(champion):
                    if field.startswith(("difficulty", "mastery_gap")) or field in (
                        "filtered_rank", "best_win_est"
                    ):
                        del champion[field]
        result = post_process_data(dataset, difficulty_history=history)
        # These two provenance fields are the only intentional additions.
        result["meta"].pop("difficulty_observation", None)
        result["meta"].pop("ranked_season", None)
        results[path] = result

    if not results:
        raise ValueError("No Solo datasets to compare")
    json.dump(results, sys.stdout, sort_keys=True, allow_nan=False)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
