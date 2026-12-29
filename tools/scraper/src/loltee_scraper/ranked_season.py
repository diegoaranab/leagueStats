"""Reviewed ranked seasons for Solo Difficulty, independent of Oracle and the clock."""

from dataclasses import dataclass
from typing import Any, Mapping

from .config import SUPPORTED_WINDOWS


LEGACY_YEAR = 2026
LEGACY_SCHEMA_VERSION = 1
SCHEMA_VERSION = 2


@dataclass(frozen=True)
class RankedSeason:
    year: int
    # Opt in only windows known to represent this ranked season.
    eligible_windows: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.year) is not int or not LEGACY_YEAR <= self.year <= 9999:
            raise ValueError("Invalid ranked season")
        windows = self.eligible_windows
        if (
            not isinstance(windows, tuple)
            or any(window not in SUPPORTED_WINDOWS for window in windows)
            or len(set(windows)) != len(windows)
        ):
            raise ValueError("Invalid or duplicate ranked season windows")

    @property
    def filename(self) -> str:
        if self.year == LEGACY_YEAR:
            return "difficulty-history.json"
        return f"difficulty-history-{self.year}.json"


REVIEWED_SEASONS = (
    RankedSeason(LEGACY_YEAR, tuple(SUPPORTED_WINDOWS)),
)


def resolve_season(year: int) -> RankedSeason:
    matches = [season for season in REVIEWED_SEASONS if season.year == year]
    if type(year) is not int or len(matches) != 1:
        raise ValueError("Missing, unreviewed or ambiguous ranked season")
    return matches[0]


ACTIVE_SEASON = resolve_season(LEGACY_YEAR)


def history_year(history: Mapping[str, Any]) -> int:
    """An untagged v1 series is always legacy, even after a cutover."""
    version = history.get("schema_version", LEGACY_SCHEMA_VERSION)
    if type(version) is int:
        if version == LEGACY_SCHEMA_VERSION and "ranked_season" not in history:
            return LEGACY_YEAR
        year = history.get("ranked_season")
        if version == SCHEMA_VERSION and type(year) is int and LEGACY_YEAR < year <= 9999:
            return year
    raise ValueError("Invalid history schema or ranked season")


if __name__ == "__main__":
    print(ACTIVE_SEASON.filename)
