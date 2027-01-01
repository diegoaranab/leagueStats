# Results evidence by role

The route fixes mode, region, exact tier, window and role. The client checks
the response, runs `checkRecovery` on Teamplay and resolves `presentation`
before any counts, sorting, Difficulty filters, bans or Easy assignment.
[roleEvidence](../apps/web/src/app/core/utils/role-evidence.ts) uses that same
role and `recovery.display[lane]`. Index zero selects the first stored pair.
Changing a filter leaves the source in place. Changing dataset cancels both
requests and invalidates their callbacks.

| What the player sees | Authoritative field | Scope and fallback |
| --- | --- | --- |
| Solo season, date and batch | `meta.lane_states[lane].evidence` → `ranked_season`, `acquired_at_utc`, `difficulty_observation.batch` | Original role, including historical bans. Without evidence, show the attempt and reason. A legacy file timestamp alone cannot establish a role acquisition. |
| Latest update | Attempt `meta.generated_at_utc`, `lane_states[lane].reason`, `availability.reason` or `empty_lanes[lane]` | Describes file generation and the current failure or scarcity. Publication and page load times cannot renew the source. |
| Transition | Original role observation `source` or validated Teamplay input | `transition` excludes a window from accumulation. Earlier games are possible. The flag alone cannot establish whether seasons overlap. A file-level `mixed` leaves the individual role unresolved until its input is known. A historical current window refers to its original patch. |
| Teamplay seasons and ranking date | Selected team `ranked_season`, `oracle_season`, `generated_at_utc` | Both seasons must agree for a ranking. Incompatible active selectors prevent a new blend and can coexist with a compatible older pair. |
| Ladder clock in Teamplay | Selected `solo_inputs[lane]` or paired Solo lane evidence | Live v1 without inline data can load its matching local Solo file once on disclosure. Region, tier, window, batch, ranked season, fresh role and chronology must match. Otherwise its acquisition is unavailable. Recovery always uses only the stored pair. |
| Professional sample | Selected team `total_games_filtered`, `patches_used`, `professional_sample` | Games in the competitive calculation across champions. One or two patches limit scope. Incomplete records can still contribute. Legacy reports preserve the original limitation warning. |
| Oracle provenance | `oracle_source`, `oracle_downloaded_at`, `oracle_selected_at`, `oracle_last_match_at`, `leagues_used` | Direct or verified cache, original retrieval, selection, newest valid file record and configured leagues. Only the separate sample establishes actual contributors. |
| Difficulty explanation | Selected champion `difficulty_score`, `difficulty_history_samples`, `difficulty_history_applied`, source `difficulty_history_min_samples` | Counts distinct UTC dates in this ranked season. Six uses the day's measurement, seven enables smoothing under the current contract. Missing scores and missing history metadata have separate explanations. |
| Draft availability | All five unfiltered presented pools and their origin indices | Missing lane takes priority over mixed batches. A coherent set enters the existing Easy assignment. Bans stay scoped to the full role while a Difficulty filter is active. |

The file-level Solo threshold is common to all roles under the current v2
contract. A historical Teamplay pair carries its own original Solo configuration.
There is no calendar inference, history download, inferred reset, or synthetic
observation. Details retain the recorded UTC precision. The request status
region announces changed results without taking keyboard focus.

## Offline checks

From the repository root with the scraper installed, build the Pages base,
create the route entries and use a Python environment with Playwright and
Chromium. The browser fixtures run against the build with local HTTP servers.

```sh
(cd apps/web && node --experimental-strip-types --test tests/role-evidence.test.mjs)
python apps/web/tests/season_evidence_browser.py
python apps/web/tests/teamplay_recovery_browser.py --native-zoom
python apps/web/tests/teamplay_availability_browser.py --native-zoom
python apps/web/tests/prototype_a_fidelity_browser.py --native-zoom
```

See [validation and rollback](TEAMPLAY_RECOVERY.md#verification-and-rollback).
