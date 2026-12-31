"""Resolve Teamplay reserves once per pinned publication, never once per lane."""

from __future__ import annotations

import io
import json
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path

from .config import DEFAULT_LANES
from .production_data import inspect_publication
from .solo_snapshot import require
from .teamplay_snapshot import candidates, resolve, stamp, validate_snapshot


def git(*args):
    # Access errors (including missing objects in a partial checkout) are fatal.
    return subprocess.check_output(["git", *args])


def ancestors(base):
    require(re.fullmatch("[a-f0-9]{40}", base), "Expected a pinned production-data revision")
    shallow = Path(git("rev-parse", "--git-path", "shallow").decode().strip())
    seen = set()
    while True:
        commits = git("rev-list", "--first-parent", base).decode().splitlines()
        require(commits, "Missing production history")
        boundary = shallow.exists() and commits[-1] in shallow.read_text().splitlines()
        # An exact-depth fetch can mark the actual root shallow. The next
        # fetch removes that boundary without adding any older commits.
        require(not boundary or commits[-1] not in seen, "Incomplete production history")
        for revision in commits:
            if revision not in seen:
                seen.add(revision)
                yield revision
        if not boundary:
            return
        # Only an incomplete cold start needs older objects. Never follow a moving ref.
        git("fetch", "--no-tags", "--depth", str(2 * len(commits)), "origin", base)


def previous_matrix(root, inputs):
    return inspect_publication(root, inputs, previous=True).pairs


def read_ancestor(revision, inputs):
    # Early publications have neither a declared Oracle season nor the shared
    # row filter. Avoid materializing those matrices at all.
    if not git("ls-tree", revision, "--", "data/manifest.json"):
        raise ValueError("No production manifest")
    manifest = json.loads(git("show", revision + ":data/manifest.json"))
    if not any("availability" in entry for entry in manifest["datasets"]):
        raise ValueError("No proven Oracle season and row eligibility contract")
    archive = git("archive", "--format=tar", revision, "data")
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(fileobj=io.BytesIO(archive)) as tree:
        if any(not (item.isfile() or item.isdir()) for item in tree):
            raise OSError("Unsafe production archive")
        tree.extractall(tmp, filter="data")
        return previous_matrix(Path(tmp) / "data", inputs)


def recover(teams, inputs, previous_root=None, revision=None):
    reserves = {path: [] for path, team in teams.items() if not all(team["data"].values())}

    def collect(pairs):
        for path in reserves:
            prior, pool = pairs[path]
            options = reserves[path] + list(candidates(prior, pool))
            require(all(stamp(item["team"]) < stamp(teams[path]) for item in options),
                    f"Stale replacement of {path}")
            reserves[path] = resolve(teams[path], options)["sources"]

    previous = previous_matrix(previous_root, inputs) if previous_root else {}
    if previous:
        collect(previous)
    # A validated v1 parent already performed the cold search, including negative
    # results. A Phase 3 parent might have lost any number of earlier roles.
    indexed = previous and all("recovery" in team for team, _ in previous.values())
    # A republished reserve in an ancestor is not evidence that we have
    # reached its original revision. Only a direct complete batch ends the
    # backward search for that context.
    pending = {p for p in reserves if not previous or not all(previous[p][0]["data"].values())}
    if revision and not indexed and pending:
        for commit in ancestors(revision):
            try:
                pairs = read_ancestor(commit, inputs)
            except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError) as exc:
                cause = exc
                while cause.__cause__:
                    cause = cause.__cause__
                if isinstance(cause, OSError) and not isinstance(cause, FileNotFoundError):
                    raise
                print(f"Skipping Teamplay origin {commit}: {exc}")
                continue
            collect(pairs)
            print(f"Checked Teamplay origin {commit}, {len(pairs)} contexts")
            pending = {p for p in pending if not all(pairs[p][0]["data"].values())}
            if not pending:
                break
    for path, team in teams.items():
        team["recovery"].update(resolve(team, reserves.get(path, [])))
        validate_snapshot(team, inputs[path], DEFAULT_LANES)
