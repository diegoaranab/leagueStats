"""Offline end-to-end recovery with controlled picks, clock and source reports."""

import argparse
from copy import deepcopy
from datetime import datetime, timedelta
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from loltee_scraper import build_teamplay, publish_teamplay, teamplay_availability
from loltee_scraper.ranked_season import RankedSeason
from loltee_scraper.difficulty_history import collect_solo_observations
from loltee_scraper.config import DEFAULT_LANES as LANES
from loltee_scraper.data_io import read_json, write_json
from loltee_scraper.oracle_teamplay import load_oracle_teamplay_snapshot
from loltee_scraper.solo_snapshot import digest
from loltee_scraper.teamplay_availability import AVAILABLE, NO_SOURCE, NO_EVIDENCE, BUILD_FAILED
from loltee_scraper.teamplay_history import ancestors, previous_matrix
from loltee_scraper.teamplay_snapshot import candidates, protect, resolve, seal, summary, validate_snapshot
from snapshot_fixtures import solo, solo_artifact
from test_oracle_download import write_csv
from test_pages_data_recovery import FakeOpener, load_recovery_module

PATH = Path("na/iron/current.json")
TEAM = "teamplay" / PATH
START = datetime.fromisoformat("2026-01-01T12:00:00Z")


def generate(root, day, *, prior=None, failure=None, missing=(), no_pro=(), cache=False,
             revision=None, context=("na", "iron", "current"), previous_solo=None, champion="Aatrox"):
    """Use real aggregation, builder, joins, manifests, storage and validation."""
    clock = START + timedelta(days=day)
    selected = clock - timedelta(minutes=1)
    downloaded = selected - timedelta(hours=48 if cache else 0)
    stamp = (clock - timedelta(hours=1)).isoformat()
    current = solo(at=stamp, champion=champion, batch=f"batch-{day}", context=context,
                   previous=previous_solo, reasons=dict.fromkeys(missing, "timeout"))
    target = root / str(day)
    inputs, output = target / "input", target / "data"
    solo_artifact(inputs, current)
    csv, metadata = target / "source.csv", target / "report.json"
    write_csv(csv, games=5, match_at=START)
    raw = csv.read_text()
    for i, lane in enumerate(LANES, 1):
        if lane not in no_pro:
            raw = raw.replace(f"Champion {i},", champion + ",")
    csv.write_text(raw)
    report = dict(source="cache" if cache else "google-drive-api-oauth", downloaded_at=downloaded.isoformat(),
                  selected_at=selected.isoformat(), last_match_at=START.isoformat(), content_changed=not cache,
                  download_age_seconds=int((selected-downloaded).total_seconds()),
                  data_age_seconds=int((selected-START).total_seconds()))
    write_json(metadata, report)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock

    resolution = (NO_SOURCE, {}) if failure == NO_SOURCE else (None, teamplay_availability.source_fields(report))
    build = build_teamplay.build_teamplay_dataset if failure != BUILD_FAILED else RuntimeError("isolated")
    with (patch.object(publish_teamplay, "resolve_inputs", return_value=resolution),
          patch.object(publish_teamplay, "build_teamplay_dataset", side_effect=build),
          patch.object(build_teamplay, "datetime", Clock), patch.object(teamplay_availability, "datetime", Clock)):
        publish_teamplay.publish(inputs, output, csv, metadata, previous_root=prior, revision=revision)
    previous_matrix(output, {PATH: current})
    return output


class TeamplayRecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def make(self, day, **kwargs):
        return generate(self.root, day, **kwargs)

    def test_legacy_v1_and_new_origins_survive_repeated_recovery(self):
        live = self.make(3)
        team, pool = read_json(live / TEAM), read_json(live / PATH)
        self.assertEqual(team["meta"].pop("professional_sample")["leagues"], ["LCS"])
        self.assertEqual(team["meta"].pop("solo_inputs")["top"], {
            "acquired_at_utc": pool["meta"]["lane_states"]["top"]["evidence"]["acquired_at_utc"],
            "source": "fresh"})
        # Reproduce the pre-extension v1 manifest once. Subsequent publications
        # must carry the old seals without even adding null properties.
        manifest = read_json(live / "manifest.json")
        manifest["datasets"][-1].update(sha256=digest(team), recovery=summary(team, pool))
        write_json(live / TEAM, team)
        write_json(live / "manifest.json", manifest)
        previous_matrix(live, {PATH: pool})
        partial = self.make(4, prior=live, no_pro=["bottom"])
        down = self.make(5, prior=partial, failure=NO_SOURCE)
        repeat = self.make(6, prior=down, failure=NO_SOURCE)
        ext = read_json(down / TEAM)["recovery"]
        self.assertEqual(ext, read_json(repeat / TEAM)["recovery"])
        self.assertEqual(ext["display"], dict.fromkeys(LANES, 1))
        self.assertEqual(ext["sources"][1]["origin"], manifest["datasets"][-1]["recovery"]["current"])
        self.assertEqual(ext["sources"][1]["team"]["meta"], team["meta"])
        self.assertIn("professional_sample", ext["sources"][0]["team"]["meta"])
        restored = self.make(7, prior=repeat)
        self.assertFalse(read_json(restored / TEAM)["recovery"]["sources"])
        previous_matrix(live, {PATH: pool})

    def test_resealed_hidden_sample_or_solo_contradictions_fail_closed(self):
        live = self.make(3)
        partial = self.make(4, prior=live, no_pro=["bottom"])
        down = self.make(5, prior=partial, failure=NO_SOURCE)
        for change in ({"leagues": ["OTHER"]}, {"leagues": ["LCK", "LCK"]},
                       {"last_match_at": "2026-01-02T00:00:00Z"}, {"incomplete_records": 1},
                       {"extra": True}, {"solo_inputs": {}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                team = read_json(down / TEAM)
                source = team["recovery"]["sources"][0]
                self.assertNotIn(0, team["recovery"]["display"].values())
                meta = source["team"]["meta"]
                (meta if "solo_inputs" in change else meta["professional_sample"]).update(change)
                source["origin"] = seal(source["team"], source["solo"], source["basis"])
                validate_snapshot(team, read_json(down / PATH), LANES, previous=True)

    def test_cycle_preserves_latest_complete_and_individual_roles(self):
        good = self.make(3)
        cached = self.make(4, prior=good, cache=True)
        original = read_json(cached / TEAM)
        self.assertTrue(all(len(rows) == 1 for rows in original["data"].values()))
        self.assertEqual(original["meta"]["oracle_download_age_seconds"], 172800)
        scarce = self.make(5, prior=cached, no_pro=LANES)
        self.assertEqual(read_json(scarce / TEAM)["meta"]["availability"], NO_EVIDENCE)
        down = self.make(6, prior=scarce, failure=NO_SOURCE)
        repeated = self.make(7, prior=down, failure=BUILD_FAILED)
        for root in (scarce, down, repeated):
            team = read_json(root / TEAM)
            self.assertFalse(any(team["data"].values()))
            self.assertEqual(team["recovery"], read_json(scarce / TEAM)["recovery"])
            self.assertEqual(team["recovery"]["display"], dict.fromkeys(LANES, 0))
            self.assertEqual(team["recovery"]["sources"][0]["team"]["data"], original["data"])
            self.assertEqual(team["recovery"]["sources"][0]["team"]["meta"], original["meta"])
            entry = read_json(root / "manifest.json")["datasets"][-1]
            self.assertEqual((entry["champion_count"], entry["recovery"]["served_count"]), (0, 5))
        partial = self.make(8, prior=repeated, missing=["bottom"], previous_solo=read_json(repeated / PATH))
        team = read_json(partial / TEAM)
        self.assertEqual(team["meta"]["empty_lanes"], {"bottom": "solo_unavailable"})
        self.assertEqual(team["recovery"]["display"], {"bottom": 0})
        self.assertEqual(read_json(partial / PATH)["meta"]["lane_states"]["bottom"]["state"], "historical")
        newer = self.make(9, prior=partial, no_pro=["top"])
        block = read_json(newer / TEAM)
        self.assertEqual(block["meta"]["empty_lanes"], {"top": "no_eligible_pro"})
        self.assertEqual(block["recovery"]["display"], {"top": 0})
        self.assertEqual(len(block["recovery"]["sources"]), 2)
        failed = self.make(10, prior=newer, failure=NO_SOURCE)
        ext = read_json(failed / TEAM)["recovery"]
        self.assertEqual(ext["display"], dict.fromkeys(LANES, 2))
        self.assertEqual(ext["sources"][2]["team"]["meta"], original["meta"])
        partial_again = self.make(11, prior=failed, no_pro=["bottom"])
        ext = read_json(partial_again / TEAM)["recovery"]
        self.assertEqual(ext["sources"][0]["team"]["meta"], block["meta"])
        restored = self.make(12, prior=partial_again)
        self.assertEqual(read_json(restored / TEAM)["recovery"]["sources"], [])

    def test_only_individual_evidence_without_complete_and_no_cross_context(self):
        empty = self.make(3, failure=NO_SOURCE)
        self.assertFalse(read_json(empty / TEAM)["recovery"]["display"])
        a = self.make(4, prior=empty, no_pro=["bottom", "support"])
        b = self.make(5, prior=a, no_pro=["top", "jungle", "middle"])
        down = self.make(6, prior=b, failure=NO_SOURCE)
        team = read_json(down / TEAM)
        self.assertEqual(set(team["recovery"]["display"].values()), {0, 1})
        self.assertEqual(set(team["recovery"]["display"]), set(LANES))
        for day, key in enumerate((("las", "iron", "current"), ("na", "gold", "current"),
                                   ("na", "iron", "7d")), 7):
            with self.assertRaises(ValueError):
                self.make(day, prior=down, context=key, failure=NO_SOURCE)

    def test_reject_tampering_even_when_outer_manifest_is_resealed(self):
        previous = self.make(3)
        output = self.make(4, prior=previous, failure=NO_SOURCE)
        original = read_json(output / TEAM)
        manifest = read_json(output / "manifest.json")
        pool = read_json(output / PATH)
        for field, value in (("tier", "gold"), ("window", "7d"), ("region", "las"),
                             ("ranked_season", 2027), ("oracle_season", 2027),
                             ("generated_at_utc", "2099-01-01T00:00:00Z"),
                             ("oracle_last_match_at", "2027-01-01T00:00:00Z"),
                             ("total_games_filtered", 0), ("excluded_low_evidence_count", 1),
                             ("patches_used", []), ("failed_lanes", ["top"]),
                             ("pro_score", .1), ("teamplay_rank", 4), ("teamplay_ban_rank", 2),
                             ("teamplay_ban_score", .7), ("pro_pick_count", 4),
                             ("lane", "middle"), ("difficulty", "hard"), ("batch", "fake"),
                             ("solo_sha256", "a"*64), ("display", {"top": 0}), ("recursive", 1)):
            with self.subTest(field=field):
                team = deepcopy(original)
                ext = team["recovery"]
                source = ext["sources"][0]
                prior = source["team"]
                row = prior["data"]["top"][0]
                if field == "recursive":
                    prior["recovery"] = {}
                elif field == "batch":
                    prior["meta"]["difficulty_observation"]["batch"] = value
                elif field == "display":
                    ext[field] = value
                elif field in source["origin"]:
                    source["origin"][field] = value
                elif field in row:
                    row[field] = value
                    source["origin"] = seal(prior, source["solo"], source["basis"])
                else:
                    prior["meta"][field] = value
                write_json(output / TEAM, team)
                manifest["datasets"][-1]["sha256"] = digest(team)
                write_json(output / "manifest.json", manifest)
                with self.assertRaises(ValueError):
                    previous_matrix(output, {PATH: pool})
        stripped = deepcopy(original)
        stripped["recovery"].update(sources=[], display={})
        with self.assertRaisesRegex(ValueError, "lose or regress"):
            protect(stripped, pool, read_json(previous / TEAM), read_json(previous / PATH))

    def test_unchanged_reserves_are_bound_to_the_pinned_parent(self):
        previous = self.make(3)
        outage = self.make(4, prior=previous, failure=NO_SOURCE)
        new, pool = read_json(outage / TEAM), read_json(outage / PATH)
        source = new["recovery"]["sources"][0]
        source["team"]["meta"]["generated_at_utc"] = "2026-01-04T13:00:00Z"
        source["origin"] = seal(source["team"], source["solo"], source["basis"])
        with self.assertRaisesRegex(ValueError, "absent from validated predecessor"):
            protect(new, pool, read_json(previous / TEAM), read_json(previous / PATH))
        # The production and preview helper must reject changed bytes before
        # passing a parent to the publisher, even for a Pages-only bootstrap.
        root = Path(__file__).resolve().parents[3]
        pin = subprocess.check_output(["bash", ".github/scripts/matrix-digest.sh", str(previous)],
                                      cwd=root, text=True).strip().split("=")[1]
        env = dict(os.environ, PRODUCTION_BASE="missing", PREVIOUS_ROOT=str(previous), PREVIOUS_DIGEST=pin)
        cmd = ["bash", "-eu", "-c", 'source .github/scripts/teamplay-recovery.sh; echo "${recovery[@]}"']
        self.assertIn("--previous-root", subprocess.check_output(cmd, cwd=root, env=env, text=True))
        (previous / TEAM).write_text("{}")
        self.assertNotEqual(subprocess.run(cmd, cwd=root, env=env, capture_output=True).returncode, 0)
        with self.assertRaises(ValueError):
            self.make(5, prior=previous, failure=NO_SOURCE)
        self.assertFalse((self.root / "5/data").exists())

    def test_pages_bootstrap_and_original_age_over_republication_order(self):
        old = self.make(3)
        new = self.make(4)
        down = self.make(5, prior=old, failure=NO_SOURCE)
        pages = self.root / "pages"
        base = "https://example.test/leagueStats/"
        responses = {base + "data/" + p.relative_to(down).as_posix(): p.read_bytes()
                     for p in down.rglob("*.json")}
        module = load_recovery_module()
        with patch.object(module.urllib.request, "build_opener", return_value=FakeOpener(responses)):
            module.recover(argparse.Namespace(output_root=pages, base_url=base, regions=["na"],
                                             tiers=["iron"], windows=["current"], lanes=LANES))
        repeat = self.make(6, prior=pages, failure=NO_SOURCE)
        team = read_json(repeat / TEAM)
        self.assertEqual(team["recovery"], read_json(down / TEAM)["recovery"])
        origins = list(candidates(team, read_json(repeat / PATH))) + list(
            candidates(read_json(new / TEAM), read_json(new / PATH)))
        self.assertEqual(resolve(team, origins)["sources"][0]["team"]["meta"], read_json(new / TEAM)["meta"])

    def test_first_parent_search_skips_bad_and_partial_ancestors_and_fails_closed(self):
        repo = self.root / "git"
        repo.mkdir()

        def git(*cmd):
            return subprocess.check_output(["git", "-C", str(repo), "-c", "user.name=test",
                                            "-c", "user.email=test@example.org", *cmd], text=True).strip()

        git("init", "-q")
        for day in range(3, 7):
            path = self.make(day, no_pro=["bottom"] if day > 3 else [])
            shutil.copytree(path, repo / "data", dirs_exist_ok=True)
            if day == 5:
                (repo / "data" / TEAM).write_text("{}")
            git("add", "data")
            git("commit", "-qm", str(day))
        base = git("rev-parse", "HEAD")
        shallow = self.root / "shallow"
        git("clone", "-q", "--depth=1", repo.as_uri(), str(shallow))
        git("commit", "--allow-empty", "-qm", "later")
        with patch.dict(os.environ, GIT_DIR=str(shallow / ".git"), GIT_WORK_TREE=str(shallow)):
            self.assertEqual(list(ancestors(base)), git("rev-list", "--first-parent", base).splitlines())
            self.assertEqual(len(list(ancestors(base))), 4)
        with patch.dict(os.environ, GIT_DIR=str(repo / ".git")):
            down = self.make(7, revision=base, failure=NO_SOURCE)
            ext = read_json(down / TEAM)["recovery"]
            self.assertEqual(ext["display"], dict.fromkeys(LANES, 1))
            self.assertEqual(ext["sources"][1]["team"]["meta"]["difficulty_observation"]["batch"], "batch-3")
            with patch("loltee_scraper.teamplay_history.git", side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    self.make(8, revision=base, failure=NO_SOURCE)
                self.make(9, prior=down, revision=base, failure=NO_SOURCE)

    def test_2027_promotion_rows_cannot_enter_2026_game_or_patch_counts(self):
        csv = self.root / "source.csv"
        write_csv(csv, games=28, match_at=datetime.fromisoformat("2026-10-10T12:00:00Z"))
        lines = csv.read_text().splitlines(keepends=True)
        for i in range(1, 23*12 + 1):
            lines[i] = lines[i].replace("LCS,2026,", "LCS,2027,").replace("16.20", "16.23")
        csv.write_text("".join(lines))
        pro = load_oracle_teamplay_snapshot(csv, expected_year=2026,
                                            not_after=datetime.fromisoformat("2026-11-01T00:00:00Z"))
        self.assertEqual((pro.total_games_filtered, pro.patches_used), (5, ["16.20"]))
        # Rejected-row warnings count only the selected patches.
        csv.write_text(csv.read_text().replace("16.23", "16.20"))
        pro = load_oracle_teamplay_snapshot(csv, expected_year=2026,
                                            not_after=datetime.fromisoformat("2026-11-01T00:00:00Z"))
        self.assertEqual(pro.total_games_filtered, 5)
        self.assertIn("Skipped 276", " ".join(pro.warnings))

    def test_ranked_transition_shows_2026_without_enabling_observations(self):
        old = self.make(3)
        season = RankedSeason(2027)
        source = solo(at="2027-01-01T00:00:00Z", season=season, batch="2027-test")
        solo_artifact(self.root / "held", source)
        self.assertEqual(collect_solo_observations(
            self.root / "held", regions=["na"], tiers=["iron"], windows=["current"], lanes=LANES,
            observation_date=datetime.fromisoformat("2027-01-01").date(), season=season,
            batch="2027-test", require_lane_states=True), ([], set()))
        # Mismatched active seasons produce a declaration. Only the original
        # coherent pair can be displayed. The test clock never changes selectors.
        team = teamplay_availability.placeholder(source, NO_SOURCE, {}, {})
        team["meta"]["generated_at_utc"] = "2027-01-01T12:00:00Z"
        options = list(candidates(read_json(old / TEAM), read_json(old / PATH)))
        team["recovery"] = dict(version=1, basis=None, **resolve(team, options))
        with patch("loltee_scraper.teamplay_snapshot.datetime") as clock:
            clock.now.return_value = datetime.fromisoformat("2027-01-02T00:00:00Z")
            validate_snapshot(team, source, LANES)
            self.assertEqual(team["recovery"]["display"], dict.fromkeys(LANES, 0))
            self.assertFalse(any(team["data"].values()))
            team["recovery"]["sources"][0]["team"]["meta"]["oracle_season"] = 2027
            with self.assertRaises(ValueError):
                validate_snapshot(team, source, LANES)
