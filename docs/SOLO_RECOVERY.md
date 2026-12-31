# Solo recovery

Each of the 360 Solo lanes has an independent key made from region, exact
ranked tier, window and lane. For example, `lan|master|7d|jungle` can reuse
only that exact selection. Ranked season is provenance. Difficulty and sort
are display preferences.

## Where the last valid rows live

The operational `production-data` branch stores the resolved rows in
`data/{region}/{tier}/{window}.json`. The [lane evidence](DATA_SCHEMA.md#lane-provenance)
travels in the same file. This keeps picks, bans and provenance together through
artifact downloads, Git and Pages bootstrap. A whole-file backup can lose a
healthy neighboring lane on the next partial acquisition. A second lane store
would require coordinating two publications. Solo no longer creates or reads
`.last_success.json` copies. Teamplay uses a separate bounded reserve in its own JSON.

A validated Phase 1 file can supply its recorded Solo acquisition timestamp
(`generated_at_utc`), ranked season, observation and warnings. This is the
only timestamp available for the whole legacy acquisition. New files record
the completion time of each lane separately. A Git commit time, build date or
Pages response date cannot establish when the ladder was observed.

## Source classification

1. Playwright checks navigation, response and final public URL. It scrolls
   incrementally and waits for stable row count, placeholder count, document
   height and bottom position. Bounded extra scroll events allow pending rows
   to load. A timeout, failed request or unresolved placeholder is a technical
   failure.
2. The parser checks the rendered table header, column positions, build links,
   available lane and selection markers, identities and contiguous source
   ranks. It rejects malformed or non-finite numbers, unsupported values,
   duplicates and detectable truncation before applying eligibility rules.
   A missing optional win delta or mastery delta can be legitimate.
3. The existing tier set and 1% pick-rate rule apply. One eligible champion
   suffices. A complete valid table with no qualifying champions produces
   `no_eligible`. An explicit insufficiency message in a main status or alert
   with the expected header and no rows can produce `insufficient_source`.
   An empty extraction alone is a technical failure. The public DOM cannot
   establish every match-coverage condition or detect an unmarked missing tail.
4. Each technical attempt logs a reason and row counts. The existing retry
   budget is three attempts with delays of zero, two and five seconds.
   Confirmed scarcity ends retries. Inspect the final lane diagnostics and
   workflow logs for `access`, `timeout`, `navigation`, `context`, `structure`,
   `columns`, `empty_extraction`, `malformed_number`, `malformed_row`,
   `duplicate`, `rank_gap`, `incomplete_load` or `extraction`.

## Resolution and consumers

Score only the current valid rows. A newer valid acquisition replaces its
lane. Otherwise copy the exact previous ordered rows and their original
evidence once. A historical lane stays historical until fresh evidence
arrives. There is no age cutoff and no chain of older fallback records.
An earlier ranked season is allowed and displayed. Without prior evidence,
record `insufficient_data` for either scarcity reason or `unavailable` for a
technical failure. A stale replacement or invalid candidate stops publication.

Results show the date, any earlier season and current reason above the affected
picks. Expand for the exact UTC time, original warnings and generation details.
The selected lane supplies both picks and positive-PBI bans. Filtering can hide
every pick while keeping lane-wide bans. Clear difficulty retains the sort.
Change filters opens the existing drawer. HTTP Retry reloads the static file.
Only a later generation can acquire new source rows.

The [scheduled writer](DIFFICULTY_HISTORY.md#eligible-daily-evidence) validates
the complete Solo artifact and replaces only eligible fresh lane contexts.
A fallback cannot rescore the original rows or supply a new sample. Teamplay
joins only current Solo lanes to Oracle and identifies each excluded lane.
The Oracle cache, professional scoring, thresholds and season are unchanged.
See the [publication policy](ARCHITECTURE.md#publication-policy) for professional
outages. [Teamplay recovery](TEAMPLAY_RECOVERY.md) preserves original joins separately.

## Generation and failure handling

- Production and read-only preview source
  [the same restoration script](../.github/scripts/restore-production-data.sh)
  before clearing output. It records the branch revision, extracts a separate
  Git archive under `RUNNER_TEMP` and validates it with `--previous`. A failed
  remote lookup, fetch or archive operation aborts. Only a confirmed absent
  branch or an invalid matrix can fall back to isolated Pages recovery.
- Compatible pushes reuse the validated current-season branch or bootstrap
  from validated Pages. A refresh passes `--previous-root` to the matrix
  generator. Both the previous directory and new files stay separate. Local
  JSON replacement is atomic. Preview never publishes or writes history.
- Validation checks both modes, exact paths, one batch, a unique manifest,
  contexts, counts, numeric fields, provenance, checksums and Teamplay joins.
  It reports degraded counts. An unexplained empty lane, a matrix with no
  fresh Solo lanes, or empty Teamplay without a valid declaration blocks replacement. When
  neither archive validates, even a first publication requires every Solo lane
  fresh. This conservative guard protects potentially recoverable evidence.
  A damaged matrix can therefore hold back otherwise usable new rows.
- The candidate must preserve or advance each original timestamp in intact
  earlier Solo files. The production artifact is revalidated on download.
  The writer checks its pinned branch revision and current main and uses a
  normal fast-forward push. A stale writer must start from a new checkout.
  The build waits for required persistence. An interrupted later Pages deploy
  can leave the validated branch ahead of Pages. The next run reads that branch.
- The 00:23 UTC history job has a separate artifact and revision check. It
  can retain eligible Solo observations even when a later Teamplay step fails.
  A compatible deployment, preview or push never manufactures a new day.

## Offline verification and rollback

Export the branch into a temporary directory and check its full matrix from
the repository root. Use a pinned revision for reproducible comparisons.

```bash
scratch=$(mktemp -d)
git archive origin/production-data data | tar -x -C "$scratch"
python .github/scripts/validate-production-data.py --previous --root "$scratch/data" \
  --regions na lan las --tiers iron bronze silver gold platinum emerald diamond master \
  --windows current 7d 14d --lanes top jungle middle bottom support
```

For a new candidate use `--generated --protect-root "$scratch/data"` in place of
`--previous` and set `--root` to the isolated output. With no usable archive,
add `--complete`. Inspect the first failed path, current lane reason and
original timestamp before accepting a repair. After a Pages build with route
entries, run `python apps/web/tests/solo_snapshot_browser.py --evidence "$scratch/visual"`
for controlled UI comparisons.

For rollback, keep the last valid revision intact. Prefer a reviewed targeted
fix that preserves the reader and writer contract. A full revert needs a
validated all-fresh matrix compatible with the previous frontend and history
writer. An older reader can hide mixed provenance. Verify compatibility offline,
revert through a reviewed PR and check the automatic deployment, snapshot and
next eligible scheduled history run. Never backdate observations or overwrite
operational branches by hand.
