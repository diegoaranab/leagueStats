"""Record eligibility shared by Oracle file validation and both Teamplay passes."""

from datetime import datetime, timezone


REQUIRED_COLUMNS = frozenset(
    {
        "gameid",
        "datacompleteness",
        "league",
        "year",
        "date",
        "patch",
        "participantid",
        "side",
        "position",
        "champion",
        "result",
        "ban1",
        "ban2",
        "ban3",
        "ban4",
        "ban5",
    }
)
VALID_POSITIONS = frozenset({"top", "jng", "mid", "bot", "sup", "team"})
PLAYER_POSITIONS = VALID_POSITIONS - {"team"}


def parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def classify_row(
    row: dict, *, expected_year: int, not_after: datetime, legacy_fixture: bool = False,
) -> tuple[str | None, datetime | None]:
    """Return the first rejection reason and parsed UTC match time, when present."""
    match_at = None
    if not legacy_fixture:
        try:
            year = int((row.get("year") or "").strip())
            match_at = parse_utc(row.get("date") or "")
        except (TypeError, ValueError, OverflowError):
            return "invalid_year_or_date", None
        # The downloader rejects the entire file for a future timestamp.
        if match_at > not_after:
            return "future_match", match_at
        if year != expected_year or match_at.year != expected_year:
            return "season_mismatch", match_at

    for field in ("gameid", "league", "patch"):
        if not (row.get(field) or "").strip():
            return field, match_at
    if (row.get("side") or "").strip().lower() not in {"blue", "red"}:
        return "side", match_at
    position = (row.get("position") or "").strip().lower()
    if position not in VALID_POSITIONS:
        return "position", match_at
    if position in PLAYER_POSITIONS:
        # Participant identifiers are opaque. The download contract requires a nonblank value.
        for field in ("participantid", "champion"):
            if not (row.get(field) or "").strip():
                return field, match_at
        if (row.get("result") or "").strip() not in {"0", "1"}:
            return "result", match_at
    return None, match_at
