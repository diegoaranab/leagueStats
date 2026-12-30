# Difficulty v2 History

Difficulty v2 uses persisted daily Solo observations to stabilize champion difficulty without
changing the underlying `mastery_gap_pct` calculation or the Easy/Medium/Hard presentation.

## Ranked season and storage

[ranked_season.py](../tools/scraper/src/loltee_scraper/ranked_season.py) selects one
reviewed ranked season. **2026 remains active**, including across January 1.
The calendar, patch number, Oracle professional season, Drive file and cache never
select a ranked season. An unknown, missing or ambiguous selection fails before use.
`python -m loltee_scraper.ranked_season` prints the selected filename.

Each season owns one file on the operational `difficulty-history` branch. No state
is stored on `main`. The existing `difficulty-history.json` belongs permanently to
2026 and remains schema version 1, with no migration or rewrite at cutover. Later
seasons use `difficulty-history-<year>.json` with version 2 and one additional
top-level integer `ranked_season` matching the selected year. A renamed legacy file
cannot seed another season. A mismatched file fails validation.

The last rolling file becomes the archive simply by leaving it in place. Only
the selected file receives retention or same-day replacement. No archived values
are included automatically, even if their dates are recent. The archive contains
only the surviving 30-day state. Older revisions may still be inspected in Git.

Both versions store one observation per UTC date and exact
`region|tier|window|lane|champion` series. The legacy shape is shown below.

```json
{
  "schema_version": 1,
  "retention_days": 30,
  "updated_at_utc": "2026-08-30T00:30:00Z",
  "series": {
    "na|gold|7d|top|Aatrox": [
      {
        "date": "2026-08-30",
        "delta": 5.1,
        "win_rate": 49.8,
        "mastery_gap_pct": 9.2
      }
    ]
  }
}
```

## Eligible daily evidence

Only the **00:23 UTC** scheduled Pages generation uploads and persists a complete
Solo matrix. The 12:23 UTC schedule, pushes, manual runs, snapshot reuse, Pages
recovery and preview validation cannot write observations. Missing champions or
null mastery gaps stay missing. A fresh rerun replaces its eligible contexts for
that date, including removing champions now absent. Excluded contexts never
replace valid same-day evidence. Each series retains at most 30 UTC dates.

The Solo artifact includes its own manifest and is validated and uploaded
before Oracle resolution. Source exhaustion and isolated Teamplay failures
do not affect eligible observations. The scheduled writer rejects cancellation,
checks the pinned file digest after download and validates the Solo-only matrix.

The writer validates every file, all lane states and their evidence checksums
before merging. The generation date and batch must match the day captured
before the scrape and the exact workflow run and attempt. Each fresh lane must
also match that UTC date, batch and active season. A delayed write uses the
original day. A fresh acquisition spanning midnight fails closed.

A file with `difficulty_observation.source=mixed` can contain eligible lanes.
Only `state=fresh` lanes with an eligible window and original observation
`source=fresh` enter the replacement set. A Jungle failure leaves today's
earlier Jungle samples intact while fresh Top samples can replace today's Top.
Serving the same historical rows for five days adds no observations and never
changes their original dates. Normal age-based retention still applies.
The stored observation inside a historical lane may itself say `fresh`. That
describes its original acquisition. Its lane state excludes it from collection.
The production writer rejects missing states and contradictory provenance.
Teamplay, previous seasons, republication and replay never count as new samples.
See [Solo recovery](SOLO_RECOVERY.md) for the acquisition and artifact lifecycle.

A 7d or 14d aggregate can still contain previous-season matches after a ranked
reset. A recent scrape alone cannot establish coverage. A new `RankedSeason`
defaults to **no eligible windows**. Its `eligible_windows` tuple explicitly
allows reviewed windows for accumulation. All others are marked `transition` and
excluded again by the writer. A specific dataset can also be marked `transition`.
Confirm coverage independently for each window, including `current`. No reset
date or waiting period is inferred. This controls historical accumulation only.
The displayed current statistic can still reflect mixed matches. All three
windows remain enabled for 2026.

The writer checks the history revision used for scoring, rejects a stale merge
or superseded main revision, validates before atomic replacement and stages only
the active path on a detached checkout. A normal fast-forward push rejects a
concurrent writer. Missing operational state, a deleted season file or malformed
active history requires investigation. Never repair it by publishing empty state.

## Future cutover and rollback

1. Record the current main and operational SHAs. Inspect the validated final
   state with `git show <history-sha>:<filename>` in a temporary directory.
   Verify coverage and obtain separate approval for the new ranked season.
2. In a reviewed PR, add one `RankedSeason` to `REVIEWED_SEASONS` and select
   its year with `resolve_season` in the same module. Keep the legacy identity
   and all prior entries. Update the activation assertions in tests. Leave
   unverified windows disabled until separately reviewed. No workflow or Oracle
   changes are needed.
3. Run offline tests and replay frozen data. Verify the candidate starts with
   zero prior samples and the old file remains byte-identical. Verify CI and
   the automatic deployment after merge. An absent new file starts empty in
   memory. Only the first eligible scheduled write creates it. Confirm the
   new filename, source dates and unchanged archive on the operational branch.
4. To roll back, restore the previous reviewed selector and window policy by PR.
   Verify the deployment and previously recorded file before the next scheduled
   write. Scoring still ignores expired dates. Resumed writes apply normal
   retention to the reactivated file. The newer file remains intact. To recover
   older state, inspect `git log origin/difficulty-history -- <filename>`, extract
   the reviewed revision and validate it with `load_history(..., season=...)`.
   Any operational restoration or historical reuse requires separate approval.
   Never force-push, combine seasons or redate observations.

### Frozen regression replay

Export one healthy, all-fresh production `data/` tree and the matching season file to
temporary paths. Use the same snapshots for both interpreters. Operational
history may have advanced since publication. The reference is the baseline
calculation on these inputs, including the original Solo timestamps.

```bash
replay=tools/scraper/tests/replay_difficulty.py
PYTHONPATH="$baseline/tools/scraper/src" python "$replay" "$data" "$history" > "$tmp/baseline.json"
PYTHONPATH=tools/scraper/src python "$replay" "$data" "$history" > "$tmp/candidate.json"
cmp "$tmp/baseline.json" "$tmp/candidate.json"
```

The replay recalculates mastery, ranks, scores, samples, labels and metadata
from each Solo lane. It excludes generation and lane provenance from the
comparison and refuses mixed or different-season input. Compare historical
rows and evidence directly with the prior validated snapshot.

## Difficulty v2 scoring

Within the selected season each scrape selects the exact `region|tier|window|lane|champion` series and combines it with the
current UTC day's `mastery_gap_pct`. Only observations from the last 30 days are eligible. Missing
days stay missing: they are not interpolated or replaced with zero. Future observations are ignored.
If history already includes the current UTC date, the current scrape replaces that value in memory
for scoring. This makes the latest scrape authoritative without modifying the persisted file; only
the midnight persistence job writes history.

Smoothing begins when the effective series contains at least seven distinct daily observations,
including the current scrape. Until then, `difficulty_score` is the current `mastery_gap_pct`, so
bootstrap behavior matches the snapshot-based calculation.

For an eligible series, Difficulty v2 computes the median and median absolute deviation (MAD) of
`mastery_gap_pct`. When MAD is greater than zero, every value is winsorized to:

```text
robust_sigma = 1.4826 * MAD
lower = max(0, median - 3 * robust_sigma)
upper = median + 3 * robust_sigma
```

Outliers are clamped, not deleted. When MAD is zero, values are deliberately left unchanged.

The clamped values are averaged with actual UTC date ages and a seven-day half-life:

```text
weight = 2 ** (-age_days / 7)
difficulty_score = sum(clamped_value * weight) / sum(weight)
```

A value from seven days ago therefore has half today's weight; one from 14 days ago has one quarter.
More history generally improves stability, while exponential decay keeps older observations from
dominating recent evidence.

Finally, champions are sorted by `difficulty_score` only against champions in the same region,
tier, window, and lane. Existing deterministic rank/name tie breakers and approximately equal
tertile boundaries assign Easy, Medium, and Hard labels. Diagnostic sample counts and whether
smoothing was applied are included in generated data, but history details and intermediate MAD
values are not shown in the UI.
