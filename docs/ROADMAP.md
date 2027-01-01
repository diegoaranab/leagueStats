# Roadmap

## Currently implemented

- Angular static-first frontend with onboarding, results, and URL context state
- Exact Iron through Master rank contexts
- NA / LAN / LAS regions
- `current` / `7d` / `14d` windows
- Five lanes: top, jungle, middle, bottom, support
- Validated [per-lane Solo recovery](SOLO_RECOVERY.md) with source diagnostics and original dates
- Independent Solo publication with [explicit Teamplay availability](DATA_SCHEMA.md#teamplay-availability)
- Flex / Clash mode using Oracle's Elixir professional evidence and Solo strength
- Teamplay v3 ranking with role-specific pick and ban evidence
- Solo Recommended Bans based on positive PBI
- Teamplay Recommended Bans with separate denial ranking
- Difficulty v2 daily history and smoothing isolated by ranked season
- Responsive/mobile lane selector
- Scheduled production generation and GitHub Pages deployment at 00:23 and 12:23 UTC
- PR validation CI with offline Python tests, compile validation, and Angular production build

## Phase 4 published

- [PR #63](https://github.com/diegoaranab/leagueStats/pull/63) delivered
  [Teamplay recovery](TEAMPLAY_RECOVERY.md) and the missing-role Draft fix.
  Accepted HEAD `f38383280f6a78d436a1fc81785e2dbbe8074a47` merged as
  `9e240e3c32e87a84b761a56de02ee7e66eeeb41b` and reached
  [Pages run 52957978000](https://github.com/diegoaranab/leagueStats/actions/runs/52957978000).

## Phase 5 candidate · visual acceptance pending

- [Results evidence](RESULTS_EVIDENCE.md) identifies original clocks and
  seasons, competitive coverage and daily Difficulty history for the selected role.
- Ranked and Oracle remain on 2026. Activation requires a separate decision.

## Near-term technical priorities

- Review dependency/security advisories in a separate maintenance pass
- Continue data-quality monitoring across supported contexts
- Monitor Difficulty-history behavior as more daily samples accumulate
- Monitor Oracle source freshness and fallback resilience
- Improve test coverage where it adds meaningful regression protection

## Future product candidates

These are candidates for evaluation, not commitments:

- Matchup-context panels
- Patch-history comparisons
- More regions
- i18n / ES-EN
- Richer advanced filtering, such as ban-rate thresholds and minimum games

See [Architecture](ARCHITECTURE.md) for current data flows and operational behavior.
