# Architecture

LeagueStats serves Solo Queue and Flex / Clash recommendations through static
JSON and an Angular SPA, without an always-on backend.

## Solo pipeline

```text
LoLalytics -> Python scraper -> exact rank/window/lane matrix
          -> validate acquisition -> score current lanes
          -> resolve each lane against production-data -> static Solo JSON
```

The matrix covers NA / LAN / LAS, exact Iron through Master ranks, `current` /
`7d` / `14d`, and top / jungle / middle / bottom / support. Playwright loads the
ladder pages and BeautifulSoup inspects the source before eligibility filtering.
The scraper computes champion ranks and mastery-gap observations for current
rows. [Solo recovery](SOLO_RECOVERY.md) then restores any affected lanes
from a validated, isolated copy of the previous publication. The public rows
and their original evidence travel together through Git, artifacts and Pages.

LoLalytics window mapping is deliberate: `current` sends no explicit `patch`
query parameter, `7d` sends `patch=7`, and `14d` sends `patch=14`.
Solo Recommended Bans use champions with positive PBI from the selected lane.

## Difficulty v2

```text
Raw mastery-gap observation -> daily persisted history
                            -> median/MAD winsorization
                            -> recency weighting (seven-day half-life)
                            -> lane/context-relative difficulty classification
```

The dedicated `difficulty-history` branch stores a separate rolling file per
ranked season. The original `difficulty-history.json` is reserved for 2026.
`ranked_season.py` selects the active file and eligible windows independently
of Oracle. Inactive files remain archived in place.
Scoring combines selected history with the current
observation; smoothing starts at seven distinct daily samples and uses up to
30 days of history. Without sufficient samples, scoring uses the current
mastery gap. Easy / Medium / Hard classifications compare champions within the
same region, exact rank, window, and lane.

See [Difficulty v2 History](DIFFICULTY_HISTORY.md) for persistence rules, formulas,
and fallback behavior.

## Teamplay pipeline

```text
Current Solo lanes + Oracle's Elixir professional data
  -> Teamplay builder -> role-specific pro evidence
  -> Flex / Clash ranking + Teamplay Recommended Ban ranking
  -> static Teamplay JSON
```

The builder blends lane-normalized professional pick and role-adjusted ban
evidence with Solo strength. Its eligible pool requires a professional pick and
at least five combined professional picks and bans. Teamplay v3 pick ranking
asks “What should we pick/value?”; the separate denial ranking asks “What should
we deny?” Ban evidence receives role-specific credit through role pick share.
The stored lane arrays retain pick order, with separate ban scores and ranks.
Teamplay omits a lane with historical or missing Solo evidence, labels its
absence and continues to rank unaffected lanes.

See [Data Schema](DATA_SCHEMA.md#teamplay-recommended-bans) for the scoring
formulas, eligibility, tie breakers, and frontend Recommended Bans behavior.

## Frontend and static data

The Angular SPA reads these paths relative to the deployed app's base URL:

- Solo: `data/{region}/{tier}/{window}.json`
- Teamplay: `data/teamplay/{region}/{tier}/{window}.json`
- Manifest: `data/manifest.json`

Generated files live under `apps/web/public/data/` and are intentionally
gitignored. The results route uses query state for `mode`, `region`, `tier`,
`window`, `lane`, and `sort`. Mode chooses the dataset family; lane and sorting
operate on the loaded data. The responsive lane selector supports mobile use.
Recommended Bans show up to three champions from the selected pool, independently
of Difficulty and Sort.

## CI and deployment

[PR Validation](../.github/workflows/pr-validation.yml) runs on pull requests
targeting `main` and supports manual dispatch. It runs Python offline unit tests,
Python compile validation, and an Angular production build. It performs no
scraping, deployment, or history writes. A newer run cancels an older run for
the same PR/ref.

[Production deployment](../.github/workflows/deploy-pages.yml) runs on pushes to
`main`, manual dispatch, and daily schedules at **00:23 UTC** and **12:23 UTC**.
Production and the read-only preview restore prior evidence before clearing
output. Schedules, manual runs and changes to the scraper or frontend dataset
model/loader attempt a complete refresh. Compatible pushes reuse a validated
current-season snapshot without scraping. Validator and deployment workflow
changes alone can retain that path.

`production-data` is an operational state branch containing only the deployable
dataset under `data/`. Generated data remains gitignored on `main`. The validator
checks the complete matrix, counts, availability, provenance and joins before
upload and after download. New files must explain every empty lane.
Phase 1 Teamplay files can have empty lanes when their exclusion counts agree
with the Solo pool and another lane in the same file has picks.
Invalid candidates, zero current Solo lanes or zero Teamplay champions block
publication. A partial acquisition is visible in the logs and lane metadata.

A missing or invalid branch can bootstrap from the validated Pages matrix.
A Git retrieval error stops the run. The build waits for any required snapshot
write. Production shares the `pages` concurrency group with in-progress
cancellation disabled. The writer also checks the original production revision
and current main before a normal fast-forward push.

Production and preview generation load the selected season for scoring. Only the **00:23 UTC
scheduled run** persists daily observations on `difficulty-history`, using a
complete Solo matrix artifact tied to the original scrape date and run attempt. Push, manual, and 12:23 UTC runs do not write
history. Unlike `production-data`, which is the last-known-good deployable
snapshot, `difficulty-history` stores the rolling observations used by Difficulty
scoring. See [Difficulty v2 History](DIFFICULTY_HISTORY.md) for details.

## Oracle source resilience

Production retrieves the official Oracle's Elixir CSV through the authenticated
Google Drive API. If that fails, it uses a structurally validated, checksum-verified
cache whose original download is at most 48 hours old; otherwise it fails before
Teamplay generation. Only a validated live download refreshes the cache and its
`downloaded_at`. Cache reuse never renews that timestamp.

`oracle_downloaded_at` determines cache eligibility. `oracle_last_match_at`
records the newest professional match and is observational: an authenticated,
valid download remains current even if the latest match is older than 24 hours.
Cached sources are identified through dataset `meta.oracle_source` and warnings.
