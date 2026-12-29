from __future__ import annotations

import argparse
import json
import math
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Iterable, Mapping, Sequence

from .solo_snapshot import validate_solo
from .ranked_season import (
    ACTIVE_SEASON,
    LEGACY_SCHEMA_VERSION,
    LEGACY_YEAR,
    SCHEMA_VERSION,
    RankedSeason,
    history_year,
)


DEFAULT_RETENTION_DAYS = 30


class HistoryValidationError(ValueError):
    """Raised when persisted history or Solo input has an unsafe shape."""


def _is_number(value: object) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _parse_date(value: object, *, field: str) -> date:
    if not isinstance(value, str):
        raise HistoryValidationError(f"{field} must be a YYYY-MM-DD string")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise HistoryValidationError(f"{field} must be a valid YYYY-MM-DD date") from exc
    if parsed.isoformat() != value:
        raise HistoryValidationError(f"{field} must use canonical YYYY-MM-DD format")
    return parsed


def _validate_optional_number(value: object, *, field: str) -> None:
    if value is not None and not _is_number(value):
        raise HistoryValidationError(f"{field} must be a finite number or null")


def new_history(
    retention_days: int = DEFAULT_RETENTION_DAYS, *, season: RankedSeason = ACTIVE_SEASON
) -> dict[str, Any]:
    if (
        isinstance(retention_days, bool)
        or not isinstance(retention_days, int)
        or retention_days < 1
    ):
        raise HistoryValidationError("retention_days must be a positive integer")
    legacy = season.year == LEGACY_YEAR
    return {
        "schema_version": LEGACY_SCHEMA_VERSION if legacy else SCHEMA_VERSION,
        **({} if legacy else {"ranked_season": season.year}),
        "retention_days": retention_days,
        "updated_at_utc": None,
        "series": {},
    }


def validate_history(history: object) -> dict[str, Any]:
    if not isinstance(history, dict):
        raise HistoryValidationError("history must be a JSON object")
    required_top_level = {"schema_version", "retention_days", "updated_at_utc", "series"}
    try:
        year = history_year(history)
    except ValueError as exc:
        raise HistoryValidationError("unsupported history schema_version or ranked season") from exc
    if year != LEGACY_YEAR:
        required_top_level.add("ranked_season")
    if set(history) != required_top_level:
        raise HistoryValidationError(
            f"history must contain exactly {sorted(required_top_level)}"
        )
    retention_days = history.get("retention_days")
    if (
        isinstance(retention_days, bool)
        or not isinstance(retention_days, int)
        or retention_days < 1
    ):
        raise HistoryValidationError("retention_days must be a positive integer")

    updated_at = history.get("updated_at_utc")
    if updated_at is not None:
        if not isinstance(updated_at, str):
            raise HistoryValidationError("updated_at_utc must be an ISO timestamp or null")
        try:
            parsed_updated_at = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HistoryValidationError("updated_at_utc must be an ISO timestamp or null") from exc
        if parsed_updated_at.tzinfo is None or parsed_updated_at.utcoffset() != timedelta(0):
            raise HistoryValidationError("updated_at_utc must include a UTC offset")

    series = history.get("series")
    if not isinstance(series, dict):
        raise HistoryValidationError("series must be a JSON object")

    for key, observations in series.items():
        key_parts = key.split("|") if isinstance(key, str) else []
        if len(key_parts) != 5 or not all(key_parts):
            raise HistoryValidationError(f"invalid series key: {key!r}")
        if not isinstance(observations, list):
            raise HistoryValidationError(f"series {key!r} must contain a list")
        for index, observation in enumerate(observations):
            prefix = f"series {key!r} observation {index}"
            if not isinstance(observation, dict):
                raise HistoryValidationError(f"{prefix} must be an object")
            required = {"date", "delta", "win_rate", "mastery_gap_pct"}
            if set(observation) != required:
                raise HistoryValidationError(f"{prefix} must contain exactly {sorted(required)}")
            _parse_date(observation["date"], field=f"{prefix}.date")
            _validate_optional_number(observation["delta"], field=f"{prefix}.delta")
            _validate_optional_number(observation["win_rate"], field=f"{prefix}.win_rate")
            if not _is_number(observation["mastery_gap_pct"]):
                raise HistoryValidationError(f"{prefix}.mastery_gap_pct must be a finite number")

    return history


def _validate_season(history: Mapping[str, Any], season: RankedSeason) -> None:
    validate_history(history)
    if history_year(history) != season.year:
        raise HistoryValidationError("Unexpected history season")


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise HistoryValidationError("Duplicate JSON field")
    return fields


def load_history(
    path: Path, retention_days: int = DEFAULT_RETENTION_DAYS, *, season: RankedSeason = ACTIVE_SEASON
) -> dict[str, Any]:
    if path.is_symlink():
        raise HistoryValidationError(f"Refusing symlinked history: {path}")
    try:
        history = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
    except FileNotFoundError:
        return new_history(retention_days, season=season)
    except (OSError, json.JSONDecodeError) as exc:
        raise HistoryValidationError(f"could not load history from {path}: {exc}") from exc
    _validate_season(history, season)
    if history["retention_days"] != retention_days:
        raise HistoryValidationError("Unexpected history retention")
    return history


def _observation(
    observation_date: date,
    champion: Mapping[str, Any],
) -> dict[str, Any] | None:
    mastery_gap_pct = champion.get("mastery_gap_pct")
    if mastery_gap_pct is None:
        return None
    _validate_optional_number(mastery_gap_pct, field="champion.mastery_gap_pct")

    delta = champion.get("delta")
    win_rate = champion.get("win_rate")
    _validate_optional_number(delta, field="champion.delta")
    _validate_optional_number(win_rate, field="champion.win_rate")
    return {
        "date": observation_date.isoformat(),
        "delta": delta,
        "win_rate": win_rate,
        "mastery_gap_pct": mastery_gap_pct,
    }


def _eligible(
    meta: Mapping[str, Any],
    season: RankedSeason,
    observation_date: date,
    batch: str | None,
) -> bool:
    # Only the offline legacy API accepts untagged inputs. Production always
    # requires a fresh observation from this particular generation attempt.
    if meta.get("mode", "solo") != "solo":
        raise HistoryValidationError("Expected a Solo dataset")
    if "difficulty_observation" not in meta and "ranked_season" not in meta:
        if batch is not None or season.year != LEGACY_YEAR:
            raise HistoryValidationError("Missing Solo observation provenance")
        generated_at = meta.get("generated_at_utc")
        if generated_at is not None:
            if _source_date(generated_at) != observation_date:
                return False
        return meta["window"] in season.eligible_windows

    evidence = meta.get("difficulty_observation")
    if not isinstance(evidence, dict):
        raise HistoryValidationError("Invalid Solo observation provenance")
    source = evidence.get("source")
    if source in ("historical", "published", "replay", "transition"):
        return False
    if source != "fresh":
        raise HistoryValidationError("Expected fresh Solo observations")
    if type(meta.get("ranked_season")) is not int or meta["ranked_season"] != season.year:
        raise HistoryValidationError("Unexpected Solo ranked season")
    if batch is not None and (not batch or evidence.get("batch") != batch):
        raise HistoryValidationError("Unexpected Solo observation batch")
    if (
        _parse_date(evidence.get("date"), field="observation date") != observation_date
        or _source_date(meta.get("generated_at_utc")) != observation_date
    ):
        raise HistoryValidationError("Solo source date does not match observation date")
    return meta["window"] in season.eligible_windows


def _source_date(value: object) -> date:
    try:
        generated_at = datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise HistoryValidationError("Invalid Solo generated_at_utc") from exc
    if generated_at.utcoffset() != timedelta(0):
        raise HistoryValidationError("Solo generated_at_utc must include a UTC offset")
    return generated_at.date()


def collect_solo_observations(
    data_root: Path,
    *,
    regions: Sequence[str],
    tiers: Sequence[str],
    windows: Sequence[str],
    lanes: Sequence[str],
    observation_date: date,
    season: RankedSeason = ACTIVE_SEASON,
    batch: str | None = None,
    require_lane_states: bool = False,
) -> tuple[list[tuple[str, dict[str, Any]]], set[tuple[str, str, str, str]]]:
    """Only eligible lanes can replace a context, including on same-day retries."""

    datasets: list[tuple[str, str, str, Mapping[str, Any]]] = []
    for region in regions:
        for tier in tiers:
            for window in windows:
                dataset_path = data_root / region / tier / f"{window}.json"
                try:
                    dataset = json.loads(
                        dataset_path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields
                    )
                except (OSError, json.JSONDecodeError) as exc:
                    raise HistoryValidationError(
                        f"could not load Solo dataset {dataset_path}: {exc}"
                    ) from exc
                if not isinstance(dataset, dict):
                    raise HistoryValidationError(f"Solo dataset {dataset_path} must be an object")

                meta = dataset.get("meta")
                data = dataset.get("data")
                if not isinstance(meta, dict) or not isinstance(data, dict):
                    raise HistoryValidationError(
                        f"Solo dataset {dataset_path} is missing meta/data objects"
                    )
                expected_context = {"region": region, "tier": tier, "window": window}
                for field, expected in expected_context.items():
                    if meta.get(field) != expected:
                        raise HistoryValidationError(
                            f"Solo dataset {dataset_path} has {field}={meta.get(field)!r}; "
                            f"expected {expected!r}"
                        )
                if "lane_states" in meta:
                    try:
                        validate_solo(dataset, (region, tier, window), lanes, season=season)
                    except (KeyError, TypeError, ValueError) as exc:
                        raise HistoryValidationError(f"Invalid Solo artifact {dataset_path}: {exc}") from exc
                    attempt = meta["difficulty_observation"]
                    if (batch is None or not batch or attempt["batch"] != batch or
                            attempt["date"] != observation_date.isoformat()):
                        raise HistoryValidationError("Unexpected Solo generation batch or date")
                    eligible = {}
                    for lane, state in meta["lane_states"].items():
                        if state["state"] != "fresh":
                            continue
                        evidence = state["evidence"]
                        if _source_date(evidence["acquired_at_utc"]) != observation_date:
                            raise HistoryValidationError("Solo lane spans UTC dates")
                        if _eligible({**meta, **evidence}, season, observation_date, batch):
                            eligible[lane] = data[lane]
                    datasets.append((region, tier, window, eligible))
                    continue
                if require_lane_states:
                    raise HistoryValidationError("Scheduled artifact is missing lane states")
                if meta.get("is_partial") is not False or meta.get("failed_lanes") != []:
                    raise HistoryValidationError(f"Solo dataset {dataset_path} is partial")
                for lane in lanes:
                    if not isinstance(data.get(lane), list):
                        raise HistoryValidationError(
                            f"Solo dataset {dataset_path} is missing complete lane {lane!r}"
                        )
                if _eligible(meta, season, observation_date, batch):
                    if batch is not None and not any(data[lane] for lane in lanes):
                        raise HistoryValidationError(f"Empty Solo dataset {dataset_path}")
                    datasets.append((region, tier, window, data))

    observations: list[tuple[str, dict[str, Any]]] = []
    for region, tier, window, data in datasets:
        for lane, champions in data.items():
            if lane not in lanes:
                continue
            names: set[str] = set()
            for champion in champions:
                if not isinstance(champion, dict):
                    raise HistoryValidationError(
                        f"Solo context {region}/{tier}/{window}/{lane} contains a "
                        "non-object champion"
                    )
                champion_name = champion.get("name")
                if not isinstance(champion_name, str) or not champion_name.strip():
                    raise HistoryValidationError(
                        f"Solo context {region}/{tier}/{window}/{lane} contains a champion "
                        "without a name"
                    )
                if champion_name in names or champion.get("lane", lane) != lane:
                    raise HistoryValidationError("Duplicate champion or incorrect Solo lane")
                names.add(champion_name)
                observation = _observation(observation_date, champion)
                if observation is None:
                    continue
                key = "|".join((region, tier, window, lane, champion_name))
                observations.append((key, observation))
    contexts = {
        (region, tier, window, lane)
        for region, tier, window, data in datasets
        for lane in lanes if lane in data
    }
    return observations, contexts


def merge_observations(
    history: Mapping[str, Any],
    observations: Iterable[tuple[str, Mapping[str, Any]]],
    *,
    replace_contexts: Iterable[tuple[str, str, str, str]],
    observation_date: date,
    updated_at_utc: datetime | None = None,
    season: RankedSeason = ACTIVE_SEASON,
) -> dict[str, Any]:
    _validate_season(history, season)
    replacement_contexts = set(replace_contexts)
    retention_days = history["retention_days"]
    cutoff = observation_date - timedelta(days=retention_days - 1)
    replacement_date = observation_date.isoformat()

    merged_by_key: dict[str, dict[str, dict[str, Any]]] = {}
    for key, existing_observations in history["series"].items():
        context = tuple(key.split("|")[:4])
        by_date: dict[str, dict[str, Any]] = {}
        for existing in existing_observations:
            existing_date = _parse_date(existing["date"], field=f"series {key!r}.date")
            if existing_date > observation_date:
                raise HistoryValidationError("Stale merge would discard newer observations")
            replaces_existing = (
                context in replacement_contexts and existing["date"] == replacement_date
            )
            if cutoff <= existing_date and not replaces_existing:
                by_date[existing["date"]] = dict(existing)
        if by_date:
            merged_by_key[key] = by_date

    for key, observation in observations:
        validate_history(
            {
                **history,
                "series": {key: [dict(observation)]},
            }
        )
        if observation["date"] != observation_date.isoformat():
            raise HistoryValidationError(
                f"new observation date {observation['date']!r} does not match "
                f"merge date {observation_date.isoformat()!r}"
            )
        merged_by_key.setdefault(key, {})[observation["date"]] = dict(observation)

    normalized_series = {
        key: [by_date[item_date] for item_date in sorted(by_date)]
        for key, by_date in sorted(merged_by_key.items())
        if by_date
    }
    changed = normalized_series != history["series"]
    timestamp = history.get("updated_at_utc")
    if changed:
        timestamp_value = updated_at_utc or datetime.now(timezone.utc)
        if timestamp_value.tzinfo is None:
            raise HistoryValidationError("updated_at_utc must be timezone-aware")
        timestamp = timestamp_value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    result = {
        **history,
        "updated_at_utc": timestamp,
        "series": normalized_series,
    }
    return validate_history(result)


def merge_solo_matrix(
    history: Mapping[str, Any],
    data_root: Path,
    *,
    regions: Sequence[str],
    tiers: Sequence[str],
    windows: Sequence[str],
    lanes: Sequence[str],
    observation_date: date,
    updated_at_utc: datetime | None = None,
    season: RankedSeason = ACTIVE_SEASON,
    batch: str | None = None,
    require_lane_states: bool = False,
) -> dict[str, Any]:
    observations, contexts = collect_solo_observations(
        data_root,
        regions=regions,
        tiers=tiers,
        windows=windows,
        lanes=lanes,
        observation_date=observation_date,
        season=season,
        batch=batch,
        require_lane_states=require_lane_states,
    )
    if not contexts:
        _validate_season(history, season)
        return dict(history)
    if batch is not None and not observations:
        raise HistoryValidationError("No valid observations in eligible Solo datasets")
    return merge_observations(
        history,
        observations,
        replace_contexts=contexts,
        observation_date=observation_date,
        season=season,
        updated_at_utc=updated_at_utc,
    )


def serialize_history(history: Mapping[str, Any]) -> str:
    validate_history(history)
    return json.dumps(history, ensure_ascii=False, indent=2) + "\n"


def write_history(path: Path, history: Mapping[str, Any]) -> None:
    payload = serialize_history(history)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        temporary_path.replace(path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def _utc_date(value: str) -> date:
    return _parse_date(value, field="--date")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Merge a complete Solo matrix into difficulty history."
    )
    parser.add_argument("--history-file", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--regions", nargs="+", required=True)
    parser.add_argument("--tiers", nargs="+", required=True)
    parser.add_argument("--windows", nargs="+", required=True)
    parser.add_argument("--lanes", nargs="+", required=True)
    parser.add_argument("--batch", required=True)
    parser.add_argument("--date", type=_utc_date, default=datetime.now(timezone.utc).date())
    args = parser.parse_args()

    if args.history_file.name != ACTIVE_SEASON.filename or not args.batch:
        parser.error("Expected configured history filename and nonempty generation batch")
    history = load_history(args.history_file)
    merged = merge_solo_matrix(
        history,
        args.data_root,
        regions=args.regions,
        tiers=args.tiers,
        windows=args.windows,
        lanes=args.lanes,
        observation_date=args.date,
        batch=args.batch,
        require_lane_states=True,
    )
    if merged == history:
        print("No eligible changes to difficulty history.")
        return
    write_history(args.history_file, merged)
    observation_count = sum(len(items) for items in merged["series"].values())
    print(
        f"Wrote {len(merged['series'])} difficulty series / {observation_count} observations "
        f"to {args.history_file}"
    )


if __name__ == "__main__":
    main()
