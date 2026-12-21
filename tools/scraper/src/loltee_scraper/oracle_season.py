"""Reviewed Oracle sources. A calendar rollover never selects a new file."""

from dataclasses import dataclass
import re


DRIVE_FILES = {
    2026: "1hnpbrUpBMS1TZI7IovfpKeZfWJH1Aptm",
}


@dataclass(frozen=True)
class OracleSeason:
    year: int
    file_id: str

    def workflow_env(self) -> dict[str, str]:
        return {
            "ORACLE_YEAR": str(self.year),
            "ORACLE_FILE_ID": self.file_id,
            "ORACLE_CSV_PATH": (
                f"tools/scraper/data/raw/oracles_elixir/{self.year}/"
                f"{self.year}_LoL_esports_match_data_from_OraclesElixir.csv"
            ),
            "ORACLE_CACHE_FILE": f"{self.year}.csv",
            "ORACLE_CACHE_PREFIX": f"oracle-production-{self.year}-",
        }


def resolve_season(year: int) -> OracleSeason:
    if not isinstance(year, int) or not 1000 <= year <= 9999 or year not in DRIVE_FILES:
        raise ValueError("Missing or invalid Oracle season")
    file_id = DRIVE_FILES[year]
    if not isinstance(file_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
        raise ValueError(f"Invalid Oracle Drive ID for {year}")
    if list(DRIVE_FILES.values()).count(file_id) != 1:
        raise ValueError("Oracle seasons must use distinct Drive IDs")
    return OracleSeason(year, file_id)


ACTIVE_SEASON = resolve_season(2026)


if __name__ == "__main__":
    for key, value in ACTIVE_SEASON.workflow_env().items():
        print(f"{key}={value}")
