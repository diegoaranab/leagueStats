# Data Schema

## Dataset File

Path format:

```text
apps/web/public/data/{region}/{tier}/{window}.json
```

Top-level shape:

```json
{
  "meta": { "...": "..." },
  "data": {
    "top": ["champion", "..."],
    "jungle": [],
    "middle": [],
    "bottom": [],
    "support": []
  }
}
```

## `meta`

- `source`: string
- `region`: `na | lan | las`
- `tier`: `iron | bronze | silver | gold | platinum | emerald | diamond | master`
- `window`: `current | 7d | 14d`
- `min_pick_rate`: number
- `allowed_tiers`: string[]
- `generated_at_utc`: ISO timestamp
- `is_partial`: boolean
- `failed_lanes`: string[]
- `warnings`: string[]
- `ranked_season`: integer identifying the Solo ranked season
- `difficulty_observation`: Solo source provenance with UTC `date` (YYYY-MM-DD),
  `batch` (generation run and attempt, or null outside production) and `source`
  (`fresh`, `transition` or `mixed` for deployable Solo output)
- `difficulty_method`: string
- `difficulty_history_retention_days`: number
- `difficulty_history_min_samples`: number
- `difficulty_history_half_life_days`: number
- `difficulty_history_outlier_method`: string
- `difficulty_history_smoothed_count`: number
- `difficulty_history_fallback_count`: number
- `rank_mode`: string
- `difficulty_colors`: object
- `leagues_used`: string[]
- `patches_used`: string[]
- `total_games_filtered`: number
- `oracle_source`: string (live endpoint name or `cache`)
- `oracle_downloaded_at`: ISO timestamp | null (when LeagueStats retrieved this exact CSV)
- `oracle_selected_at`: ISO timestamp (when this workflow selected the source)
- `oracle_last_match_at`: ISO timestamp | null (newest valid record in the file before competitive filtering)
- `oracle_download_age_seconds`: number | null
- `oracle_data_age_seconds`: number | null
- `oracle_content_changed`: boolean | null
- `inclusion_mode`: string
- `excluded_zero_pro_count`: number
- `excluded_low_evidence_count`: number
- `score_formula`: string
- `pro_score_formula`: string
- `teamplay_ban_score_method`: string (Teamplay: `teamplay_deny_v1`)
- `teamplay_ban_score_formula`: string (see below)
- `ban_credit_mode`: string
- `eligibility_rule`: string

## Competitive sample and Solo inputs

New dated Teamplay calculations add two independent facts to `meta`.
The [Results field map](RESULTS_EVIDENCE.md) describes their presentation.

- `professional_sample` accompanies computed positive coverage, including
  declarations that retain that coverage. Its exact keys are `last_match_at`
  (maximum UTC timestamp among eligible records), `leagues` (sorted unique
  represented subset of configured `leagues_used`) and `incomplete_records`
  (boolean from the same slice). These values use the same validated rows as
  the distinct game IDs in `total_games_filtered`, after league and patch
  selection and before champion slot and ban deduplication. No raw rows ship.
  The date must belong to the selected Oracle season and be no later than
  `oracle_last_match_at`. All contexts in one publication agree on this sample.
- `solo_inputs` appears on rankings with the new sample. Each fresh Solo lane,
  including a lane with no qualifying professional picks, maps to exactly
  `acquired_at_utc` and `source` from its original observation. Context,
  ranked season and batch are already bound by the paired files.
  Non-fresh lanes have no entry. Placeholders carry no ladder inputs.

Earlier v1 publications omit both fields. The validator checks the full new
shape when present, including hidden reserves. The manifest dataset digest
and the origin team digest cover the new fields. The recovery version, basis,
selection rules, pre-existing hashes and stored originals stay unchanged.

## Lane provenance

Each newly generated Solo file has one `meta.lane_states[lane]` record for
every requested lane. The file timestamp and ranked season describe the
generation. Read the acquisition time and source season from the lane.

| State | Rows and evidence | Current reason |
| --- | --- | --- |
| `fresh` | Nonempty new rows and original evidence | null |
| `historical` | Nonempty preserved rows and original evidence | Insufficient or technical |
| `insufficient_data` | Empty array and null evidence | `insufficient_source` or `no_eligible` |
| `unavailable` | Empty array and null evidence | Technical failure |

The four fields are `state`, `reason`, `diagnostics` and `evidence`.
Diagnostics describe the final current attempt. `observed = valid + malformed`
and `valid = rejected + accepted`. Even a nonzero accepted count cannot make
an incomplete extraction fresh. See [source classification](SOLO_RECOVERY.md#source-classification).

Evidence contains `acquired_at_utc`, `ranked_season`, `difficulty_observation`
(original UTC date, batch and `fresh` or `transition`), original `warnings`
and `sha256`. The digest covers the ordered JSON array
`[region, tier, window, lane, evidenceWithoutSha256, rows]`. Digests use
Python JSON with sorted object keys, ASCII escapes, compact separators, no
non-finite values and UTF-8 encoding. They detect accidental corruption.

Any non-fresh Solo lane sets `is_partial=true` and the file-level observation
source to `mixed`. Solo `failed_lanes` lists only technical failures with no
usable backup. Scoring counts describe all displayed rows. Legacy Phase 1
files can seed recovery only with validated rows, complete context and original
ranked provenance. Older files can still be displayed by the frontend.

Available Teamplay retains the Solo generation provenance for inspection. It has no Solo
lane map. Its `failed_lanes` lists all non-fresh Solo lanes. Its `empty_lanes`
maps each empty lane to `solo_unavailable` or `no_eligible_pro`. Phase 1
Teamplay files predate that map. They require consistent aggregate exclusion
counts and at least one champion in the file. Scoring counts
reflect the fresh Solo input pool. Only eligible fresh Solo observations enter
[Difficulty history](DIFFICULTY_HISTORY.md).

The Oracle download and match timestamps are intentionally independent. Cache
acceptance uses `oracle_download_age_seconds`; it does not require a professional
match within the last 24 hours. `oracle_last_match_at` and
`oracle_data_age_seconds` describe match coverage for observability and the UI.

## Teamplay availability

New Teamplay files carry `meta.oracle_season` and a two-field `meta.availability`
object. Its exact copy appears in the manifest entry as `availability`. The
paths and all five lane keys are stable. Older files omit both fields and use
the earlier join and coverage checks. A legacy matrix still needs usable picks.

| `state` | `reason` | Manifest `status` |
| --- | --- | --- |
| `available` | null | `ok` or `partial` |
| `insufficient_data` | `insufficient_professional_evidence` | `insufficient_data` |
| `unavailable` | `oracle_unavailable` or `teamplay_generation_failed` | `unavailable` |

An available file has at least one recommendation. Individual empty lanes retain
the existing `empty_lanes` meanings. Warnings and `is_partial` describe coverage
independently. Unavailable and insufficient files have exactly five empty
arrays, zero manifest count, no ranking, score or lane evidence fields,
`is_partial=false`, empty warnings and empty failed lanes. The declaration
describes the whole context. The required metadata includes mode, exact
region, tier, window, ranked and professional seasons, the matching Solo
observation and `generated_at_utc` for publication. A failed source has no
acquisition or coverage fields. After a verified selection the seven Oracle
source fields remain, with leagues, patches and filtered game count only when
the slice is known. All contexts share source provenance. A technical outage
covers the whole matrix. A declaration cannot itself supply an original ranking.

## Teamplay recovery v1

New Teamplay JSON adds a sibling named `recovery`. The top-level `meta`
and `data` still describe the current attempt exclusively. The old two-key
payload remains readable. All 72 Teamplay and 72 Solo paths stay fixed.

| Field | Contract |
| --- | --- |
| `version` | Integer 1 |
| `basis` | Null on a declaration. Otherwise each role carries the original professional pick and adjusted-ban normalization maxima, plus rejected pick/ban count pairs in Solo order |
| `sources` | Newest first, at most one needed origin per role plus a complete reserve. Each source stores one context's original `team` and `solo` files, original `basis` (null for Phase 3) and `origin` checksums. No nested recovery |
| `display` | Only historical roles, mapped to zero-based source indices. Use the entire associated lane array, including its denial ranks. A missing index leaves current rows or the explicit empty reason in force |

The manifest entry's `champion_count` counts current rows. Its `sha256`
covers the complete dataset including reserves. Its `recovery` summary gives
`version`, `served_count`, `historical_lanes`, `current` and ordered `origins`.
Each identity contains `teamplay_sha256` of the original two-key payload,
`solo_sha256` of the matching original Solo file and `basis_sha256` of the
normalization evidence (or JSON null). All use the canonical digest above.
The publisher verifies the original manifest entries and matrix before
taking these identities. Phase 3's two dataset checksums already cover the
first two inputs. A reserve preserves the original acquisition evidence and
batch. The current reason and attempt timestamp stay outside the origin.

See [resolution and trust boundaries](TEAMPLAY_RECOVERY.md) for source
selection, age, seasonal provenance, integrity checks and rollback.

## Champion Object

The frontend accepts legacy nullable fields. Production requires positive
increasing integer ranks, contiguous filtered ranks, finite percentage rates,
an integer PBI and unique champion names per lane. Missing optional deltas
can leave mastery and difficulty fields null with zero samples.

- `lane`: lane key
- `rank`: number | null
- `filtered_rank`: number
- `name`: string
- `icon_url`: string | null
- `champion_url`: string | null
- `tier`: string
- `win_rate`: number | null
- `win_delta`: number | null
- `pick_rate`: number | null
- `ban_rate`: number | null
- `pbi`: number | null
- `delta`: number | null
- `best_win_est`: number | null
- `mastery_gap_raw`: number | null
- `mastery_gap_pct`: number | null
- `difficulty_score`: number | null
- `difficulty_history_samples`: number
- `difficulty_history_applied`: boolean
- `difficulty`: `easy | medium | hard | null`
- `difficulty_color`: hex string | null
- `difficulty_order`: number | null
- `teamplay_rank`: number | null
- `teamplay_ban_score`: number | null (Teamplay internal denial score, rounded to 4 decimals)
- `teamplay_ban_rank`: number | null (Teamplay lane ban priority, starting at 1)
- `solo_strength_score`: number | null
- `pro_pick_count`: number
- `pro_role_pick_rate`: number | null
- `pro_ban_count`: number
- `pro_ban_rate`: number | null
- `champion_total_role_picks`: number
- `role_pick_share`: number | null
- `role_adjusted_ban_rate`: number | null
- `pro_win_rate`: number | null
- `pro_score`: number | null
- `flex_clash_score`: number | null
- `pro_flex_roles`: number
- `badges`: string[]

## Manifest File

Path:

```text
apps/web/public/data/manifest.json
```

Contains:

- supported dimensions (`modes`, `regions`, `tiers`, `windows`, `lanes`)
- top-level manifest `meta.generated_at_utc`
- dataset entries with:
  - `mode`
  - `path`
  - `region`
  - `tier`
  - `window`
  - `generated_at_utc`
  - `status`
  - `is_partial`
  - `failed_lanes`
  - `warnings`
  - `champion_count` across all Solo rows or current Teamplay rows
  - `sha256` of the complete dataset for new generations

## Teamplay Recommended Bans

Teamplay datasets under `data/teamplay/{region}/{tier}/{window}.json` use
`teamplay_ban_score_method: "teamplay_deny_v1"` and this exact
`teamplay_ban_score_formula`:

```text
0.70*normalized_role_adjusted_ban_rate + 0.20*normalized_role_pick_rate + 0.10*solo_strength_score
```

The builder uses its existing lane-normalized professional inputs and Solo strength.
Ban evidence receives role-specific credit through the existing role pick share.
Only the existing eligible Teamplay pool participates; zero pro bans do not exclude
an otherwise eligible champion.

Ban ranks cover the full eligible lane, ordered by rounded ban score descending,
role-adjusted ban rate descending, pro role pick rate descending, Solo strength
descending, Teamplay pick rank ascending, then champion name ascending.
The stored lane array and `teamplay_rank` retain their existing pick order.
The pick formulas remain `0.75*normalized_role_pick_rate + 0.25*normalized_role_adjusted_ban_rate`
for `pro_score` and `0.90*pro_score + 0.10*solo_strength_score` for `flex_clash_score`.

Results show the first three ban ranks (or fewer for smaller pools), independent of
Difficulty and Sort. Lane, mode, region, tier, and window select the source pool.
Teamplay Ban priority sorting and More details use the generated rank; the raw
score is internal. Older datasets without ban ranks show no recommendations until
rebuilt, and missing ranks sort last. Solo retains its positive-PBI recommendations
and existing comparator; Teamplay denial scoring, eligibility, and tie breakers
never read PBI.
