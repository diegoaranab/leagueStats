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
Invalid candidates and zero current Solo lanes block publication. Zero
Teamplay recommendations require an explicit validated declaration. A partial
acquisition is visible in the logs and lane metadata.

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
cache whose original download is at most 48 hours old. If both sources fail,
the publisher declares Teamplay unavailable. Only a validated live download refreshes the cache and its
`downloaded_at`. Cache reuse never renews that timestamp.

`oracle_downloaded_at` determines cache eligibility. `oracle_last_match_at`
records the newest professional match and is observational: an authenticated,
valid download remains current even if the latest match is older than 24 hours.
Cached sources are identified through dataset `meta.oracle_source` and warnings.

## Publication policy

One read-only preparation job owns the refresh. Production and preview first
restore the validated previous evidence. A compatible push reuses the complete
matrix, including any declared outage, without Python dependencies or network
acquisition. A refresh validates the isolated Solo matrix and pins its file
paths and bytes before touching Oracle. The eligible schedule also uploads
that directory for the independent history writer. Resolving Oracle next keeps
the existing cache and scoped Drive secrets in one job without transferring a
large CSV to another runner.

| Condition after Solo validation | Publication |
| --- | --- |
| Authenticated live source | Both modes with current evidence |
| Live failed, verified original download at most 48 hours old | Both modes with cache provenance and warning |
| Live failed and no eligible cache, or incompatible active seasons | Solo plus `oracle_unavailable` |
| Valid file, no eligible patches or games | Solo plus `insufficient_professional_evidence` |
| Some contexts have eligible champions | Keep supported rankings and explain individual empty lanes. Declare insufficient evidence for each entirely empty context |
| No qualifying champions anywhere | Solo plus insufficient evidence throughout |
| Isolated aggregation, ranking or computed output failure | Discard every staged ranking. Publish Solo plus `teamplay_generation_failed` |
| Missing or historical Solo lane | Preserve Solo resolution and exclude that lane from current professional joins |
| Invalid Solo, changed input, storage error, missing artifact, unsafe replacement or conflicting writer | Fail the affected operation. Never promote an invalid artifact |
| Next eligible successful refresh | Rebuild from fresh inputs, replacing every declaration |

Both seasons remain explicitly configured for 2026. The existing CSV validity
ratio allows some invalid rows. Apply year **and** UTC match date checks to
patch selection and aggregation as well. A minority of conflicting season labels
can otherwise affect pick and denial scores. Inspect the skipped-row warning.
A limited patch set or incomplete rows can still support rankings.

The [publisher](../tools/scraper/src/loltee_scraper/publish_teamplay.py)
checks the selected file against its resolution report. It isolates computed
results in memory, checks joins, reloads the original Solo files, compares
digests and writes a new directory with a new manifest. It renames that
directory into the empty output location. No previous Teamplay files or
backups are merged. The final validator checks all 144 entries and protects
prior Solo timestamps. Separate digest checks bind the writer and Pages build
to the same validated bytes. The history writer checks its own input digest,
manifest, acquisition day, batch, scoring revision and current main.

A green degraded run is visible in warnings and job summaries. Inspect the
source state, original download age, latest match, game count, patches, lane
counts, reason and artifact names. For download failures check the independent
Drive diagnostic and cache age. For computation failures inspect the affected
context and reproduce with frozen inputs. A preview never writes either
operational branch. A degraded or cached preview cannot establish activation.

### Recoverable evidence and rollback

Every successful snapshot push adds a normal Git descendant. When only Pages
can supply a validated parent for a full refresh, transfer that recovery once,
recheck its digest and matrix and commit it as an ancestor in the writer's
local checkout. A single push publishes the final tip. This also protects the
only surviving ranking if the first replacement is degraded. To locate the
last usable Teamplay revision after consecutive outages, fetch full
`production-data` history and examine ancestors newest first in a temporary
directory. From the repository root run the following in Bash.

```bash
set -euo pipefail
git fetch origin production-data:refs/remotes/origin/production-data
scratch=$(mktemp -d)
for revision in $(git rev-list --first-parent origin/production-data); do
  mkdir "$scratch/$revision"
  git archive "$revision" data | tar -x -C "$scratch/$revision"
  if python3 .github/scripts/validate-production-data.py --previous --require-teamplay \
      --root "$scratch/$revision/data" --regions na lan las \
      --tiers iron bronze silver gold platinum emerald diamond master \
      --windows current 7d 14d --lanes top jungle middle bottom support; then
    echo "Inspect $revision and its manifest for the needed contexts"
    break
  fi
done
```

This is read-only inspection. The check requires at least one usable ranking.
Verify the specific context, acquisition dates and exclusions before further
analysis. No ancestor is served or copied forward. Phase 4 historical Teamplay
presentation remains deferred.

Prefer a targeted fix through a reviewed PR. Preserve both operational branches
and pin their current revisions and Pages contents. Before reverting a reader
or validator, run that revision's validator and browser against those exact
files, including mixed Solo lanes and declarations. An older reader can show
an invalid Draft for a declared outage. If incompatible, keep the new contract
until a compatible validated generation exists. Verify automatic deployment,
the selected snapshot and the next eligible history write. Never reset a
branch, replay observations or copy an older Teamplay ranking into newer Solo.
