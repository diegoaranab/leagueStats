"""Run actual selection, validation and persistence steps against disposable local Git."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

from loltee_scraper.config import DEFAULT_LANES
from loltee_scraper.data_io import read_json, write_json
from loltee_scraper.solo_snapshot import digest
from snapshot_fixtures import publish_outage, solo, write_snapshot


ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/deploy-pages.yml"
SELECT = "Select production data source"
VALIDATE = "Revalidate production data before persistence"
PERSIST = "Commit validated snapshot only when changed"


class ProductionSnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.remote = self.root / "remote"
        self.env = dict(
            HOME=tmp.name, PATH=os.environ["PATH"], GIT_CONFIG_NOSYSTEM="1",
            DATA_REGIONS="na", DATA_TIERS="iron", DATA_WINDOWS="current",
            DATA_LANES=" ".join(DEFAULT_LANES), EVENT_NAME="push", PAGES_BASE_URL="",
            SOLO_OUTPUT_ROOT="apps/web/public/data",
        )
        jobs = yaml.load(WORKFLOW.read_text(), yaml.BaseLoader)["jobs"]
        self.steps = {step["name"]: step["run"] for job in jobs.values()
                      for step in job["steps"] if "run" in step}
        self.checkout = self.root / "initial"
        self.checkout.mkdir()
        for sub in [".github/scripts", "tools/scraper/src/loltee_scraper"]:
            shutil.copytree(ROOT / sub, self.checkout / sub, ignore=shutil.ignore_patterns("__pycache__"))
        self.command("git", "init", "-b", "main")
        self.command("git", "add", ".")
        self.commit("base")
        self.env["BEFORE_SHA"] = self.command("git", "rev-parse", "HEAD")
        (self.checkout / "styles.css").write_text("body {}")
        self.command("git", "add", "styles.css")
        self.commit("frontend only")
        self.env["GITHUB_SHA"] = self.env["CURRENT_SHA"] = self.command("git", "rev-parse", "HEAD")
        self.command("git", "clone", "--bare", ".", str(self.remote))

    def command(self, *args, success=True):
        result = subprocess.run(args, cwd=self.checkout, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, success, result.stderr + result.stdout)
        return result.stdout.strip()

    def commit(self, message):
        self.command("git", "-c", "user.name=test", "-c", "user.email=test@example.org",
                     "commit", "-m", message)

    def runner(self, name):
        workspace = self.root / name
        self.command("git", "clone", str(self.remote), str(workspace))
        self.checkout = workspace
        runner = self.root / (name + "-tmp")
        runner.mkdir()
        self.env.update(RUNNER_TEMP=str(runner), GITHUB_ENV=str(runner / "env"),
                        GITHUB_OUTPUT=str(runner / "out"), GITHUB_STEP_SUMMARY=str(runner / "summary"),
                        SNAPSHOT_ROOT=str(runner / "production-data"))
        return runner

    def step(self, name, success=True):
        return self.command("bash", "-e", "-c", self.steps[name], success=success)

    def select(self):
        self.step(SELECT)
        values = dict(line.split("=", 1) for line in Path(self.env["GITHUB_OUTPUT"]).read_text().splitlines())
        self.env["SNAPSHOT_BASE"] = values["base"]
        self.env["RECOVERY_DIGEST"] = values["recovery_digest"]
        self.env["REFRESH"] = values["refresh"]
        self.env["PREVIOUS_ROOT"] = Path(self.env["GITHUB_ENV"]).read_text().strip().split("=", 1)[1]
        return values

    def seed(self, *, source=None, without_pro=()):
        self.runner("seed")
        values = self.select()
        self.assertEqual(values["base"], "missing")
        self.assertEqual(values["refresh"], "true")
        write_snapshot(Path(self.env["SNAPSHOT_ROOT"]), source=source or solo(), without_pro=without_pro)
        self.step(VALIDATE)
        self.step(PERSIST)
        return self.command("git", "rev-parse", "HEAD")

    def test_clean_runner_fast_push_artifact_retry_and_stale_writer(self):
        original = self.seed()
        self.runner("fast")
        values = self.select()
        self.assertEqual(values["base"], original)
        self.assertEqual(values["snapshot_reused"], "true")
        self.assertEqual(values["refresh"], "false")
        self.assertEqual(values["needs_persistence"], "false")
        self.env["EVENT_NAME"] = "schedule"
        for index in range(2):
            runner = self.runner(f"refresh{index}")
            self.assertEqual(self.select()["refresh"], "true")
            old = read_json(Path(self.env["PREVIOUS_ROOT"], "na/iron/current.json"))
            candidate = solo(at=f"2026-12-19T00:0{index}:00Z", batch=f"2-{index}",
                             previous=old, reasons={"jungle": "timeout"})
            write_snapshot(runner / "staging", source=candidate)
            artifact = shutil.make_archive(str(runner / "artifact"), "zip", runner / "staging")
            shutil.unpack_archive(artifact, self.env["SNAPSHOT_ROOT"])
            self.step(VALIDATE)
            if index == 0:
                stale = self.checkout, self.env.copy()
        self.step(PERSIST)
        self.checkout, self.env = stale
        self.step(PERSIST, success=False)
        self.runner("clean")
        self.assertNotEqual(self.select()["base"], original)
        restored = read_json(Path(self.env["PREVIOUS_ROOT"], "na/iron/current.json"))
        self.assertEqual(restored, candidate)
        self.assertEqual(restored["meta"]["lane_states"]["jungle"]["state"], "historical")

    def test_repeated_outage_reuse_and_recoverable_usable_ancestor(self):
        original = self.seed()
        for i in (1, 2):
            self.runner(f"down{i}")
            self.env["EVENT_NAME"] = "schedule"
            self.select()
            root = Path(self.env["SNAPSHOT_ROOT"])
            write_snapshot(root, source=solo(at=f"2026-12-19T00:0{i}:00Z", batch=f"2-{i}"))
            publish_outage(root)
            self.step(VALIDATE)
            self.step(PERSIST)
        self.runner("reuse")
        self.env["EVENT_NAME"] = "push"
        self.assertEqual(self.select()["snapshot_reused"], "true")
        self.assertIn("oracle_unavailable", (self.checkout / self.env["SOLO_OUTPUT_ROOT"] /
                                             "manifest.json").read_text())
        self.assertEqual(self.command("git", "rev-parse", "origin/production-data~2"), original)
        for depth in range(3):
            target = self.root / f"archive{depth}"
            target.mkdir()
            self.command("bash", "-eo", "pipefail", "-c",
                         f"git archive origin/production-data~{depth} data | tar -x -C {target}")
            self.command("python3", "-S", ".github/scripts/validate-production-data.py",
                         "--root", str(target / "data"), "--require-teamplay", "--previous",
                         "--regions", "na", "--tiers", "iron", "--windows", "current",
                         "--lanes", *DEFAULT_LANES, success=depth == 2)

    def test_missing_branch_preserves_pages_parent_on_first_degraded_refresh(self):
        runner = self.runner("bootstrap")
        self.select()
        parent = runner / "pages-parent"
        write_snapshot(parent, source=solo())
        checksum = self.command("bash", ".github/scripts/matrix-digest.sh", str(parent))
        self.env["RECOVERY_DIGEST"] = checksum.split("=")[1]
        output = Path(self.env["SNAPSHOT_ROOT"])
        write_snapshot(output, source=solo(at="2026-12-19T00:00:00Z", batch="2-1"))
        publish_outage(output)
        self.step(VALIDATE)
        saved = (parent / "manifest.json").read_bytes()
        (parent / "manifest.json").write_text("{}")
        self.step(PERSIST, success=False)
        (parent / "manifest.json").write_bytes(saved)
        self.step(PERSIST)
        self.assertIn("oracle_unavailable", self.command("git", "show", "HEAD:data/manifest.json"))
        self.assertEqual(json.loads(self.command("git", "show", "HEAD^:data/manifest.json")), json.loads(saved))

    def test_artifact_identity_after_transfer(self):
        self.runner("download")
        root = Path(self.env["SNAPSHOT_ROOT"])
        write_snapshot(root, source=solo())
        checksum = self.command("bash", ".github/scripts/matrix-digest.sh", str(root))
        self.env["EXPECTED"] = checksum.split("=")[1]
        self.step("Check persistence artifact identity")
        write_snapshot(root, source=solo(value=7))
        self.step(VALIDATE)
        self.step("Check persistence artifact identity", success=False)
        (root / "manifest.json").unlink()
        self.step("Check persistence artifact identity", success=False)

    def test_phase_one_empty_pro_lane_preserves_solo_recovery_on_clean_runner(self):
        original = solo(legacy=True)
        self.seed(source=original, without_pro=["jungle"])
        self.runner("legacy")
        self.assertEqual(self.select()["snapshot_reused"], "true")
        root = Path(self.env["PREVIOUS_ROOT"])
        self.assertEqual(read_json(root / "teamplay/na/iron/current.json")["data"]["jungle"], [])
        prior = read_json(root / "na/iron/current.json")
        mixed = solo(at="2026-12-19T00:00:00Z", batch="2-1", previous=prior, reasons={"jungle": "access"})
        self.assertEqual(mixed["meta"]["lane_states"]["jungle"]["state"], "historical")
        self.assertEqual(mixed["data"]["jungle"], original["data"]["jungle"])

    def test_modern_empty_pro_lane_needs_explicit_reason_even_with_correct_counts(self):
        self.runner("modern")
        root = Path(self.env["SNAPSHOT_ROOT"])
        write_snapshot(root, source=solo(), without_pro=["jungle"])
        self.step(VALIDATE)
        path = root / "teamplay/na/iron/current.json"
        team = read_json(path)
        self.assertEqual(team["meta"].pop("empty_lanes"), {"jungle": "no_eligible_pro"})
        write_json(path, team)
        manifest = read_json(root / "manifest.json")
        manifest["datasets"][1]["sha256"] = digest(team)
        write_json(root / "manifest.json", manifest)
        self.step(VALIDATE, success=False)

    def test_retrieval_error_does_not_initialize_or_clear_data(self):
        self.runner("failed")
        output = self.checkout / self.env["SOLO_OUTPUT_ROOT"]
        write_snapshot(output)
        self.command("git", "remote", "set-url", "origin", str(self.root / "absent"))
        self.step(SELECT, success=False)
        self.assertTrue((output / "manifest.json").is_file())
        self.assertFalse(Path(self.env["GITHUB_OUTPUT"]).exists())

    def test_corrupt_state_requires_complete_regeneration_when_pages_absent(self):
        self.seed()
        Path(self.checkout, "data/manifest.json").write_text("{}")
        self.command("git", "add", "data")
        self.commit("simulated corruption")
        self.command("git", "push", "origin", "HEAD:production-data")
        self.runner("repair")
        self.assertEqual(self.select()["refresh"], "true")
        self.assertEqual(self.env["PREVIOUS_ROOT"], "")
        output = self.checkout / self.env["SOLO_OUTPUT_ROOT"]
        write_snapshot(output, source=solo(reasons={"top": "access"}))
        self.step("Validate selected production data", success=False)
        write_snapshot(output, source=solo(at="2026-12-20T00:00:00Z", batch="4-1"))
        self.step("Validate selected production data", success=False)  # Phase 2 metadata on new output.
        publish_outage(output)
        self.step("Validate selected production data")

    def test_repair_cannot_regress_intact_lanes_or_lose_one_silently(self):
        self.seed()
        self.runner("repair")
        self.select()
        output = self.checkout / self.env["SOLO_OUTPUT_ROOT"]
        for source in (solo(at="2026-12-17T00:00:00Z", batch="0-1"),
                       solo(at="2026-12-19T00:00:00Z", batch="2-1", reasons={"top": "access"})):
            write_snapshot(output, source=source)
            self.step("Validate selected production data", success=False)

    def test_valid_empty_lane_requires_explicit_state_and_consistent_pro_counts(self):
        self.runner("empty-lane")
        root = Path(self.env["SNAPSHOT_ROOT"])
        write_snapshot(root, source=solo(reasons={"bottom": "no_eligible", "support": "timeout"}))
        self.step(VALIDATE)
        path = root / "teamplay/na/iron/current.json"
        team = read_json(path)
        team["data"]["top"] = []
        team["meta"]["empty_lanes"]["top"] = "no_eligible_pro"
        write_json(path, team)
        manifest = read_json(root / "manifest.json")
        entry = manifest["datasets"][1]
        entry["champion_count"] -= 1
        entry["sha256"] = digest(team)
        write_json(root / "manifest.json", manifest)
        self.step(VALIDATE, success=False)

    def test_invalid_candidate_and_superseded_main_cannot_change_branch(self):
        original = self.seed()
        self.runner("invalid")
        self.select()
        path = Path(self.env["SNAPSHOT_ROOT"])
        write_snapshot(path, source=solo(reasons=dict.fromkeys(DEFAULT_LANES, "timeout"), previous=solo(),
                                         batch="2-1", at="2026-12-19T12:00:00Z"))
        self.step(VALIDATE, success=False)
        write_snapshot(path, source=solo(at="2026-12-19T12:00:00Z", batch="2-1"))
        self.step(VALIDATE)
        self.env["GITHUB_SHA"] = self.env["BEFORE_SHA"]
        self.step(PERSIST, success=False)
        self.assertEqual(self.command("git", "ls-remote", "origin", "production-data").split()[0], original)

    def test_manifest_and_provenance_corruption_are_rejected(self):
        self.runner("validator")
        root = Path(self.env["SNAPSHOT_ROOT"])
        for mutation in ("duplicate", "path", "batch", "timestamp", "count", "empty", "history",
                         "teamplay", "wrong_lane", "negative", "missing", "nan", "checksum"):
            with self.subTest(mutation=mutation):
                write_snapshot(root, source=solo())
                path = root / "manifest.json"
                manifest = read_json(path)
                entry = manifest["datasets"][0]
                if mutation == "duplicate":
                    manifest["datasets"].append(entry)
                elif mutation == "path":
                    entry["path"] = "/data/wrong.json"
                elif mutation == "count":
                    entry["champion_count"] += 1
                else:
                    prefix = "teamplay" if mutation in ("teamplay", "negative") else ""
                    path = root / prefix / "na/iron/current.json"
                    dataset = read_json(path)
                    meta, rows = dataset["meta"], dataset["data"]
                    if mutation == "timestamp":
                        meta["generated_at_utc"] = "yesterday"
                    elif mutation == "batch":
                        meta["difficulty_observation"]["batch"] = "wrong"
                    elif mutation == "empty":
                        rows["top"] = []
                    elif mutation == "history":
                        meta["lane_states"]["top"]["state"] = "historical"
                    elif mutation == "teamplay":
                        rows["top"][0]["teamplay_rank"] += 1
                    elif mutation == "wrong_lane":
                        rows["top"][0]["lane"] = "bottom"
                    elif mutation == "negative":
                        rows["top"][0]["pro_pick_count"] = -1
                    elif mutation == "missing":
                        del meta["ranked_season"]
                    elif mutation == "checksum":
                        meta["warnings"] = ["unverified warning"]
                        entry["warnings"] = meta["warnings"]
                    elif mutation == "nan":
                        rows["top"][0]["win_rate"] = float("nan")
                    if mutation not in ("nan", "checksum"):
                        manifest["datasets"][int(bool(prefix))]["sha256"] = digest(dataset)
                    path.write_text(json.dumps(dataset))
                write_json(root / "manifest.json", manifest)
                self.step(VALIDATE, success=False)
