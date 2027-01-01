# Scraper

This package contains the LoLalytics scraping pipeline used to generate static JSON files for the Angular app.

## Install

```bash
pip install -r requirements.txt
python -m playwright install chromium
```

## Single dataset

```bash
python -m loltee_scraper --region na --tier diamond --window 7d
```

## Full matrix + manifest

```bash
python -m loltee_scraper.run_matrix --output-root ../../apps/web/public/data
```

Outputs:

- `apps/web/public/data/{region}/{tier}/{window}.json`
- `apps/web/public/data/manifest.json`

### Restoring Solo evidence

For recovery, pass `--previous-root` to `loltee_scraper.run_matrix` with the
validated prior `data/` directory, separate from the new output. Include
`--difficulty-history-file` for scoring against the active rolling history.
The generator never treats an existing output file as a successful earlier run.
Deployment and preview set `DIFFICULTY_OBSERVATION_BATCH` to the run and attempt.
Local output without a batch cannot pass production validation.

[The recovery guide](../../docs/SOLO_RECOVERY.md) covers the validation command,
source diagnostics, artifact lifecycle and rollback. To exercise the lifecycle
without network access, run `python -m unittest discover -s tools/scraper/tests -v`
from the repository root with the scraper installed.

### Teamplay denial priorities

`build_teamplay` also generates `teamplay_ban_score` and `teamplay_ban_rank` for
its existing eligible lane pools. Denial priority weights normalized role-adjusted
pro bans at 70%, normalized pro role picks at 20%, and Solo strength at 10%.
This is separate from the unchanged 90% pro / 10% Solo pick ranking.
See [the data schema](../../docs/DATA_SCHEMA.md#teamplay-recommended-bans) for
metadata and deterministic ordering. No full scrape is needed to test this feature:
`python3 -m unittest discover -s tools/scraper/tests -p 'test_teamplay_bans.py' -v`.

## Oracle CSV reliability validation

`loltee-oracle-download` retrieves the configured official CSV using authenticated
Google Drive API access. On failure it uses a validated, checksum-verified cache
whose original download is no older than the configured limit (48 hours in
production); otherwise it fails. Install with `pip install -e tools/scraper`.

Live downloads pass Drive size and MD5 checks and CSV validation before replacing
the output or refreshing the cache. Cache reuse preserves the original download
time. Result states are `FRESH`, `CACHED`, and `FAILED`. Download age controls
cache eligibility; latest-match age is observational and does not gate production.
`content_changed` reports whether the validated content differs from prior data.
The isolated GitHub workflow `oracle-download-validation.yml` exposes this
validation only through `workflow_dispatch` and does not generate or publish
application data.

A file can pass its 95% validity threshold while individual records fail.
The downloader, latest-patch selection and aggregation share the record
checks in `oracle_evidence.py`. Only valid rows contribute to games, picks,
wins, bans or deduplication. A game may retain other valid observations.
Players require a nonblank participant ID and champion and a result of
`0` or `1`. Team rows need none of those three fields. Both require a game ID,
league, patch, known position, Blue or Red side, matching configured year
and UTC match year. A future match timestamp still rejects the file.
A valid row with incomplete coverage keeps its existing warning. Only
undated local test fixtures can omit the season columns when the caller
supplies no year. Production always supplies the configured year.

For a full production or preview refresh, validate the isolated `run_matrix`
output with `validate-production-data.py --solo-only --generated` and the
production dimensions before resolving Oracle. The workflows use
`--require-production-current --allow-unavailable` to explicitly report an
exhausted search. The independent diagnostic and default CLI still fail on
download failure. Assemble the selected matrix into a new directory with
`python -m loltee_scraper.publish_teamplay --solo-root "$solo" --output-root "$output" --oe-csv "$csv" --oracle-metadata "$metadata"`.
With validated previous evidence also pass `--previous-root "$previous"`.
Supply `--revision "$base"` when a pinned production-data commit exists.
The [Teamplay recovery guide](../../docs/TEAMPLAY_RECOVERY.md) describes
the cold search and why a full validator rollback needs a compatibility plan.
Run the complete validator with `--generated` and the same replacement guards
before any upload. See the [decision table and rollback](../../docs/ARCHITECTURE.md#publication-policy).

### Sample provenance

The aggregation pass keeps the UTC maximum and represented leagues alongside
the distinct filtered game IDs. The original file timestamp and configured
leagues remain separate. The publisher checks the [additive fields](../../docs/DATA_SCHEMA.md#competitive-sample-and-solo-inputs)
across the matrix, including Solo acquisition against each fresh input.
Undated local fixtures cannot supply a last included match. Run the offline
suite and [rollback checks](../../docs/TEAMPLAY_RECOVERY.md#verification-and-rollback)
before publishing changes.

### Oracle season change

`src/loltee_scraper/oracle_season.py` selects the active year explicitly.
The diagnostic and both data workflows use that selection. The CSV path,
cache file and cache key prefix derive from the year. The 2026 cache stays
compatible. A new year starts with a separate cache.

1. Confirm the new file ID against the official Oracle's Elixir publication.
   In a separate candidate branch, add it to `DRIVE_FILES` and set
   `ACTIVE_SEASON` to that year. Update the default and missing-year tests
   for the reviewed change. Keep the previous mapping for rollback.
2. Run the scraper tests and **Validate Authenticated Oracle Download**
   on the candidate commit. Verify the ID, MD5, size, SHA-256, valid rows,
   games, and last match. A fresh download can contain old games. Keep the
   minimum size, record ratio, year and date checks unchanged.
3. Run **Validate Data Generation** on that same branch. Require a live
   authenticated result and a non-degraded preview for cutover evidence. Check the filtered Teamplay
   games, actual patches, warnings and nonempty rankings in the preview.
   The production validator must accept all 72 Solo and 72 Teamplay files.
   No eligible games or missing datasets block cutover. With fewer than three
   patches or incomplete rows, document the coverage and obtain acceptance
   before switching. Otherwise wait for more data.
4. Keep production on its validated season until the separate activation PR
   passes review and CI. After merge verify automatic Pages, the deployed
   manifest, Oracle timestamps and coverage. To roll back, revert the activation
   through a reviewed PR and recheck the previous source and Pages. Never copy
   a cache between years or extend the 48-hour limit.
