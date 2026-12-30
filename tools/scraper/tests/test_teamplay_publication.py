"""Real resolver, staged selection, artifact gates and writer with offline inputs."""

from datetime import date, datetime, timedelta
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import yaml

from loltee_scraper import publish_teamplay as publication
from loltee_scraper.build_teamplay import build_teamplay_dataset
from loltee_scraper.config import DEFAULT_LANES
from loltee_scraper.data_io import read_json, write_json
from loltee_scraper.difficulty_history import load_history, new_history, write_history
from loltee_scraper.oracle_download import DownloadState, OracleDownloader, main as download_main
from loltee_scraper.oracle_season import ACTIVE_SEASON as ORACLE
from loltee_scraper.oracle_drive_api import DiagnosticError
from loltee_scraper.ranked_season import RankedSeason
from loltee_scraper.solo_snapshot import digest
from loltee_scraper.teamplay_availability import AVAILABLE, BUILD_FAILED, NO_EVIDENCE, NO_SOURCE
from snapshot_fixtures import solo, solo_artifact
from test_oracle_download import write_csv

ROOT = Path(__file__).resolve().parents[3]
REL = Path("na/iron/current.json")
STAMP = datetime.fromisoformat("2026-01-04T15:00:00Z")
LIVE = "loltee_scraper.oracle_download.download_authenticated"


class PublicationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.csv = self.root / "selected.csv"
        self.cache = self.root / "cache.csv"
        self.report = self.root / "source.json"
        self.solo = self.root / "solo-input"
        self.out = self.root / "selected"
        old = solo(at="2026-01-02T12:00:00Z")
        self.mixed = solo(previous=old, batch="99-1", at="2026-01-03T12:00:00Z",
                          reasons={"bottom": "incomplete_load"})
        solo_artifact(self.solo, self.mixed)
        self.fixture = self.root / "fixture.csv"
        write_csv(self.fixture, games=1100, match_at=STAMP - timedelta(days=3))
        raw = self.fixture.read_bytes().replace(b"Champion 1,", b"Aatrox,")
        self.fixture.write_bytes(raw.replace(b"complete,", b"partial,", 1))

    def resolve(self, error=None, *, age=0):
        def fetch(_, path, **kwargs):
            if error:
                raise error
            shutil.copyfile(self.fixture, path)

        with patch(LIVE, side_effect=fetch):
            return OracleDownloader(attempts=1, cache_max_age_hours=48,
                                    now=lambda: STAMP + timedelta(seconds=age)).resolve(
                file_id="fixture", output_path=self.csv, cache_path=self.cache, metadata_path=self.report)

    def validate(self, *, ok=True, additional=()):
        result = subprocess.run([
            sys.executable, "-S", ".github/scripts/validate-production-data.py",
            "--root", str(self.out), "--generated", "--regions", "na",
            "--tiers", "iron", "--windows", "current", *additional, "--lanes", *DEFAULT_LANES,
        ], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stderr + result.stdout)

    def select(self, expected, *, additional=()):
        publication.publish(self.solo, self.out, self.csv, self.report)
        self.validate(additional=additional)
        self.assertEqual(read_json(self.out / REL), self.mixed)
        team = read_json(self.out / "teamplay" / REL)
        self.assertEqual(team["meta"]["availability"], expected)
        self.assertEqual(team["data"]["bottom"], [])
        self.assertEqual(any(team["data"].values()), expected == AVAILABLE)
        return team

    def test_only_explicit_exhaustion_is_recoverable_and_preview_reports_failure(self):
        args = ["--file-id", ORACLE.file_id, "--output", str(self.csv),
                "--metadata", str(self.report), "--require-production-current", "--attempts", "1"]
        with patch(LIVE, side_effect=TimeoutError()):
            self.assertEqual(download_main(args), 1)
            self.assertEqual(download_main([*args, "--allow-unavailable"]), 0)
        self.assertEqual(read_json(self.report)["state"], "FAILED")
        for name in ("deploy-pages", "scrape-data"):
            workflow = yaml.load((ROOT / f".github/workflows/{name}.yml").read_text(), yaml.BaseLoader)
            steps = next(iter(workflow["jobs"].values()))["steps"]
            runs = {step["name"]: step["run"] for step in steps if "run" in step}
            names = [s["name"] for s in steps]
            self.assertLess(names.index("Generate Solo Queue datasets"), names.index("Validate and pin Solo acquisition"))
            self.assertLess(names.index("Validate and pin Solo acquisition"), names.index("Resolve Oracle's Elixir CSV"))
            self.assertIn("--allow-unavailable", runs["Resolve Oracle's Elixir CSV"])
            if name == "deploy-pages":
                self.assertLess(names.index("Upload Solo matrix for difficulty history"),
                                names.index("Select configured Oracle season"))
            dest = self.root / name
            summary = self.root / f"{name}.txt"
            env = dict(os.environ, RUNNER_TEMP=str(self.root), PREVIOUS_ROOT="prior", REFRESH="true",
                       SOLO_OUTPUT_ROOT=str(dest), DATA_REGIONS="na", DATA_TIERS="iron", DATA_WINDOWS="current",
                       DATA_LANES=" ".join(DEFAULT_LANES), GITHUB_STEP_SUMMARY=str(summary),
                       GITHUB_OUTPUT=str(self.root / "outputs"), ORACLE_CSV_PATH=str(self.csv),
                       PYTHONPATH="tools/scraper/src")
            path = self.root / "oracle-download"
            path.mkdir(exist_ok=True)
            shutil.copyfile(self.report, path / "metadata.json")

            def execute(step):
                subprocess.run(["bash", "-e", "-c", runs[step]], cwd=ROOT, env=env, check=True)

            execute("Validate and pin Solo acquisition")
            env["SOLO_DIGEST"] = Path(env["GITHUB_OUTPUT"]).read_text().splitlines()[-1].split("=")[1]
            execute("Assemble isolated Teamplay publication")
            execute("Validate selected production data" if name == "deploy-pages"
                    else "Validate generated production data")
            self.assertIn("oracle_unavailable", summary.read_text())
            if name == "scrape-data":
                self.assertIn("Eligible for Oracle activation review False", summary.read_text())

    def test_live_older_matches_limited_coverage_and_cache_boundary(self):
        live = self.resolve()
        self.assertEqual(live.state, DownloadState.FRESH)
        team = self.select(AVAILABLE)
        self.assertEqual(team["meta"]["patches_used"], ["16.20"])
        self.assertTrue(any("datacompleteness" in w for w in team["meta"]["warnings"]))
        self.assertTrue(team["data"]["top"])
        self.assertEqual(team["meta"]["empty_lanes"]["jungle"], "no_eligible_pro")
        self.out = self.root / "cached"
        cached = self.resolve(DiagnosticError("invalid_grant"), age=48 * 3600)
        self.assertEqual(cached.state, DownloadState.CACHED)
        copy = self.select(AVAILABLE)
        self.assertEqual(copy["meta"]["oracle_downloaded_at"], live.downloaded_at)
        self.assertEqual(copy["data"], team["data"])
        self.assertEqual(copy["meta"]["oracle_source"], "cache")
        self.out = self.root / "expired"
        self.resolve(TimeoutError(), age=48 * 3600 + .1)
        self.select(NO_SOURCE)
        self.out = self.root / "restored"
        self.resolve()
        self.assertEqual(self.select(AVAILABLE)["data"], team["data"])

    def test_revoked_network_quota_truncation_and_wrong_year(self):
        for i, error in enumerate([DiagnosticError("invalid_grant"), TimeoutError(),
                                   HTTPError("https://example.invalid", 429, "quota", {}, None)]):
            with self.subTest(error=i), patch("urllib.request.build_opener") as client, patch.dict(os.environ, {
                "GOOGLE_DRIVE_CLIENT_ID": "fixture", "GOOGLE_DRIVE_CLIENT_SECRET": "private",
                "GOOGLE_DRIVE_REFRESH_TOKEN": "private",
            }):
                client.return_value.open.side_effect = error
                result = OracleDownloader(attempts=1, now=lambda: STAMP).resolve(
                    file_id="fixture", output_path=self.csv, cache_path=self.cache, metadata_path=self.report)
                self.assertEqual(result.state, DownloadState.FAILED)
                self.assertNotIn("private", self.report.read_text())
                self.out = self.root / str(i)
                self.select(NO_SOURCE)
        full = self.fixture.read_bytes()
        for i, bad in enumerate((full[:80], b"<!doctype html>", full.replace(b"2026", b"2025"))):
            self.fixture.write_bytes(bad)
            self.out = self.root / f"csv{i}"
            self.assertEqual(self.resolve().state, DownloadState.FAILED)
            self.select(NO_SOURCE)

    def test_minority_mismatched_rows_excluded_without_rejecting_valid_file(self):
        self.fixture.write_bytes(self.fixture.read_bytes().replace(b"2026,", b"2027,", 12))
        self.assertEqual(self.resolve().state, DownloadState.FRESH)
        team = self.select(AVAILABLE)
        self.assertEqual(team["meta"]["total_games_filtered"], 1099)
        self.assertTrue(any("Skipped 12" in text for text in team["meta"]["warnings"]))

    def test_failed_stale_or_inconsistent_cache_never_promoted(self):
        self.resolve()
        path = self.cache.with_suffix(".csv.metadata.json")
        good = read_json(path)
        for bad in ({"state": "STALE"}, {"state": "FAILED"}, {"checksum_verified": False},
                    {"last_match_at": "2026-01-01T00:00:00Z"}, {"source": "none"},
                    {"downloaded_at": "2026-01-04T14:59:59Z"}):
            write_json(path, {**good, **bad})
            self.assertEqual(self.resolve(TimeoutError()).state, DownloadState.FAILED)

    def test_no_professional_slice_or_eligible_champion(self):
        raw = self.fixture.read_bytes()
        for i, data in enumerate([raw.replace(b"LCS", b"OTHER"), raw.replace(b"Aatrox,", b"Other,")]):
            self.fixture.write_bytes(data)
            self.out = self.root / str(i)
            self.resolve()
            meta = self.select(NO_EVIDENCE)["meta"]
            self.assertEqual("total_games_filtered" in meta, i == 1)
        # Rows from other leagues keep the CSV valid. The eligible slice lacks game IDs.
        lines = raw.splitlines(keepends=True)
        self.fixture.write_bytes(lines[0] + lines[1].replace(b"GAME-0", b"") + b"".join(lines[2:]).replace(b"LCS", b"OTHER"))
        self.out = self.root / "no-games"
        self.assertEqual(self.resolve().state, DownloadState.FRESH)
        self.select(NO_EVIDENCE)

    def test_isolated_builder_failure_before_and_after_first_result_and_invalid_ranking(self):
        self.resolve()
        second = solo(batch="99-1", at="2026-01-03T12:00:00Z", context=("na", "iron", "7d"))
        solo_artifact(self.solo, self.mixed, second)
        for i in range(3):
            def build(**kwargs):
                if i == 0 or (i == 1 and kwargs["window"] == "7d"):
                    raise RuntimeError("fixture")
                team = build_teamplay_dataset(**kwargs)
                if i == 2:
                    team["data"]["top"][0]["teamplay_rank"] = -1
                return team

            self.out = self.root / str(i)
            with patch.object(publication, "build_teamplay_dataset", side_effect=build):
                self.select(BUILD_FAILED, additional=("7d",))
            other = read_json(self.out / "teamplay/na/iron/7d.json")
            self.assertEqual(other["meta"]["availability"], BUILD_FAILED)
            self.assertFalse(any(other["data"].values()))
        self.out = self.root / "isolated"
        second = solo(batch="99-1", at="2026-01-03T12:00:00Z",
                      context=("na", "iron", "7d"), reasons={"top": "timeout"})
        solo_artifact(self.solo, self.mixed, second)
        self.select(AVAILABLE, additional=("7d",))
        other = read_json(self.out / "teamplay/na/iron/7d.json")
        self.assertEqual(other["meta"]["availability"], NO_EVIDENCE)

    def test_corrupted_solo_blocks_both_paths_and_mutation_during_build_is_fatal(self):
        self.resolve()
        def mutate(**kwargs):
            kwargs["solo_dataset"]["data"]["top"].clear()
            raise RuntimeError("fixture")
        with patch.object(publication, "build_teamplay_dataset", side_effect=mutate):
            with self.assertRaisesRegex(ValueError, "Solo changed"):
                publication.publish(self.solo, self.out, self.csv, self.report)
        self.mixed["data"]["top"].clear()
        write_json(self.solo / REL, self.mixed)
        for error in (None, TimeoutError()):
            self.cache.unlink(missing_ok=True)
            self.resolve(error)
            with self.assertRaises(ValueError):
                publication.publish(self.solo, self.out, self.csv, self.report)
            self.assertFalse(self.out.exists())

    def test_permission_and_changed_artifact_fail_closed(self):
        with self.assertRaises(PermissionError):
            self.resolve(PermissionError())
        self.resolve()
        with patch.object(publication, "build_teamplay_dataset", side_effect=PermissionError()):
            with self.assertRaises(PermissionError):
                publication.publish(self.solo, self.out, self.csv, self.report)
        self.csv.write_bytes(self.csv.read_bytes().replace(b"Aatrox", b"Camille"))
        with self.assertRaisesRegex(ValueError, "artifact changed"):
            publication.publish(self.solo, self.out, self.csv, self.report)
        self.assertFalse(self.out.exists())

    def test_forged_declarations_even_with_matching_digest(self):
        self.resolve(TimeoutError())
        self.select(NO_SOURCE)
        path = self.out / "teamplay" / REL
        original = path.read_bytes()
        for override in ({"availability": AVAILABLE}, {"availability": {"state": "outage"}},
                         {"availability": NO_EVIDENCE}, {"availability": BUILD_FAILED},
                         {"oracle_source": "cache"}, {"rank_mode": "teamplay_blend_v3"},
                         {"patches_used": ["16.20"]}, {"total_games_filtered": 0},
                         {"oracle_season": 2027}, {"tier": "gold"}, {"is_partial": True},
                         {"generated_at_utc": "2025-01-01T00:00:00Z"}, {"rows": True}):
            with self.subTest(override=override):
                path.write_bytes(original)
                team = read_json(path)
                if "rows" in override:
                    team["data"]["top"] = self.mixed["data"]["top"]
                else:
                    team["meta"].update(override)
                write_json(path, team)
                manifest = read_json(self.out / "manifest.json")
                entry = manifest["datasets"][-1]
                entry.update(sha256=digest(team), availability=team["meta"]["availability"],
                             champion_count=len(team["data"]["top"]), generated_at_utc=team["meta"]["generated_at_utc"])
                entry["status"] = "ok" if entry["availability"] == AVAILABLE else entry["availability"]["state"]
                write_json(self.out / "manifest.json", manifest)
                self.validate(ok=False)

    def test_synthetic_ranked_transition_excludes_professional_blending(self):
        self.resolve()
        with patch.object(publication, "RANKED", RankedSeason(2027)):
            self.select(NO_SOURCE)

    def test_scheduled_artifact_survives_outage_without_historical_writes(self):
        self.resolve(TimeoutError())
        self.select(NO_SOURCE)
        workflow = yaml.load((ROOT / ".github/workflows/deploy-pages.yml").read_text(), yaml.BaseLoader)
        steps = {s["name"]: s["run"] for s in workflow["jobs"]["persist-difficulty-history"]["steps"] if "run" in s}
        artifact = self.root / "difficulty-history-solo-data"
        shutil.copytree(self.solo, artifact)
        history = self.root / "difficulty-history.json"
        write_history(history, new_history())
        checksum = subprocess.check_output(["bash", ".github/scripts/matrix-digest.sh", str(self.solo)],
                                           cwd=ROOT, text=True).strip().split("=")[1]
        env = dict(os.environ, RUNNER_TEMP=str(self.root), EXPECTED=checksum, DATA_REGIONS="na",
                   DATA_TIERS="iron", DATA_WINDOWS="current", DATA_LANES=" ".join(DEFAULT_LANES),
                   HISTORY_FILE=str(history), HISTORY_DATE=str(date(2026, 1, 3)), HISTORY_BATCH="99-1",
                   HISTORY_BASE="base", CURRENT_BASE="base", SOLO_HISTORY_ROOT=str(artifact),
                   GITHUB_STEP_SUMMARY=str(self.root / "summary"), PYTHONPATH="tools/scraper/src")
        def step(key, success=True):
            result = subprocess.run(["bash", "-e", "-c", steps[key]], cwd=ROOT, env=env, capture_output=True)
            self.assertEqual(result.returncode == 0, success, result.stderr)
        verify, merge = "Verify original Solo artifact", "Merge daily Solo observations"
        step(verify)
        step(merge)
        stored = history.read_bytes()
        self.assertEqual(len(load_history(history)["series"]), 4)
        self.assertNotIn(b"|bottom|", stored)
        step(merge)
        env["CURRENT_BASE"] = "concurrent"
        step(merge, False)
        (artifact / REL).unlink()
        step(verify, False)
        self.assertEqual(history.read_bytes(), stored)
