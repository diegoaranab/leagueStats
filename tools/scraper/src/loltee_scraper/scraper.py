from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional
from urllib.parse import urlencode

from playwright.sync_api import BrowserContext
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from .config import DEFAULT_LANES, SUPPORTED_WINDOWS, WINDOW_PATCH_QUERY_VALUES, normalize_lanes
from .data_io import count_champions, read_json, write_json
from .source_evidence import Acquisition, ROW, inspect_lane
from .solo_snapshot import (
    ALLOWED_TIERS, DIFFICULTY_COLORS, DIFFICULTY_METHOD, DIFFICULTY_ORDER,
    INSUFFICIENT, MIN_PICK_RATE, OUTLIER_METHOD, RANK_MODE, matches_context, resolve_lanes,
)
from .difficulty_scoring import (
    HALF_LIFE_DAYS,
    MIN_HISTORY_SAMPLES,
    RETENTION_DAYS,
    compute_difficulty_score,
)
from .ranked_season import ACTIVE_SEASON, RankedSeason

BASE_URL = "https://lolalytics.com/lol/tierlist/"
LANE_RETRY_BACKOFF_SECONDS = (0, 2, 5)


@dataclass(slots=True)
class ScrapeConfig:
    region: str = "na"
    tier: str = "diamond"
    window: str = "7d"
    lanes: List[str] = field(default_factory=lambda: DEFAULT_LANES.copy())
    output_path: Optional[Path] = None
    previous_path: Optional[Path] = None

    @property
    def context(self) -> tuple[str, str, str]:
        return self.region, self.tier, self.window

    def validated(self) -> "ScrapeConfig":
        return ScrapeConfig(
            region=self.region,
            tier=self.tier,
            window=self.window,
            lanes=normalize_lanes(self.lanes),
            output_path=self.output_path,
            previous_path=self.previous_path,
        )


def safe_round(value: Any, digits: int = 2) -> Optional[float]:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return round(number, digits)


def build_dataset_meta(
    *,
    config: ScrapeConfig,
    generated_at_utc: str,
    failed_lanes: List[str],
    warnings: List[str],
) -> Dict[str, Any]:
    return {
        "source": "LoLalytics",
        "ranked_season": ACTIVE_SEASON.year,
        "difficulty_observation": {
            "source": "fresh" if config.window in ACTIVE_SEASON.eligible_windows else "transition",
            "date": generated_at_utc[:10],
            "batch": os.environ.get("DIFFICULTY_OBSERVATION_BATCH"),
        },
        "region": config.region,
        "tier": config.tier,
        "window": config.window,
        "min_pick_rate": MIN_PICK_RATE,
        "allowed_tiers": sorted(ALLOWED_TIERS),
        "generated_at_utc": generated_at_utc,
        "is_partial": bool(failed_lanes),
        "failed_lanes": failed_lanes,
        "warnings": warnings,
    }


def build_tierlist_url(*, lane: str, tier: str, region: str, window: str) -> str:
    patch = WINDOW_PATCH_QUERY_VALUES[window]
    params = {
        "lane": lane,
        "tier": tier,
        "region": region,
    }
    if patch is not None:
        params["patch"] = patch
    return f"{BASE_URL}?{urlencode(params)}"


def build_lane_url(lane: str, config: ScrapeConfig) -> str:
    return build_tierlist_url(
        lane=lane,
        tier=config.tier,
        region=config.region,
        window=config.window,
    )


def build_window_url_smoke_samples(
    lane: str = "middle",
    tier: str = "diamond",
    region: str = "na",
) -> Dict[str, str]:
    return {
        window: build_tierlist_url(lane=lane, tier=tier, region=region, window=window)
        for window in SUPPORTED_WINDOWS
    }


def validate_window_url_builder() -> None:
    expected = {
        "current": "https://lolalytics.com/lol/tierlist/?lane=middle&tier=diamond&region=na",
        "7d": "https://lolalytics.com/lol/tierlist/?lane=middle&tier=diamond&region=na&patch=7",
        "14d": "https://lolalytics.com/lol/tierlist/?lane=middle&tier=diamond&region=na&patch=14",
    }
    actual = build_window_url_smoke_samples()
    if actual != expected:
        raise AssertionError(f"Unexpected tierlist URL mapping: {actual}")


def scroll_until_stable(
    page, step_px: int = 700, wait_ms: int = 700, max_rounds: int = 200, stable_rounds: int = 5,
) -> bool:
    """Wait for both the document and the lazy-loaded rows to settle."""
    previous = None
    nudges = stable = 0
    for _ in range(max_rounds):
        count, pending, height, bottom = page.evaluate(
            """selector => {
              const rows = document.querySelectorAll(selector);
              const loading = document.querySelectorAll(selector + '.animate-pulse');
              const height = document.body.scrollHeight;
              const bottom = window.scrollY + window.innerHeight >= height - 4;
              return [rows.length, loading.length, height, bottom];
            }""", ROW
        )
        current = count, pending, height
        stable = stable + 1 if bottom and current == previous else 0
        if stable >= stable_rounds:
            return not pending
        previous = current
        # Some tables fill another batch only on a new scroll event. Once at
        # the bottom, scrolling down alone cannot trigger that event.
        if bottom and pending and nudges < stable_rounds:
            page.evaluate(f"window.scrollBy(0, -{step_px})")
            nudges += 1
        else:
            page.evaluate(f"window.scrollBy(0, {step_px})")
        page.wait_for_timeout(wait_ms)
    return False


def scrape_lane(page, lane: str, config: ScrapeConfig) -> Acquisition:
    url = build_lane_url(lane, config)
    print(f"[INFO] Scraping {lane}: {url}")
    response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
    if not response or not response.ok:
        return Acquisition("access")
    if not matches_context(page.url, config.context, lane):
        return Acquisition("context")
    try:
        page.wait_for_function(
            """() => document.querySelector('a[href^="/lol/"][href*="/build/"]')
                || document.querySelector('main [role="alert"], main [role="status"]')""",
            timeout=20000,
        )
    except PlaywrightTimeoutError:
        result = inspect_lane(page.content(), config, lane)
        return result if result.reason in ("structure", "columns", "empty_extraction") else Acquisition("timeout")
    page.wait_for_timeout(1200)
    settled = scroll_until_stable(page)
    if not matches_context(page.url, config.context, lane):
        return Acquisition("context")
    result = inspect_lane(page.content(), config, lane)
    if not settled:
        result.reason = "incomplete_load"
    return result


def scrape_lane_with_retry(
    context: BrowserContext, lane: str, config: ScrapeConfig, max_attempts: int = 3,
) -> tuple[Acquisition, list[str]]:
    attempts = min(max_attempts, len(LANE_RETRY_BACKOFF_SECONDS))
    warnings = []
    for attempt, delay in enumerate(LANE_RETRY_BACKOFF_SECONDS[:attempts], 1):
        if delay:
            time.sleep(delay)
        page = None
        try:
            page = context.new_page()
            result = scrape_lane(page, lane, config)
        except PlaywrightTimeoutError:
            result = Acquisition("timeout")
        except PlaywrightError as exc:
            print(f"[WARN] {lane} navigation failed: {exc}")
            result = Acquisition("navigation")
        finally:
            if page is not None and not page.is_closed():
                page.close()
        print(f"[INFO] {lane} attempt {attempt}/{attempts}: {result.reason or 'fresh'} {result.diagnostics()}")
        if result.reason is None or result.reason in INSUFFICIENT:
            if attempt > 1:
                warnings.append(f"Lane {lane} loaded on retry attempt {attempt}/{attempts}.")
            return result, warnings
    return result, [f"Lane {lane} failed after {attempts} attempts ({result.reason})."]


def scrape_all_lanes(config: ScrapeConfig, headless: bool = True) -> Dict[str, Any]:
    config = config.validated()
    data: Dict[str, List[Dict[str, Any]]] = {}
    failed_lanes: List[str] = []
    warnings: List[str] = []

    attempts = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context(
            viewport={"width": 1600, "height": 2200},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/122.0.0.0 Safari/537.36"
            ),
            locale="en-US",
        )

        for lane in config.lanes:
            try:
                result, lane_warnings = scrape_lane_with_retry(context, lane, config)
            except Exception as exc:
                print(f"[ERROR] Unexpected extraction failure for {lane}: {exc}")
                result, lane_warnings = Acquisition("extraction"), [f"Lane {lane} extraction failed."]
            attempts[lane] = {
                "reason": result.reason, "diagnostics": result.diagnostics(),
                "acquired_at_utc": datetime.now(timezone.utc).isoformat(),
                "warnings": lane_warnings,
            }
            warnings.extend(lane_warnings)
            data[lane] = [] if result.reason else result.rows
            if result.reason:
                failed_lanes.append(lane)

        warnings = list(dict.fromkeys(warnings))

        context.close()
        browser.close()

    generated_at_utc = datetime.now(timezone.utc).isoformat()
    return {
        "meta": build_dataset_meta(
            config=config,
            generated_at_utc=generated_at_utc,
            failed_lanes=failed_lanes,
            warnings=warnings,
        ),
        "data": data,
        "attempts": attempts,
    }


def add_filtered_ranks(champions: List[Dict[str, Any]]) -> None:
    for idx, champion in enumerate(champions, start=1):
        champion["filtered_rank"] = idx


def compute_mastery_fields(champion: Dict[str, Any]) -> None:
    champion["best_win_est"] = None
    champion["mastery_gap_raw"] = None
    champion["mastery_gap_pct"] = None

    win_rate = champion.get("win_rate")
    delta = champion.get("delta")
    if win_rate is None or delta is None:
        return

    try:
        win_rate_value = float(win_rate)
        delta_value = float(delta)
    except (TypeError, ValueError):
        return

    best_win_est = safe_round(win_rate_value + delta_value)
    mastery_gap_raw = safe_round(max(delta_value, 0.0))

    champion["best_win_est"] = best_win_est
    champion["mastery_gap_raw"] = mastery_gap_raw

    if best_win_est is None or mastery_gap_raw is None or best_win_est <= 0:
        return

    champion["mastery_gap_pct"] = safe_round((mastery_gap_raw / best_win_est) * 100)


def assign_lane_difficulty(champions: List[Dict[str, Any]]) -> None:
    for champion in champions:
        champion["difficulty"] = None
        champion["difficulty_color"] = None
        champion["difficulty_order"] = None

    eligible = [
        champion
        for champion in champions
        if isinstance(champion.get("difficulty_score"), (int, float))
    ]
    if not eligible:
        return

    eligible.sort(
        key=lambda c: (
            c["difficulty_score"],
            c.get("rank") is None,
            c.get("rank") if c.get("rank") is not None else float("inf"),
            c.get("name", ""),
        )
    )

    total = len(eligible)
    easy_cut = (total + 2) // 3
    medium_cut = (2 * total + 2) // 3

    for idx, champion in enumerate(eligible):
        if idx < easy_cut:
            difficulty = "easy"
        elif idx < medium_cut:
            difficulty = "medium"
        else:
            difficulty = "hard"

        champion["difficulty"] = difficulty
        champion["difficulty_color"] = DIFFICULTY_COLORS[difficulty]
        champion["difficulty_order"] = DIFFICULTY_ORDER[difficulty]


def _result_observation_date(result: Mapping[str, Any]) -> date:
    meta = result.get("meta")
    if isinstance(meta, Mapping):
        evidence = meta.get("difficulty_observation")
        if isinstance(evidence, Mapping):
            return date.fromisoformat(evidence["date"])
        generated_at = meta.get("generated_at_utc")
        if isinstance(generated_at, str):
            try:
                return datetime.fromisoformat(generated_at.replace("Z", "+00:00")).astimezone(
                    timezone.utc
                ).date()
            except ValueError:
                pass
    return datetime.now(timezone.utc).date()


def add_difficulty_scores(
    champions: List[Dict[str, Any]],
    *,
    difficulty_history: Mapping[str, Any] | None,
    region: str,
    tier: str,
    window: str,
    lane: str,
    observation_date: date,
    season: RankedSeason = ACTIVE_SEASON,
) -> None:
    for champion in champions:
        champion["difficulty_score"] = None
        champion["difficulty_history_samples"] = 0
        champion["difficulty_history_applied"] = False

        current_value = champion.get("mastery_gap_pct")
        champion_name = champion.get("name")
        if not isinstance(current_value, (int, float)) or not isinstance(champion_name, str):
            continue

        score = compute_difficulty_score(
            difficulty_history,
            season=season,
            region=region,
            tier=tier,
            window=window,
            lane=lane,
            champion=champion_name,
            current_observation_date=observation_date,
            current_value=float(current_value),
        )
        champion["difficulty_score"] = score.value
        champion["difficulty_history_samples"] = score.sample_count
        champion["difficulty_history_applied"] = score.history_applied


def post_process_data(
    result: Dict[str, Any],
    *,
    difficulty_history: Mapping[str, Any] | None = None,
    observation_date: date | None = None,
    season: RankedSeason = ACTIVE_SEASON,
) -> Dict[str, Any]:
    data = result.get("data", {})
    meta = result.get("meta")
    if isinstance(meta, dict) and meta.get("ranked_season", season.year) != season.year:
        raise ValueError("Cannot rescore a different ranked season")
    if isinstance(meta, dict) and "lane_states" in meta:
        raise ValueError("Cannot rescore resolved recommendations")
    scoring_date = observation_date or _result_observation_date(result)
    region = str(meta.get("region", "")) if isinstance(meta, dict) else ""
    tier = str(meta.get("tier", "")) if isinstance(meta, dict) else ""
    window = str(meta.get("window", "")) if isinstance(meta, dict) else ""

    if isinstance(data, dict):
        for lane, champions in data.items():
            if not isinstance(champions, list):
                continue
            attempt = result.get("attempts", {}).get(lane)
            lane_date = date.fromisoformat(attempt["acquired_at_utc"][:10]) if attempt else scoring_date
            add_filtered_ranks(champions)
            for champion in champions:
                if isinstance(champion, dict):
                    compute_mastery_fields(champion)
            add_difficulty_scores(
                champions,
                difficulty_history=difficulty_history,
                region=region,
                tier=tier,
                window=window,
                lane=str(lane),
                observation_date=lane_date,
                season=season,
            )
            assign_lane_difficulty(champions)

    if isinstance(meta, dict):
        scored_champions = [
            champion
            for champions in data.values()
            if isinstance(champions, list)
            for champion in champions
            if isinstance(champion, dict)
            and isinstance(champion.get("difficulty_score"), (int, float))
        ] if isinstance(data, dict) else []
        meta["difficulty_method"] = DIFFICULTY_METHOD
        meta["difficulty_history_retention_days"] = RETENTION_DAYS
        meta["difficulty_history_min_samples"] = MIN_HISTORY_SAMPLES
        meta["difficulty_history_half_life_days"] = HALF_LIFE_DAYS
        meta["difficulty_history_outlier_method"] = OUTLIER_METHOD
        meta["difficulty_history_smoothed_count"] = sum(
            champion["difficulty_history_applied"] for champion in scored_champions
        )
        meta["difficulty_history_fallback_count"] = sum(
            not champion["difficulty_history_applied"] for champion in scored_champions
        )
        meta["rank_mode"] = RANK_MODE
        meta["difficulty_colors"] = DIFFICULTY_COLORS

    return result


def default_output_path(config: ScrapeConfig) -> Path:
    return Path("apps/web/public/data") / config.region / config.tier / f"{config.window}.json"


def scrape_to_file(
    config: ScrapeConfig,
    headless: bool = True,
    *,
    difficulty_history: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    config = config.validated()
    output = config.output_path or default_output_path(config)

    previous = read_json(config.previous_path) if config.previous_path else None
    result = scrape_all_lanes(config=config, headless=headless)
    post_process_data(result, difficulty_history=difficulty_history)
    resolve_lanes(result, result.pop("attempts"), previous)
    write_json(output, result)

    total = count_champions(result.get("data", {}))
    print(f"[DONE] Wrote {total} champions to {output}")
    return result
