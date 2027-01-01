"""Cross-check accepted CSV records, competitive coverage and published availability."""

import csv
from datetime import datetime
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from loltee_scraper.config import DEFAULT_LANES
from loltee_scraper.data_io import read_json
from loltee_scraper.oracle_download import CsvValidationError, DownloadState, OracleDownloader, validate_oracle_csv
from loltee_scraper.oracle_teamplay import load_oracle_teamplay_snapshot, select_latest_patches
from loltee_scraper.publish_teamplay import publish
from loltee_scraper.teamplay_availability import AVAILABLE, NO_EVIDENCE
from snapshot_fixtures import solo, solo_artifact
from test_oracle_download import REQUIRED_FIELDS, write_csv

ROOT = Path(__file__).resolve().parents[3]
REL = Path("lan/iron/7d.json")
NOW = datetime.fromisoformat("2026-12-30T08:00:00Z")


def write_rows(path, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=REQUIRED_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def threshold_csv(path, case):
    write_csv(path, games=1100)
    with path.open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    for i, row in enumerate(rows):
        row["league"] = "LCK" if i < 60 else "OTHER"
        if i % 12 == 0:
            row["champion"] = "Gwen"
    fifth = 4 * 12
    if case == "removed":
        rows.pop(fifth)
    elif case == "patches":
        rows.extend(dict(rows[0], gameid="", patch=f"16.{n}") for n in (21, 22, 23))
    elif case == "unusable":
        for row in rows[:60]:
            row["side"] = ""
    elif case != "valid":
        rows[fifth][case] = ""
    write_rows(path, rows)


def publish_case(root, dataset, case, *, cache=None):
    selected = root / "selected.csv"
    metadata = root / "metadata.json"
    solo_artifact(root / "solo", dataset)

    def download(_, path, **kw):
        if case == "offline":
            raise TimeoutError
        threshold_csv(path, case)

    with patch("loltee_scraper.oracle_download.download_authenticated", side_effect=download):
        report = OracleDownloader(attempts=1, now=lambda: NOW).resolve(
            file_id="fixture", output_path=selected, metadata_path=metadata, cache_path=cache)
    with patch("loltee_scraper.build_teamplay.datetime") as clock, \
            patch("loltee_scraper.teamplay_availability.datetime", clock):
        clock.now.return_value = NOW
        publish(root / "solo", root / "out", selected, metadata)
    subprocess.run([
        sys.executable, "-S", ".github/scripts/validate-production-data.py",
        "--generated", "--root", str(root / "out"), "--regions", "lan", "--tiers", "iron",
        "--windows", "7d", "--lanes", *DEFAULT_LANES,
    ], cwd=ROOT, check=True, stdout=subprocess.PIPE, text=True)
    return report, read_json(root / "out/teamplay" / REL)


class OracleEvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "source.csv"

    def test_five_pick_threshold_and_invalid_patches(self):
        dataset = solo(context=("lan", "iron", "7d"), champion="Gwen")
        for case, valid, count, expected in (
            ("valid", 13200, 5, AVAILABLE),
            ("removed", 13199, 4, NO_EVIDENCE),
            ("participantid", 13199, 4, NO_EVIDENCE),
            ("result", 13199, 4, NO_EVIDENCE),
            ("side", 13199, 4, NO_EVIDENCE),
            ("unusable", 13140, 0, NO_EVIDENCE),
            ("patches", 13200, 5, AVAILABLE),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory(dir=self.root) as tmp:
                path = Path(tmp)
                report, team = publish_case(path, dataset, case)
                self.assertEqual(report.state, DownloadState.FRESH)
                self.assertEqual(report.valid_record_count, valid)
                self.assertEqual(read_json(path / "out" / REL), dataset)
                self.assertEqual(team["meta"]["availability"], expected)
                if expected == AVAILABLE:
                    self.assertEqual([(r["name"], r["pro_pick_count"]) for r in team["data"]["top"]],
                                     [("Gwen", 5)])
                else:
                    self.assertFalse(any(team["data"].values()))
                if count:
                    snapshot = load_oracle_teamplay_snapshot(path / "selected.csv", expected_year=2026, not_after=NOW)
                    self.assertEqual(snapshot.patches_used, ["16.20"])
                    self.assertEqual(snapshot.total_games_filtered, 5)
                    self.assertEqual(snapshot.role_stats["gwen", "top"].pro_pick_count, count)
                    self.assertEqual(snapshot.champion_stats["gwen"].pro_ban_count, 0)
                else:
                    self.assertNotIn("total_games_filtered", team["meta"])

    def test_cache_filters_invalid_pick_until_healthy_live_restoration(self):
        dataset = solo(context=("lan", "iron", "7d"), champion="Gwen")
        cache = self.root / "cache.csv"
        for case, state, expected in (
            ("participantid", DownloadState.FRESH, NO_EVIDENCE),
            ("offline", DownloadState.CACHED, NO_EVIDENCE),
            ("valid", DownloadState.FRESH, AVAILABLE),
        ):
            path = self.root / case
            report, team = publish_case(path, dataset, case, cache=cache)
            self.assertEqual(report.state, state)
            self.assertEqual(team["meta"]["availability"], expected)
            self.assertEqual(read_json(path / "out" / REL), dataset)

    def set_rows(self, *rows):
        # Padding keeps the global file ratio above 95% without contributing to the competitive slice.
        write_rows(self.path, [dict(self.player, league="OTHER", gameid=f"other-{i}") for i in range(60)]
                   + list(rows))
        report = validate_oracle_csv(self.path, not_after=NOW, min_bytes=1)
        return report.valid_record_count - 60

    player = dict(gameid="one", league="LCK", patch="16.20", year="2026", date="2026-02-01",
                  side="Blue", position="top", participantid="id-1", champion="Gwen", result="1",
                  datacompleteness="complete")

    def snapshot(self):
        return load_oracle_teamplay_snapshot(self.path, expected_year=2026, not_after=NOW)

    def test_rejections_agree_before_selection_denominators_and_statistics(self):
        for field, value in (
            ("participantid", ""), ("participantid", "  "), ("result", ""), ("result", "2"),
            ("result", "0.0"), ("champion", " "), ("gameid", ""), ("league", ""), ("patch", ""),
            ("side", "green"), ("side", ""), ("position", "coach"), ("date", ""), ("date", "invalid"),
            ("year", "x"), ("year", "2027"), ("date", "2025-12-31"),
            ("date", "2026-01-01T00:30:00+01:00"),
        ):
            with self.subTest(field=field, value=value):
                bad = dict(self.player, gameid="bad", datacompleteness="partial", result="0")
                bad[field] = value
                newer = dict(bad, patch="16.21") if field != "patch" else bad
                self.assertEqual(self.set_rows(self.player, bad, newer), 1)
                snapshot = self.snapshot()
                self.assertEqual(snapshot.patches_used, ["16.20"])
                self.assertEqual(snapshot.total_games_filtered, 1)
                self.assertFalse(snapshot.is_partial)
                role = snapshot.role_stats["gwen", "top"]
                self.assertEqual((role.pro_pick_count, role.pro_win_count, role.pro_win_rate), (1, 1, 1))
                self.assertEqual(role.pro_role_pick_rate, 0.5)

    def test_sample_uses_distinct_games_after_validation_and_both_filters(self):
        # The newest valid *file* row is outside the competition. Neither a
        # later date on an older patch nor a rejected row belongs in the sample.
        late = dict(self.player, gameid="late", date="2026-04-01", league="LEC")
        self.set_rows(
            self.player, self.player,
            dict(self.player, gameid="two", league="LPL", date="2026-03-01T01:00:00+01:00", patch="16.19"),
            dict(self.player, gameid="three", league="LCK", patch="16.18", datacompleteness="partial"),
            dict(late, league="OTHER", date="2026-05-01"), dict(late, patch="16.17"),
            dict(late, year="2027"), dict(late, side="green"), dict(late, result=""),
        )
        report = validate_oracle_csv(self.path, not_after=NOW, min_bytes=1)
        self.assertEqual(datetime.fromisoformat(report.last_match_at), datetime.fromisoformat("2026-05-01T00:00:00Z"))
        pro = self.snapshot()
        self.assertEqual(pro.patches_used, ["16.18", "16.19", "16.20"])
        self.assertEqual(pro.total_games_filtered, 3)
        self.assertEqual(pro.duplicate_pick_rows_skipped, 1)
        self.assertIn("LEC", pro.leagues_used)
        self.assertEqual(pro.sample(), {"professional_sample": {
            "leagues": ["LCK", "LPL"], "last_match_at": "2026-03-01T00:00:00+00:00",
            "incomplete_records": True,
        }})

    def test_rejected_player_does_not_claim_slot_or_mark_coverage_partial(self):
        bad = dict(self.player, participantid="", champion="Jax", result="0", datacompleteness="partial")
        self.assertEqual(self.set_rows(bad, self.player), 1)
        snapshot = self.snapshot()
        self.assertEqual(snapshot.duplicate_pick_rows_skipped, 0)
        self.assertFalse(snapshot.is_partial)
        self.assertEqual(set(snapshot.role_stats), {("gwen", "top")})
        self.assertEqual(snapshot.role_stats["gwen", "top"].pro_win_rate, 1)

    def test_team_bans_require_valid_side_but_no_player_fields(self):
        team = dict(self.player, position="team", champion="", participantid="", result="", ban1="Gwen")
        bad = dict(team, side="green", ban2="Jax")
        missing = dict(team, gameid="bad", side="", ban1="Singed")
        self.assertEqual(self.set_rows(bad, missing, team, self.player), 2)
        snapshot = self.snapshot()
        self.assertEqual(snapshot.total_games_filtered, 1)
        self.assertEqual(snapshot.duplicate_bans_skipped, 0)
        self.assertEqual(set(snapshot.champion_stats), {"gwen"})
        self.assertEqual(snapshot.champion_stats["gwen"].pro_ban_count, 1)

    def test_partial_observations_remain_eligible_and_timestamps_use_utc(self):
        partial = dict(self.player, datacompleteness="partial", date="2025-12-31T23:30:00-01:00",
                       side=" red ", position=" TOP ", patch="16.01", participantid="opaque")
        self.assertEqual(self.set_rows(partial), 1)
        snapshot = self.snapshot()
        self.assertEqual(snapshot.patches_used, ["16.01"])
        self.assertTrue(snapshot.is_partial)
        self.assertTrue(any("datacompleteness" in warning for warning in snapshot.warnings))
        self.assertEqual(snapshot.role_stats["gwen", "top"].pro_win_rate, 1)

    def test_legacy_schema_is_only_for_undated_local_fixtures(self):
        legacy = Path(__file__).parent / "fixtures/oracle_patch_selection.csv"
        self.assertTrue(select_latest_patches(legacy, leagues=["LCK"]))
        self.assertEqual(select_latest_patches(legacy, leagues=["LCK"], expected_year=2026), [])
        self.assertEqual(self.set_rows(dict(self.player, year="", date="")), 0)
        self.assertEqual(select_latest_patches(self.path, leagues=["LCK"]), [])

    def test_future_match_still_rejects_file_and_cannot_select_newer_patch(self):
        future = dict(self.player, patch="16.21", date="2026-12-30T08:00:01Z")
        with self.assertRaisesRegex(CsvValidationError, "future match"):
            self.set_rows(self.player, future)
        self.assertEqual(self.snapshot().patches_used, ["16.20"])
