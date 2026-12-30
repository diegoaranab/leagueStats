from __future__ import annotations

import unittest
from pathlib import Path
from typing import Any

import yaml


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW_PATH = REPOSITORY_ROOT / ".github" / "workflows" / "deploy-pages.yml"
MIDNIGHT_CRON = "23 0 * * *"
NOON_CRON = "23 12 * * *"
MIDNIGHT_HISTORY_CONDITION = (
    "${{ always() && !cancelled() && needs.prepare-data.outputs.refreshed == 'true' && "
    "needs.prepare-data.outputs.solo_digest != '' && github.event_name == 'schedule' && "
    "github.event.schedule == '23 0 * * *' }}"
)
HISTORY_ARTIFACT = "difficulty-history-solo-matrix-"
HISTORY_SCRIPT = ".github/scripts/checkout-difficulty-history.sh"


class DeployWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow_text = WORKFLOW_PATH.read_text(encoding="utf-8")
        cls.workflow: dict[str, Any] = yaml.load(
            cls.workflow_text,
            Loader=yaml.BaseLoader,
        )
        cls.restore = (REPOSITORY_ROOT / ".github/scripts/restore-production-data.sh").read_text()
        cls.jobs = cls.workflow["jobs"]

    @staticmethod
    def step_named(job: dict[str, Any], name: str) -> dict[str, Any]:
        return next(step for step in job["steps"] if step.get("name") == name)

    def test_normal_runs_cannot_cancel_scheduled_refresh(self) -> None:
        self.assertEqual(
            self.workflow["concurrency"],
            {"group": "pages", "cancel-in-progress": "false"},
        )
        for job in self.jobs.values():
            self.assertNotIn("concurrency", job)

        triggers = self.workflow["on"]
        self.assertIn("push", triggers)
        self.assertIn("workflow_dispatch", triggers)
        self.assertEqual(
            {entry["cron"] for entry in triggers["schedule"]},
            {MIDNIGHT_CRON, NOON_CRON},
        )

    def test_frontend_only_push_reuses_existing_valid_snapshot(self) -> None:
        prepare = self.jobs["prepare-data"]
        selection = self.step_named(prepare, "Select production data source")
        self.assertIn("source .github/scripts/restore-production-data.sh", selection["run"])
        command = self.restore + selection["run"]

        self.assertIn('[[ "$EVENT_NAME" == "push" ]]', command)
        self.assertIn("git ls-remote --exit-code --heads origin production-data", command)
        self.assertIn("git archive refs/remotes/origin/production-data", command)
        self.assertIn("validate-production-data.py", command)
        self.assertIn("snapshot_valid=true", command)
        self.assertIn("refresh=false", command)
        self.assertIn("needs_persistence=false", command)
        self.assertIn("snapshot_reused=true", command)
        self.assertIn("The production-data snapshot is invalid", command)
        self.assertIn("The production-data branch does not exist yet", command)

    def test_missing_or_invalid_snapshot_can_bootstrap_from_deployed_pages(self) -> None:
        prepare = self.jobs["prepare-data"]
        pages = self.step_named(prepare, "Resolve deployed Pages configuration")
        selection = self.step_named(prepare, "Select production data source")["run"]

        self.assertEqual(pages["uses"], "actions/configure-pages@v5")
        self.assertEqual(pages["continue-on-error"], "true")
        selection = self.restore + selection
        self.assertIn("PAGES_BASE_URL", selection)
        self.assertIn("recover-pages-data.py", selection)
        self.assertIn('--base-url "$PAGES_BASE_URL"', selection)
        self.assertIn('[[ "$snapshot_valid" == "false"', selection)
        self.assertIn("snapshot_bootstrapped=true", selection)
        self.assertIn("Deployed Pages recovery was unavailable or invalid", selection)

    def test_invalid_pages_recovery_falls_back_to_full_generation(self) -> None:
        selection = self.step_named(self.jobs["prepare-data"], "Select production data source")["run"]
        self.assertIn("refresh=true", selection)
        self.assertIn('-n "$previous_root"', selection)
        self.assertIn('previous_root=""', self.restore)
        validation = self.step_named(self.jobs["prepare-data"], "Validate selected production data")["run"]
        self.assertIn('checks+=(--complete)', validation)
        self.assertIn('--protect-root', validation)

    def test_pages_bootstrap_and_fresh_generation_request_persistence(self) -> None:
        selection = self.step_named(
            self.jobs["prepare-data"],
            "Select production data source",
        )["run"]

        self.assertIn("refresh=true", selection)
        self.assertIn("needs_persistence=true", selection)
        self.assertEqual(selection.count("needs_persistence=false"), 1)
        bootstrap_block = selection.split("snapshot_bootstrapped=true", maxsplit=1)[0]
        self.assertIn("needs_persistence=true", bootstrap_block)

    def test_ordinary_snapshot_reuse_does_not_request_persistence(self) -> None:
        selection = self.step_named(
            self.jobs["prepare-data"],
            "Select production data source",
        )["run"]
        reuse_block = selection.split('if [[ "$data_sensitive"', maxsplit=1)[1].split(
            "else", maxsplit=1
        )[0]
        self.assertIn("refresh=false", reuse_block)
        self.assertIn("needs_persistence=false", reuse_block)
        self.assertIn("snapshot_reused=true", reuse_block)

    def test_data_contract_changes_force_refresh_but_infrastructure_changes_do_not(self) -> None:
        selection = self.step_named(
            self.jobs["prepare-data"],
            "Select production data source",
        )["run"]
        path_case = selection.split('case "$path" in', maxsplit=1)[1].split(
            "esac", maxsplit=1
        )[0]
        for path in (
            "tools/scraper/**",
            "apps/web/src/app/core/models/tierlist.model.ts",
            "apps/web/src/app/core/services/tierlist.service.ts",
        ):
            self.assertIn(path, path_case)
        test_only_block = path_case.split("tools/scraper/tests/**)", maxsplit=1)[1].split(
            ";;", maxsplit=1
        )[0]
        self.assertNotIn("data_sensitive=true", test_only_block)
        self.assertLess(
            path_case.index("tools/scraper/tests/**"),
            path_case.index("tools/scraper/**"),
        )
        self.assertNotIn(".github/workflows/deploy-pages.yml", path_case)
        self.assertNotIn(".github/scripts/validate-production-data.py", path_case)

    def test_schedule_and_manual_dispatch_default_to_full_refresh(self) -> None:
        selection = self.step_named(
            self.jobs["prepare-data"],
            "Select production data source",
        )["run"]
        self.assertIn("refresh=true", selection)
        self.assertIn("needs_persistence=true", selection)
        self.assertNotIn("workflow_dispatch.inputs", self.workflow_text)

        generate = self.step_named(
            self.jobs["prepare-data"],
            "Generate Solo Queue datasets",
        )
        self.assertEqual(generate["if"], "steps.data_source.outputs.refresh == 'true'")

    def test_refresh_preserves_oracle_and_history_safety(self) -> None:
        prepare = self.jobs["prepare-data"]
        resolver = self.step_named(prepare, "Resolve Oracle's Elixir CSV")
        load = self.step_named(prepare, "Load difficulty history for scoring")
        generate = self.step_named(prepare, "Generate Solo Queue datasets")

        self.assertIn("--require-production-current", resolver["run"])
        self.assertIn(HISTORY_SCRIPT, load["run"])
        script = (REPOSITORY_ROOT / HISTORY_SCRIPT).read_text()
        self.assertIn("loltee_scraper.ranked_season", script)
        self.assertIn("git worktree add --detach", script)
        self.assertNotIn("git push", script)
        preview = (WORKFLOW_PATH.parent / "scrape-data.yml").read_text()
        self.assertIn(HISTORY_SCRIPT, preview)
        self.assertIn("--difficulty-history-file", preview)
        self.assertNotIn("git push", preview)
        self.assertNotIn("loltee_scraper.difficulty_history", preview)
        self.assertNotIn("git push", load["run"])
        self.assertLess(prepare["steps"].index(load), prepare["steps"].index(generate))
        self.assertIn("--difficulty-history-file", generate["run"])

    def test_snapshot_is_persisted_only_after_deployability_validation(self) -> None:
        prepare = self.jobs["prepare-data"]
        validate = self.step_named(prepare, "Validate selected production data")
        resolve_artifact = self.step_named(
            prepare,
            "Resolve production data artifact name",
        )
        upload = self.step_named(prepare, "Upload validated production data")
        persist = self.jobs["persist-production-data"]

        self.assertLess(prepare["steps"].index(validate), prepare["steps"].index(upload))
        self.assertEqual(
            prepare["outputs"]["artifact_name"],
            "${{ steps.production_data_artifact.outputs.name }}",
        )
        self.assertEqual(
            prepare["outputs"]["needs_persistence"],
            "${{ steps.data_source.outputs.needs_persistence }}",
        )
        self.assertIn("${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}", resolve_artifact["run"])
        self.assertEqual(
            upload["with"]["name"],
            "${{ steps.production_data_artifact.outputs.name }}",
        )
        self.assertEqual(persist["needs"], "prepare-data")
        self.assertEqual(
            persist["if"],
            "needs.prepare-data.outputs.needs_persistence == 'true'",
        )
        self.assertEqual(persist["permissions"], {"contents": "write"})
        self.assertIn(
            "git push origin HEAD:production-data",
            self.step_named(persist, "Commit validated snapshot only when changed")["run"],
        )
        self.assertEqual(
            prepare["permissions"],
            {"contents": "read", "pages": "read"},
        )
        download = self.step_named(persist, "Download validated production data")
        self.assertEqual(
            download["with"]["name"],
            "${{ needs.prepare-data.outputs.artifact_name }}",
        )

    def test_fast_build_has_no_scraper_toolchain(self) -> None:
        build = self.jobs["build"]
        step_names = {step["name"] for step in build["steps"]}
        self.assertNotIn("Setup Python", step_names)
        self.assertNotIn("Install Playwright Chromium", step_names)
        self.assertIn("Download selected production data", step_names)
        self.assertFalse(any("python" in step.get("run", "") for step in build["steps"]))
        download = self.step_named(build, "Download selected production data")
        self.assertEqual(
            download["with"]["name"],
            "${{ needs.prepare-data.outputs.artifact_name }}",
        )

        self.assertEqual(build["needs"], ["prepare-data", "persist-production-data"])
        self.assertIn("needs.persist-production-data.result == 'success'", build["if"])
        self.assertIn("needs.persist-production-data.result == 'skipped'", build["if"])

    def test_persistence_failure_blocks_build_when_persistence_is_required(self) -> None:
        persist = self.jobs["persist-production-data"]
        build = self.jobs["build"]

        self.assertEqual(
            persist["if"],
            "needs.prepare-data.outputs.needs_persistence == 'true'",
        )
        self.assertEqual(build["needs"], ["prepare-data", "persist-production-data"])
        self.assertIn("needs.persist-production-data.result == 'success'", build["if"])
        self.assertNotIn("needs.persist-production-data.result == 'failure'", build["if"])

    def test_missing_history_artifact_fails_persistence(self) -> None:
        history_job = self.jobs["persist-difficulty-history"]
        download = self.step_named(history_job, "Download complete Solo matrix")
        merge = self.step_named(history_job, "Merge daily Solo observations")
        upload = self.step_named(
            self.jobs["prepare-data"],
            "Upload Solo matrix for difficulty history",
        )

        self.assertEqual(download["uses"], "actions/download-artifact@v4")
        self.assertEqual(
            download["with"]["name"],
            HISTORY_ARTIFACT + "${{ needs.prepare-data.outputs.history_batch }}",
        )
        self.assertNotIn("continue-on-error", download)
        self.assertNotIn("if", download)
        self.assertLess(history_job["steps"].index(download), history_job["steps"].index(merge))
        self.assertEqual(
            upload["with"]["name"], HISTORY_ARTIFACT + "${{ steps.history_state.outputs.batch }}",
        )
        self.assertEqual(upload["with"]["if-no-files-found"], "error")

    def test_only_midnight_schedule_mutates_history_from_fresh_solo_data(self) -> None:
        history_job = self.jobs["persist-difficulty-history"]
        upload = self.step_named(
            self.jobs["prepare-data"],
            "Upload Solo matrix for difficulty history",
        )
        self.assertEqual(history_job["needs"], "prepare-data")
        self.assertEqual(history_job["if"], MIDNIGHT_HISTORY_CONDITION)
        self.assertIn("steps.data_source.outputs.refresh == 'true'", upload["if"])
        self.assertIn("github.event.schedule == '23 0 * * *'", upload["if"])

        history_writers = [
            job_name
            for job_name, job in self.jobs.items()
            if "git push origin HEAD:difficulty-history"
            in "\n".join(step.get("run", "") for step in job["steps"])
        ]
        self.assertEqual(history_writers, ["persist-difficulty-history"])

    def test_writer_uses_scoring_revision_generation_date_and_attempt(self):
        prepare = self.jobs["prepare-data"]
        writer = self.jobs["persist-difficulty-history"]
        load = self.step_named(prepare, "Load difficulty history for scoring")
        self.assertIn("${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}", load["run"])
        generate = self.step_named(prepare, "Generate Solo Queue datasets")
        self.assertEqual(
            generate["env"]["DIFFICULTY_OBSERVATION_BATCH"], prepare["outputs"]["history_batch"]
        )
        self.assertIn(HISTORY_SCRIPT, self.step_named(writer, "Load existing difficulty history")["run"])
        merge = self.step_named(writer, "Merge daily Solo observations")
        self.assertIn('"$HISTORY_BASE" != "$CURRENT_BASE"', merge["run"])
        self.assertIn('--batch "$HISTORY_BATCH"', merge["run"])
        self.assertIn('--date "$HISTORY_DATE"', merge["run"])
        self.assertNotIn("date -u", merge["run"])
        commit = self.step_named(writer, "Commit history only when changed")["run"]
        self.assertIn('git add -- "$HISTORY_FILE"', commit)
        self.assertIn('"$main" != "$GITHUB_SHA"', commit)
        self.assertNotIn("--force", commit)
        self.assertNotIn("git rm", commit)

    def test_pages_deployment_requires_successful_build_output(self) -> None:
        build = self.jobs["build"]
        deploy = self.jobs["deploy"]
        upload = self.step_named(build, "Upload Pages artifact")
        deployment = self.step_named(deploy, "Deploy Pages artifact")

        self.assertEqual(deploy["needs"], ["build", "persist-difficulty-history"])
        self.assertEqual(
            deploy["if"],
            "${{ always() && !cancelled() && needs.build.result == 'success' }}",
        )
        self.assertEqual(upload["uses"], "actions/upload-pages-artifact@v3")
        self.assertEqual(deployment["uses"], "actions/deploy-pages@v4")


if __name__ == "__main__":
    unittest.main()
