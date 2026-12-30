"""Small scored fixtures shared by offline snapshot, Pages and writer tests."""

from pathlib import Path

from loltee_scraper.build_teamplay import build_teamplay_dataset
from loltee_scraper.config import DEFAULT_LANES
from loltee_scraper.data_io import count_champions, write_json
from loltee_scraper.oracle_teamplay import OracleChampionStats, OracleRoleStats, OracleTeamplaySnapshot
from loltee_scraper.ranked_season import ACTIVE_SEASON
from loltee_scraper.scraper import ScrapeConfig, build_dataset_meta, post_process_data
from loltee_scraper.solo_snapshot import digest, resolve_lanes

STAMP = "2026-12-18T12:23:00Z"


def solo(*, at=STAMP, batch="1-1", season=ACTIVE_SEASON, context=("na", "iron", "current"),
         lanes=DEFAULT_LANES, previous=None, reasons=None, value=5, legacy=False, champion="Aatrox"):
    reasons = reasons or {}
    config = ScrapeConfig(*context)
    meta = build_dataset_meta(config=config, generated_at_utc=at, failed_lanes=[], warnings=[])
    meta["ranked_season"] = season.year
    meta["difficulty_observation"].update(
        batch=batch, source="fresh" if config.window in season.eligible_windows else "transition",
    )
    data = {}
    attempts = {}
    for lane in lanes:
        reason = reasons.get(lane)
        data[lane] = [] if reason else [{
            "name": champion, "lane": lane, "tier": "A", "rank": 3,
            "win_rate": 100 - value, "delta": value, "pick_rate": 1.0, "ban_rate": 2, "pbi": 1,
        }]
        count = int(not reason or reason == "no_eligible")
        attempts[lane] = dict(
            reason=reason, acquired_at_utc=at, warnings=[],
            diagnostics=dict(observed=count, valid=count, malformed=0,
                             rejected=int(reason == "no_eligible"), accepted=int(not reason)),
        )
    result = post_process_data(dict(meta=meta, data=data), season=season)
    return result if legacy else resolve_lanes(result, attempts, previous, season=season)


def teamplay(source, *, warning=False, without_pro=()):
    lanes = source["data"]
    pro = OracleTeamplaySnapshot(
        ["LCK"], ["16.10"], 10,
        {("aatrox", lane): OracleRoleStats(5, 0.25, 3, 0.6, 5, 1, 0) for lane in lanes if lane not in without_pro},
        {"aatrox": OracleChampionStats(0, 0, 1, 5)},
        {lane: 0.25 for lane in lanes}, {lane: 0 for lane in lanes}, 0,
        warning, ["Oracle competitive slice includes rows where datacompleteness != 'complete'."] if warning else [],
        0, 0,
    )
    result = build_teamplay_dataset(solo_dataset=source, pro_snapshot=pro, region="na",
                                    tier="iron", window="current")
    result["data"] = {lane: result["data"][lane] for lane in lanes}
    return result


def write_snapshot(root, *, source=None, warning=False, without_pro=()):
    source = source or solo(lanes=["top"], legacy=True)
    entries = []
    team = teamplay(source, warning=warning, without_pro=without_pro)
    for mode, dataset in (("solo", source), ("teamplay", team)):
        relative = Path("na/iron/current.json")
        if mode == "teamplay":
            relative = "teamplay" / relative
        write_json(root / relative, dataset)
        meta = dataset["meta"]
        entry = {key: meta[key] for key in (
            "region", "tier", "window", "generated_at_utc", "is_partial", "failed_lanes", "warnings",
        )}
        entry.update(mode=mode, path=f"/data/{relative}", status="partial" if meta["is_partial"] else "ok",
                     champion_count=count_champions(dataset["data"]))
        if "lane_states" in source["meta"]:
            entry["sha256"] = digest(dataset)
        entries.append(entry)
    write_json(root / "manifest.json", {
        "meta": {"source": "loltee_scraper", "generated_at_utc": entries[-1]["generated_at_utc"]},
        "supported": {"regions": ["na"], "tiers": ["iron"], "windows": ["current"],
                      "lanes": list(source["data"]), "modes": ["solo", "teamplay"]},
        "datasets": entries,
    })


def solo_artifact(root, *datasets):
    entries = []
    for data in datasets:
        meta = data["meta"]
        path = Path(meta["region"], meta["tier"], meta["window"] + ".json")
        write_json(root / path, data)
        entries.append({
            **{k: meta[k] for k in ("region", "tier", "window", "generated_at_utc", "is_partial",
                                   "failed_lanes", "warnings")},
            "mode": "solo", "path": f"/data/{path}", "sha256": digest(data),
            "status": "partial" if meta["is_partial"] else "ok",
            "champion_count": count_champions(data["data"]),
        })
    supported = {k + "s": sorted({e[k] for e in entries}) for k in ("tier", "region", "window")}
    write_json(root / "manifest.json", {
        "meta": {"source": "loltee_scraper", "generated_at_utc": entries[-1]["generated_at_utc"]},
        "supported": dict(supported, modes=["solo"], lanes=DEFAULT_LANES),
        "datasets": entries,
    })


def publish_outage(root):
    """Turn an isolated two-mode test fixture into a real failed-source publication."""
    from datetime import datetime
    from tempfile import TemporaryDirectory
    from unittest.mock import patch

    from loltee_scraper.data_io import read_json
    from loltee_scraper.oracle_download import OracleDownloader
    from loltee_scraper.publish_teamplay import publish

    with TemporaryDirectory() as tmp:
        stage = Path(tmp)
        solo_artifact(stage / "solo", read_json(root / "na/iron/current.json"))
        report, csv = stage / "metadata.json", stage / "missing"
        with patch("loltee_scraper.oracle_download.download_authenticated", side_effect=TimeoutError):
            OracleDownloader(attempts=1, now=lambda: datetime.fromisoformat(STAMP)).resolve(
                file_id="test", output_path=csv, metadata_path=report)
        publish(stage / "solo", stage / "out", csv, report)
        for path in (stage / "out").rglob("*.json"):
            write_json(root / path.relative_to(stage / "out"), read_json(path))
