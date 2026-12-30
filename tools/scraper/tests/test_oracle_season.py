import io
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from loltee_scraper import oracle_download as download
from loltee_scraper.oracle_season import ACTIVE_SEASON, DRIVE_FILES, resolve_season
from loltee_scraper.oracle_teamplay import load_oracle_teamplay_snapshot
from test_oracle_download import NOW, write_csv


class OracleSeasonTests(unittest.TestCase):
    def test_reviewed_default_and_compatible_cache(self):
        self.assertEqual(ACTIVE_SEASON, resolve_season(2026))
        self.assertEqual(ACTIVE_SEASON.workflow_env(), {
            "ORACLE_YEAR": "2026",
            "ORACLE_FILE_ID": "1hnpbrUpBMS1TZI7IovfpKeZfWJH1Aptm",
            "ORACLE_CSV_PATH": "tools/scraper/data/raw/oracles_elixir/2026/"
                               "2026_LoL_esports_match_data_from_OraclesElixir.csv",
            "ORACLE_CACHE_FILE": "2026.csv",
            "ORACLE_CACHE_PREFIX": "oracle-production-2026-",
        })
        self.assertEqual(download.OracleDownloader().expected_year, ACTIVE_SEASON.year)

    def test_missing_invalid_or_reused_source_fails_closed(self):
        with self.assertRaises(ValueError):
            resolve_season(2027)
        for value in ("", "id\nOTHER=value", None, ACTIVE_SEASON.file_id):
            with self.subTest(value=value), patch.dict(DRIVE_FILES, {2027: value}):
                with self.assertRaises(ValueError):
                    resolve_season(2027)

    def test_production_rejects_mismatched_source_before_download_or_cache(self):
        for year, file_id in ((2027, ACTIVE_SEASON.file_id), (2026, "other-id")):
            with self.subTest(year=year), patch.object(download, "OracleDownloader") as resolver:
                with redirect_stderr(io.StringIO()):
                    code = download.main([
                        "--expected-year", str(year), "--file-id", file_id,
                        "--output", "out.csv", "--metadata", "metadata.json",
                        "--cache", "cache.csv", "--require-production-current",
                    ])
                self.assertEqual(code, 1)
                resolver.assert_not_called()

    def test_explicit_candidate_is_isolated_and_reports_limited_coverage(self):
        with patch.dict(DRIVE_FILES, {2027: "synthetic-2027"}):
            candidate = resolve_season(2027)
        env = candidate.workflow_env()
        self.assertEqual(env["ORACLE_CACHE_PREFIX"], "oracle-production-2027-")
        self.assertEqual(env["ORACLE_CACHE_FILE"], "2027.csv")
        self.assertIn("/2027/2027_", env["ORACLE_CSV_PATH"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / env["ORACLE_CACHE_FILE"]
            future = NOW.replace(year=2027)
            write_csv(path, year=2027, match_at=future)
            with self.assertRaisesRegex(download.CsvValidationError, "minimum"):
                download.validate_oracle_csv(path, expected_year=candidate.year, not_after=future)
            write_csv(path, year=2027, match_at=future, games=1100)
            path.write_bytes(path.read_bytes().replace(b"16.20", b"17.01"))
            report = download.validate_oracle_csv(path, expected_year=candidate.year, not_after=future)
            self.assertEqual(report.game_count, 1100)
            snapshot = load_oracle_teamplay_snapshot(path, expected_year=candidate.year, not_after=future)
            self.assertEqual(snapshot.total_games_filtered, report.game_count)
            self.assertEqual(snapshot.patches_used, ["17.01"])
            self.assertTrue(any("requested 3" in w for w in snapshot.warnings))
            path.write_bytes(path.read_bytes().replace(b"LCS", b"OTHER"))
            download.validate_oracle_csv(path, expected_year=candidate.year, not_after=future)
            with self.assertRaisesRegex(ValueError, "No Oracle patches"):
                load_oracle_teamplay_snapshot(path, expected_year=candidate.year, not_after=future)

    def test_both_year_column_and_match_date_must_match(self):
        future = NOW.replace(year=2027)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "games.csv"
            for year, date in ((2026, future), (2027, NOW)):
                with self.subTest(year=year):
                    write_csv(path, year=year, match_at=date)
                    with self.assertRaisesRegex(download.CsvValidationError, "valid 2027"):
                        download.validate_oracle_csv(path, expected_year=2027, not_after=future, min_bytes=1)
