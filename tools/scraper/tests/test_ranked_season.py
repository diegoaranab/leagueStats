from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from loltee_scraper import oracle_season, ranked_season
from loltee_scraper.difficulty_history import (
    HistoryValidationError,
    load_history,
    merge_solo_matrix,
    new_history,
    write_history,
)
from loltee_scraper.difficulty_scoring import compute_difficulty_score
from loltee_scraper.ranked_season import ACTIVE_SEASON, RankedSeason, resolve_season
from loltee_scraper.scraper import ScrapeConfig, build_dataset_meta, post_process_data


LEGACY = RankedSeason(2026, ("current", "7d", "14d"))
NEXT = RankedSeason(2027, ("7d",))
DAY = date(2027, 2, 8)  # Synthetic observation date, independent of activation.
KEY = "na|gold|7d|top|Aatrox"
BATCH = "123-1"


def observation(day: date, value: float) -> dict:
    return {"date": day.isoformat(), "delta": 4.2, "win_rate": 51.5, "mastery_gap_pct": value}


def score(history, season, day=DAY, name="Aatrox"):
    return compute_difficulty_score(
        history, region="na", tier="gold", window="7d", lane="top", champion=name,
        current_observation_date=day, current_value=10, season=season,
    )


def dataset(day=DAY, *, season=NEXT, window="7d", value=5, source="fresh"):
    return {
        "meta": {
            "ranked_season": season.year,
            "difficulty_observation": {"source": source, "date": day.isoformat(), "batch": BATCH},
            "generated_at_utc": f"{day}T00:30:00Z",
            "region": "na", "tier": "gold", "window": window,
            "is_partial": False, "failed_lanes": [],
        },
        "data": {"top": [{"name": "Aatrox", "mastery_gap_pct": value}]},
    }


class RankedSeasonTests(unittest.TestCase):
    def test_activation_is_explicit_and_independent(self):
        self.assertEqual(ACTIVE_SEASON, LEGACY)
        self.assertEqual(LEGACY.filename, "difficulty-history.json")
        self.assertEqual(NEXT.filename, "difficulty-history-2027.json")
        for invalid in (None, False, 2026.0, "2026", 2025, 10000, 9999):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                resolve_season(invalid)
        for windows in (("7d", "7d"), ("30d",), None):
            with self.subTest(windows=windows), self.assertRaises(ValueError):
                RankedSeason(2027, windows)
        with patch.object(ranked_season, "REVIEWED_SEASONS", (LEGACY, LEGACY)):
            with self.assertRaises(ValueError):
                resolve_season(2026)
        oracle = oracle_season.ACTIVE_SEASON
        with patch.object(ranked_season, "REVIEWED_SEASONS", (LEGACY, NEXT)):
            with patch.object(ranked_season, "ACTIVE_SEASON", resolve_season(2027)):
                self.assertEqual(ranked_season.ACTIVE_SEASON, NEXT)
                self.assertIs(oracle_season.ACTIVE_SEASON, oracle)
        with patch.object(oracle_season, "ACTIVE_SEASON", oracle_season.OracleSeason(2027, "test")):
            self.assertIs(ranked_season.ACTIVE_SEASON, ACTIVE_SEASON)

    def test_calendar_rollover_does_not_change_the_selected_season_or_policy(self):
        with patch.dict("os.environ", DIFFICULTY_OBSERVATION_BATCH=BATCH):
            for window in LEGACY.eligible_windows:
                meta = build_dataset_meta(
                    config=ScrapeConfig(window=window), generated_at_utc=f"{DAY}T12:00:00Z",
                    warnings=[], failed_lanes=[],
                )
                self.assertEqual(meta["ranked_season"], ACTIVE_SEASON.year)
                self.assertEqual(meta["difficulty_observation"], {
                    "source": "fresh" if window in ACTIVE_SEASON.eligible_windows else "transition",
                    "date": str(DAY), "batch": BATCH,
                })

    def test_republication_cannot_move_the_scoring_date(self):
        history = new_history(season=NEXT)
        history["series"][KEY] = [observation(DAY - timedelta(days=1), 80)]
        item = dataset(source="replay")
        item["meta"]["generated_at_utc"] = f"{DAY + timedelta(days=40)}T12:00:00Z"
        item["data"]["top"][0].update(delta=5, win_rate=50)
        replay = post_process_data(item, difficulty_history=history, season=NEXT)
        self.assertEqual(replay["data"]["top"][0]["difficulty_history_samples"], 2)
        self.assertEqual(replay["meta"]["difficulty_observation"]["source"], "replay")

    def test_missing_current_value_has_zero_samples(self):
        result = post_process_data(dataset(), season=NEXT)
        item = result["data"]["top"][0]
        self.assertEqual(item["difficulty_history_samples"], 0)
        self.assertIsNone(item["difficulty_score"])
        self.assertFalse(item["difficulty_history_applied"])
        with self.assertRaises(ValueError):
            post_process_data(result, season=LEGACY)


class SeasonHistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.solo = self.root / "na/gold"
        self.solo.mkdir(parents=True)
        self.legacy = self.root / LEGACY.filename
        self.future = self.root / NEXT.filename
        self.original = {
            "schema_version": 1, "retention_days": 30, "updated_at_utc": "2027-02-07T00:35:00Z",
            "series": {KEY: [observation(DAY - timedelta(days=i), 80) for i in range(7, 0, -1)]},
        }
        self.legacy.write_text(json.dumps(self.original))

    def merge(self, history, *datasets, day=DAY, season=NEXT):
        windows = []
        for item in datasets:
            window = item["meta"]["window"]
            windows.append(window)
            (self.solo / f"{window}.json").write_text(json.dumps(item))
        return merge_solo_matrix(
            history, self.root, regions=["na"], tiers=["gold"], windows=windows,
            lanes=["top"], observation_date=day, batch=BATCH, season=season,
        )

    def test_legacy_is_preserved_and_never_reinterpreted(self):
        legacy = load_history(self.legacy, season=LEGACY)
        self.assertEqual(legacy, self.original)
        self.assertTrue(score(legacy, LEGACY).history_applied)
        self.assertEqual(score(legacy, NEXT), score(None, NEXT))
        self.assertEqual(score(legacy, NEXT).sample_count, 1)
        with self.assertRaises(HistoryValidationError):
            self.merge(legacy, dataset())
        self.future.write_bytes(self.legacy.read_bytes())
        with self.assertRaises(HistoryValidationError):
            load_history(self.future, season=NEXT)

    def test_new_season_thresholds_retention_reruns_and_rollback(self):
        archive = self.legacy.read_bytes()
        history = load_history(self.future, season=NEXT)
        self.assertEqual(history["series"], {})
        self.assertEqual(load_history(self.future, season=NEXT), history)
        self.assertFalse(self.future.exists())
        for offset in range(36):
            day = DAY + timedelta(days=offset)
            result = score(history, NEXT, day)
            self.assertEqual(result.sample_count, min(offset + 1, 30))
            self.assertEqual(result.history_applied, offset >= 6)
            self.assertEqual(result.value == 10, offset < 6)
            self.assertEqual(score(history, NEXT, day, "Lux").sample_count, 1)
            history = self.merge(history, dataset(day), day=day)
            write_history(self.future, history)
            history = load_history(self.future, season=NEXT)
            self.assertEqual(history, self.merge(history, dataset(day), day=day))
        self.assertEqual(history["ranked_season"], 2027)
        self.assertEqual(len(history["series"][KEY]), 30)
        self.assertEqual(history["series"][KEY][0]["date"], str(DAY + timedelta(days=6)))
        self.assertEqual(self.legacy.read_bytes(), archive)
        self.assertEqual(load_history(self.legacy, season=LEGACY), self.original)
        self.assertEqual(score(history, LEGACY, day).sample_count, 1)
        self.assertEqual(score(self.original, LEGACY, day).sample_count, 1)

    def test_historical_replay_or_transition_cannot_add_or_remove_evidence(self):
        state = self.merge(new_history(season=NEXT), dataset())
        for source in ("historical", "published", "replay", "transition"):
            with self.subTest(source=source):
                item = dataset(value=99, source=source, season=LEGACY)
                self.assertEqual(self.merge(state, item), state)
                self.assertEqual(self.merge(state, item, day=DAY + timedelta(days=35)), state)

    def test_window_hold_and_mixed_replacement(self):
        both = RankedSeason(2027, ("7d", "14d"))
        state = self.merge(new_history(season=both), dataset(), dataset(window="14d"), season=both)
        mixed = self.merge(state, dataset(value=12), dataset(window="14d", value=99))
        self.assertEqual(len(mixed["series"][KEY]), 1)
        self.assertEqual(mixed["series"][KEY][0]["mastery_gap_pct"], 12)
        key14 = KEY.replace("7d", "14d")
        self.assertEqual(mixed["series"][key14], state["series"][key14])
        self.assertEqual(self.merge(state, dataset(), season=RankedSeason(2027)), state)

    def test_stale_batch_date_and_missing_or_ambiguous_metadata_fail_closed(self):
        state = self.merge(new_history(season=NEXT), dataset())
        for change in (
            {"ranked_season": 2026}, {"ranked_season": 2027.0}, {"mode": "teamplay"},
            {"generated_at_utc": "2027-02-07T23:59:59Z"}, {"difficulty_observation": None},
            {"difficulty_observation": {"source": "unknown"}},
            {"difficulty_observation": {"source": "fresh", "date": str(DAY), "batch": "123-2"}},
            {"difficulty_observation": {"source": "fresh", "date": "2027-02-07", "batch": BATCH}},
        ):
            item = dataset()
            item["meta"].update(change)
            with self.subTest(change=change), self.assertRaises(HistoryValidationError):
                self.merge(state, item)
        unmarked = dataset()
        del unmarked["meta"]["ranked_season"], unmarked["meta"]["difficulty_observation"]
        with self.assertRaises(HistoryValidationError):
            self.merge(self.original, unmarked, season=LEGACY)
        yesterday = DAY - timedelta(days=1)
        with self.assertRaisesRegex(HistoryValidationError, "Stale"):
            self.merge(state, dataset(yesterday), day=yesterday)

    def test_malformed_history_and_atomic_write_failures_preserve_existing_bytes(self):
        for payload in (
            "{", "{}", json.dumps(self.original | {"schema_version": True}),
            json.dumps(self.original | {"series": {KEY: [{}]}}),
            json.dumps(self.original | {"retention_days": 1}),
            json.dumps(self.original)[:-1] + ', "series": {}}',
        ):
            self.legacy.write_text(payload)
            with self.subTest(payload=payload), self.assertRaises(HistoryValidationError):
                load_history(self.legacy, season=LEGACY)
            self.assertEqual(self.legacy.read_text(), payload)
        write_history(self.legacy, self.original)
        archive = self.legacy.read_bytes()
        with patch("os.fsync", side_effect=OSError), self.assertRaises(OSError):
            write_history(self.legacy, new_history(season=LEGACY))
        self.assertEqual(self.legacy.read_bytes(), archive)
        self.assertFalse(list(self.root.glob("*.tmp")))
