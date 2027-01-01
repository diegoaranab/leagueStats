"""Bounded, non-recursive Teamplay evidence. No scraper dependencies."""

from __future__ import annotations

from datetime import datetime, timezone

from .build_teamplay import (
    STRICT_PRO_EVIDENCE_MODE, TEAMPLAY_BAN_CREDIT_MODE, build_teamplay_champion,
    compute_solo_strength_score,
)
from .config import DEFAULT_LANES as LANES
from .data_io import count_champions
from .oracle_teamplay import OracleChampionStats, OracleRoleStats, normalize_champion_key
from .solo_snapshot import digest, numeric, require, utc, validate_solo
from .teamplay_availability import AVAILABLE, COVERAGE, PROVENANCE, validate_teamplay


def scoring_basis(solo, pro):
    """Keep the two global denominators and rejection counts, never match records."""
    basis = {}
    for lane in LANES:
        rejected = []
        if solo["meta"]["lane_states"][lane]["state"] == "fresh":
            for row in solo["data"][lane]:
                key = normalize_champion_key(row["name"])
                role = pro.role_stats.get((key, lane))
                champion = pro.champion_stats.get(key)
                p = role.pro_pick_count if role else 0
                b = champion.pro_ban_count if champion else 0
                if not p or p + b < 5:
                    rejected.append([p, b])
        basis[lane] = dict(picks=pro.lane_max_role_pick_rate[lane],
                           bans=pro.lane_max_role_adjusted_ban_rate[lane], rejected=rejected)
    return basis


def check_legacy_scores(rows, size, games):
    """Phase 3 omitted maxima. Check feasibility of ONE pair for every row in a role.

    The pick maximum is an integer number of picks. For each possible maximum
    intersect bounds on the reciprocal ban maximum from all three rounded scores.
    Do not substitute the maximum of the filtered Solo pool or publish estimates.
    """
    if not rows:
        return
    for maximum in range(max(r["pro_pick_count"] for r in rows), 2 * games + 1):
        lower, upper = 1., float("inf")
        for row in rows:
            p = row["pro_pick_count"] / maximum
            b = (row["pro_ban_count"] / games) * (row["pro_pick_count"] / row["champion_total_role_picks"])
            s = compute_solo_strength_score(row["filtered_rank"], size)
            if b:
                upper = min(upper, 1 / b)
            for value, base, weight in (
                (row["pro_score"], .75 * p, .25),
                (row["flex_clash_score"], .675 * p + .1 * s, .225),
                (row["teamplay_ban_score"], .2 * p + .1 * s, .7),
            ):
                if b:
                    lower = max(lower, (value - base - .000050000001) / (weight * b))
                    upper = min(upper, (value - base + .000050000001) / (weight * b))
                elif abs(value - base) > .000050000001:
                    upper = 0
            if lower > upper:
                break
        if lower <= upper:
            return
    raise ValueError("Incompatible Phase 3 pick or ban scores")


def check_scores(team, solo, basis):
    meta = team["meta"]
    if meta.get("availability") != AVAILABLE:
        require(basis is None, "Declaration contains scoring inputs")
        return
    provenance = {"professional_sample", "solo_inputs"} if "professional_sample" in meta else set()
    require(set(meta) == (set(solo["meta"]) - {"lane_states"}) | provenance | {
        "mode", "oracle_season", "availability", "empty_lanes", "inclusion_mode",
        "excluded_low_evidence_count", "excluded_zero_pro_count", "score_formula",
        "pro_score_formula", "ban_credit_mode", "teamplay_ban_score_method",
        "teamplay_ban_score_formula", "eligibility_rule", *PROVENANCE, *COVERAGE,
    }, "Unexpected Teamplay metadata")
    require(meta["inclusion_mode"] == STRICT_PRO_EVIDENCE_MODE and
            meta["ban_credit_mode"] == TEAMPLAY_BAN_CREDIT_MODE, "Wrong scoring method")
    for key in ("min_pick_rate", "allowed_tiers", "difficulty_colors", "difficulty_method",
                "difficulty_history_half_life_days", "difficulty_history_retention_days",
                "difficulty_history_min_samples", "difficulty_history_outlier_method"):
        require(meta[key] == solo["meta"][key], "Mismatched Solo configuration")
    games = meta["total_games_filtered"]
    if basis is not None:
        require(set(basis) == set(LANES), "Incomplete scoring inputs")
    zero = smoothed = fallback = 0
    for lane in LANES:
        rows = team["data"][lane]
        pool = [] if lane in meta["failed_lanes"] else solo["data"][lane]
        for item in pool:
            if item["difficulty_score"] is not None:
                smoothed += item["difficulty_history_applied"]
                fallback += not item["difficulty_history_applied"]
        if basis is None:
            for row in rows:
                wins = row["pro_win_rate"]
                p = row["pro_pick_count"]
                require(numeric(wins, high=1) and round(round(p * wins) / p, 4) == wins,
                        "Inconsistent original win rate")
            check_legacy_scores(rows, len(pool), games)
            continue
        scale = basis[lane]
        require(set(scale) == {"picks", "bans", "rejected"} and
                all(numeric(scale[k], high=1) for k in ("picks", "bans")) and
                isinstance(scale["rejected"], list) and len(scale["rejected"]) == len(pool) - len(rows),
                "Invalid lane normalization or exclusion counts")
        for p, b in scale["rejected"]:
            require(numeric(p, high=2 * games, integer=True) and numeric(b, high=games, integer=True)
                    and (not p or p + b < 5), "Eligible champion excluded")
            zero += p + b == 0
        for row in rows:
            p, b, total = row["pro_pick_count"], row["pro_ban_count"], row["champion_total_role_picks"]
            rate, share, ban = p / (2 * games), p / total, b / games
            require(rate <= scale["picks"] and ban * share <= scale["bans"] and
                    numeric(row["pro_win_rate"], high=1), "Impossible professional rates")
            wins = round(row["pro_win_rate"] * p)
            expected = build_teamplay_champion(
                pool[row["filtered_rank"] - 1], lane=lane, lane_count=len(pool),
                role_stats=OracleRoleStats(p, rate, wins, wins / p, p, share, ban * share),
                champion_stats=OracleChampionStats(b, ban, row["pro_flex_roles"], total),
                lane_max_role_pick_rate=scale["picks"], lane_max_role_adjusted_ban_rate=scale["bans"],
            )
            expected.update(teamplay_rank=row["teamplay_rank"], teamplay_ban_rank=row["teamplay_ban_rank"])
            require(digest(expected) == digest(row), "Inconsistent pick or ban formula")
    require((basis is None or zero == meta["excluded_zero_pro_count"])
            and meta["difficulty_history_smoothed_count"] == smoothed
            and meta["difficulty_history_fallback_count"] == fallback, "Inconsistent original pool counts")


def attempt(team):
    return {"meta": team["meta"], "data": team["data"]}


def stamp(team):
    return utc(team["meta"]["generated_at_utc"])


def seal(team, solo, basis):
    # The first two hashes are also the Phase 3 manifest checksums.
    return dict(teamplay_sha256=digest(attempt(team)), solo_sha256=digest(solo), basis_sha256=digest(basis))


def candidates(team, solo):
    """Extract only a validated current pair and its flat, already verified reserves."""
    extension = team.get("recovery", {})
    if team["meta"].get("availability") == AVAILABLE:
        basis = extension.get("basis")
        yield dict(team=attempt(team), solo=solo, basis=basis, origin=seal(team, solo, basis))
    yield from extension.get("sources", [])


def resolve(team, origins):
    """Retain the latest complete origin AND latest individual roles not supplied today."""
    needed = {lane for lane in LANES if not team["data"][lane]}
    sources, display = [], {}
    complete = None
    for source in sorted(origins, key=lambda s: stamp(s["team"]), reverse=True):
        if not needed and (complete is not None or all(team["data"].values())):
            break
        data = source["team"]["data"]
        use_whole = complete is None and all(data.values())
        lanes = [lane for lane in LANES if lane in needed and data[lane]]
        if lanes or use_whole:
            if use_whole:
                complete = len(sources)
            display.update(dict.fromkeys(lanes, len(sources)))
            needed.difference_update(lanes)
            sources.append(source)
    if team["meta"]["availability"] != AVAILABLE and complete is not None:
        display = dict.fromkeys(LANES, complete)
    return {"sources": sources, "display": display}


def summary(team, solo):
    recovery = team["recovery"]
    served = count_champions(team["data"]) + sum(
        len(recovery["sources"][i]["team"]["data"][lane]) for lane, i in recovery["display"].items())
    return dict(version=1, served_count=served, historical_lanes=list(recovery["display"]),
                current=seal(team, solo, recovery["basis"]), origins=[s["origin"] for s in recovery["sources"]])


def validate_snapshot(team, solo, lanes, *, previous=False):
    """Validate current declarations independently, then every retained source, even hidden ones."""
    require(set(team) in ({"meta", "data"}, {"meta", "data", "recovery"}), "Unexpected Teamplay fields")
    validate_teamplay(attempt(team), solo, lanes, previous=previous)
    if "availability" not in team["meta"]:
        require("recovery" not in team, "Legacy data cannot claim recovery")
        return
    require(stamp(team) <= datetime.now(timezone.utc), "Future Teamplay generation")
    if "recovery" not in team:
        check_scores(team, solo, None)
        return
    ext = team["recovery"]
    require(set(ext) == {"version", "basis", "sources", "display"} and type(ext["version"]) is int
            and ext["version"] == 1 and isinstance(ext["sources"], list) and len(ext["sources"]) <= 6
            and isinstance(ext["display"], dict) and set(lanes) == set(LANES), "Invalid recovery contract")
    require((ext["basis"] is not None) == (team["meta"]["availability"] == AVAILABLE),
            "Missing or unexpected current scoring inputs")
    check_scores(team, solo, ext["basis"])
    meta = team["meta"]
    context = tuple(meta[k] for k in ("region", "tier", "window"))
    batches = {meta["difficulty_observation"]["batch"]}
    for source in ext["sources"]:
        require(set(source) == {"team", "solo", "basis", "origin"}, "Unexpected recovery fields")
        original, pool = source["team"], source["solo"]
        old = original["meta"]
        batch = old["difficulty_observation"]["batch"]
        require(set(original) == set(pool) == {"meta", "data"} and old["availability"] == AVAILABLE
                and old["ranked_season"] <= meta["ranked_season"] and stamp(original) < stamp(team)
                and batch and batch not in batches, "Invalid or recursive Teamplay origin")
        batches.add(batch)
        validate_solo(pool, context, lanes, previous=True)
        validate_teamplay(original, pool, lanes, previous=True)
        check_scores(original, pool, source["basis"])
        require(source["origin"] == seal(original, pool, source["basis"]), "Original manifest mismatch")
    require(digest(resolve(team, ext["sources"])) == digest({k: ext[k] for k in ("sources", "display")}),
            "Invalid or redundant historical selection")


def protect(team, solo, old, old_solo):
    """A complete set and each role have independent high-water marks."""
    if "availability" not in old["meta"]:
        return
    new = list(candidates(team, solo))
    prior = list(candidates(old, old_solo))
    if "recovery" in old:
        # A versioned predecessor holds all reserves. Protect their exact bytes
        # even if a replacement fabricates a newer generation and reseals itself.
        known = [s["origin"] for s in prior]
        require(all(s["origin"] in known for s in team.get("recovery", {}).get("sources", [])),
                "Historical origin absent from validated predecessor")
    for source in prior:
        data = source["team"]["data"]
        keys = [lane for lane in LANES if data[lane]]
        if all(data.values()):
            keys.append(None)  # protect this batch as a unit, even across newer partials
        for lane in keys:
            require(any((item["team"]["data"][lane] if lane else all(item["team"]["data"].values()))
                        and (item["origin"] == source["origin"] or stamp(item["team"]) > stamp(source["team"]))
                        for item in new), f"Would lose or regress Teamplay evidence ({lane or 'complete'})")
