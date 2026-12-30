"""Execute the scheduled writer against a disposable local Git remote."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from test_ranked_season import BATCH, DAY, KEY, LEGACY, NEXT, observation
from snapshot_fixtures import solo
from loltee_scraper.difficulty_history import load_history, new_history, write_history


ROOT = Path(__file__).resolve().parents[3]


def dataset(value=5):
    return solo(at=f"{DAY}T00:30:00Z", batch=BATCH, season=NEXT, value=value,
                context=("na", "gold", "7d"), lanes=["top"])


class HistoryPersistenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = dict(
            PATH=os.environ["PATH"], HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1",
            PYTHONPATH="tools/scraper/src", HISTORY_BATCH=BATCH, HISTORY_DATE=str(DAY),
            SOLO_HISTORY_ROOT=str(self.root / "solo"), DATA_REGIONS="na", DATA_TIERS="gold",
            DATA_WINDOWS="7d", DATA_LANES="top",
        )
        self.command("git", "init", "-b", "main")
        legacy = new_history(season=LEGACY)
        legacy["series"][KEY] = [observation(DAY, 99)]
        write_history(self.root / LEGACY.filename, legacy)
        self.command("git", "add", LEGACY.filename)
        self.command("git", "-c", "user.name=test", "-c", "user.email=test@example.org",
                     "commit", "-m", "legacy")
        self.env["GITHUB_SHA"] = self.command("git", "rev-parse", "HEAD")
        self.command("git", "branch", "difficulty-history")
        self.command("git", "remote", "add", "origin", str(self.root))

        shutil.copytree(ROOT / ".github/scripts", self.root / ".github/scripts")
        src = Path("tools/scraper/src/loltee_scraper")
        shutil.copytree(ROOT / src, self.root / src, ignore=shutil.ignore_patterns("__pycache__"))
        # Activate a synthetic season only inside this fixture's Python package.
        season_file = self.root / src / "ranked_season.py"
        season_file.write_text(re.sub(
            r"^ACTIVE_SEASON = .+$", f"ACTIVE_SEASON = {NEXT!r}",
            season_file.read_text(), flags=re.MULTILINE,
        ))
        workflow = yaml.load((ROOT / ".github/workflows/deploy-pages.yml").read_text(), yaml.BaseLoader)
        steps = workflow["jobs"]["persist-difficulty-history"]["steps"]
        self.steps = {step["name"]: step["run"] for step in steps if "run" in step}
        self.data = self.root / "solo/na/gold/7d.json"
        self.data.parent.mkdir(parents=True)
        self.data.write_text(json.dumps(dataset()))

    def command(self, *args, success=True):
        result = subprocess.run(args, cwd=self.root, env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode == 0, success, result.stderr + result.stdout)
        return result.stdout.strip()

    def step(self, name, success=True):
        return self.command("bash", "-e", "-c", self.steps[name], success=success)

    def checkout(self, name):
        runner = self.root / name
        runner.mkdir()
        self.env.update(RUNNER_TEMP=str(runner), GITHUB_STEP_SUMMARY=str(runner / "summary"), GITHUB_ENV=str(runner / "env"),
                        GITHUB_OUTPUT=str(runner / "out"))
        self.step("Load existing difficulty history")
        self.env["HISTORY_FILE"] = (runner / "env").read_text().strip().split("=", 1)[1]
        self.env["CURRENT_BASE"] = (runner / "out").read_text().strip().split("=", 1)[1]
        self.env["HISTORY_BASE"] = self.env["CURRENT_BASE"]
        return Path(self.env["HISTORY_FILE"])

    def test_cutover_retries_failed_validation_and_concurrent_writes(self):
        first = self.checkout("first")
        self.assertEqual(first.name, NEXT.filename)
        self.assertFalse(first.exists())
        self.step("Merge daily Solo observations")
        self.assertEqual(load_history(first, season=NEXT)["series"][KEY][0]["mastery_gap_pct"], 5)
        self.step("Commit history only when changed")
        retry = self.checkout("retry")
        original = retry.read_bytes()
        self.step("Merge daily Solo observations")
        self.step("Commit history only when changed")
        self.assertEqual(self.env["HISTORY_BASE"], self.command("git", "rev-parse", "difficulty-history"))

        self.data.write_text("{}")
        self.step("Merge daily Solo observations", success=False)
        self.assertEqual(retry.read_bytes(), original)
        self.data.write_text(json.dumps(dataset(value=12)))
        self.step("Merge daily Solo observations")
        stale = self.env.copy()
        self.checkout("concurrent")
        self.data.write_text(json.dumps(dataset(value=15)))
        self.step("Merge daily Solo observations")
        self.step("Commit history only when changed")
        self.env = stale.copy()
        self.step("Commit history only when changed", success=False)
        final = self.checkout("final")
        self.assertEqual(final.with_name(LEGACY.filename).read_bytes(), (self.root / LEGACY.filename).read_bytes())
        self.assertEqual(load_history(final, season=NEXT)["series"][KEY][0]["mastery_gap_pct"], 15)
        self.env["HISTORY_BASE"] = stale["HISTORY_BASE"]
        self.step("Merge daily Solo observations", success=False)
