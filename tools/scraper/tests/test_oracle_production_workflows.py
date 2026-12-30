from __future__ import annotations

import unittest
from pathlib import Path
from typing import Any

import yaml


ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = (
    ROOT / ".github/workflows/deploy-pages.yml",
    ROOT / ".github/workflows/scrape-data.yml",
)


class OracleProductionWorkflowTests(unittest.TestCase):
    def test_production_uses_hardened_downloader_and_48_hour_cache(self) -> None:
        for path in WORKFLOWS:
            with self.subTest(workflow=path.name):
                text = path.read_text(encoding="utf-8")
                workflow: dict[str, Any] = yaml.load(text, Loader=yaml.BaseLoader)
                commands = "\n".join(
                    step.get("run", "")
                    for job in workflow["jobs"].values()
                    for step in job.get("steps", [])
                )
                resolver_command = next(
                    step["run"]
                    for job in workflow["jobs"].values()
                    for step in job.get("steps", [])
                    if step.get("id") == "oracle_download"
                )
                self.assertEqual(workflow["env"]["ORACLE_CACHE_MAX_AGE_HOURS"], "48")
                self.assertIn("python -m loltee_scraper.oracle_download", commands)
                self.assertIn("--require-production-current", commands)
                self.assertIn("--oracle-metadata", commands)
                self.assertNotIn("snapshot", resolver_command.lower())
                self.assertNotIn("curl ", resolver_command)
                self.assertNotIn("fetched_at", resolver_command)
                resolver = next(step for job in workflow["jobs"].values() for step in job.get("steps", []) if step.get("id") == "oracle_download")
                for name in ("GOOGLE_DRIVE_CLIENT_ID", "GOOGLE_DRIVE_CLIENT_SECRET", "GOOGLE_DRIVE_REFRESH_TOKEN"):
                    self.assertEqual(resolver["env"][name], "${{ secrets." + name + " }}")
                    self.assertNotIn(name, workflow.get("env", {}))
                    for job in workflow["jobs"].values():
                        self.assertNotIn(name, job.get("env", {}))
                        for step in job.get("steps", []):
                            if step is not resolver:
                                self.assertNotIn(name, step.get("env", {}))
                for obsolete in ("drive.google.com/uc", "drive.usercontent.google.com", "gdown", "--snapshot"):
                    self.assertNotIn(obsolete, resolver_command)
                self.assertNotIn("tools/scraper[oracle-download]", text)

    def test_season_and_preflight_are_shared_by_preview_and_pages(self) -> None:
        for path in WORKFLOWS:
            with self.subTest(workflow=path.name):
                text = path.read_text(encoding="utf-8")
                workflow = yaml.load(text, Loader=yaml.BaseLoader)
                steps = next(iter(workflow["jobs"].values()))["steps"]
                select = next(s for s in steps if "loltee_scraper.oracle_season" in s.get("run", ""))
                restore = next(s for s in steps if s.get("uses", "").startswith("actions/cache/restore@"))
                save = next(s for s in steps if s.get("uses", "").startswith("actions/cache/save@"))
                resolve = next(s for s in steps if s.get("id") == "oracle_download")
                self.assertLess(steps.index(select), steps.index(restore))
                self.assertEqual(select.get("if"), resolve.get("if"))
                self.assertIn('>> "$GITHUB_ENV"', select["run"])
                prefix = "${{ env.ORACLE_CACHE_PREFIX }}"
                self.assertEqual(restore["with"]["restore-keys"].strip(), prefix)
                self.assertEqual(restore["with"]["key"], prefix + "${{ github.run_id }}")
                self.assertEqual(save["with"]["key"], restore["with"]["key"])
                for argument in ('--file-id "$ORACLE_FILE_ID"', '--expected-year "$ORACLE_YEAR"',
                                 '--output "$ORACLE_CSV_PATH"', 'oracle-cache/${ORACLE_CACHE_FILE}'):
                    self.assertIn(argument, resolve["run"])
                self.assertIn('--oe-csv "$ORACLE_CSV_PATH"', text)
                validator = (ROOT / ".github/scripts/validate-production-data.py").read_text()
                self.assertIn('total_games_filtered', validator)
                self.assertIn('--summary', text)
                self.assertIn('validate-production-data.py', text)
                self.assertNotIn("2026", text)

    def test_cache_is_saved_only_after_a_live_validated_download(self) -> None:
        for path in WORKFLOWS:
            with self.subTest(workflow=path.name):
                workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
                job = next(iter(workflow["jobs"].values()))
                save = next(
                    step for step in job["steps"]
                    if step.get("uses", "").startswith("actions/cache/save@")
                )
                self.assertEqual(
                    save["if"],
                    "steps.oracle_download.outputs.cache_updated == 'true'",
                )

    def test_summary_reports_both_freshness_clocks(self) -> None:
        for path in WORKFLOWS:
            with self.subTest(workflow=path.name):
                text = path.read_text(encoding="utf-8")
                for field in (
                    "State/source",
                    "Downloaded at",
                    "Download age",
                    "Last match at",
                    "Match-data age",
                    "Content changed",
                    "Patches used",
                ):
                    self.assertIn(field, text + (ROOT / ".github/scripts/validate-production-data.py").read_text())


if __name__ == "__main__":
    unittest.main()
