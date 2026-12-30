from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import shutil
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Callable, Sequence

from loltee_scraper.oracle_drive_api import DiagnosticError, download_authenticated
from loltee_scraper.oracle_season import ACTIVE_SEASON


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
HTML_MARKERS = (
    b"<!doctype html",
    b"<html",
    b"google drive - quota exceeded",
    b"download quota is exceeded",
    b"too many users have viewed or downloaded",
)


class DownloadState(StrEnum):
    FRESH = "FRESH"
    CACHED = "CACHED"
    STALE = "STALE"
    FAILED = "FAILED"


class DownloadError(RuntimeError):
    pass


class CsvValidationError(DownloadError):
    pass


@dataclass(frozen=True, slots=True)
class ValidationReport:
    sha256: str
    size_bytes: int
    row_count: int
    valid_record_count: int
    game_count: int
    last_match_at: str


@dataclass(frozen=True, slots=True)
class AttemptReport:
    source: str
    attempt: int
    outcome: str
    detail: str


@dataclass(frozen=True, slots=True)
class DownloadResult:
    state: DownloadState
    source: str
    output_path: str
    metadata_path: str
    downloaded_at: str | None
    selected_at: str
    last_match_at: str | None
    download_age_seconds: int | None
    data_age_seconds: int | None
    sha256: str | None
    size_bytes: int | None
    row_count: int | None
    valid_record_count: int | None
    game_count: int | None
    checksum_verified: bool
    content_changed: bool | None
    cache_updated: bool
    attempts: tuple[AttemptReport, ...]

    def to_dict(self) -> dict[str, object]:
        payload = asdict(self)
        payload["state"] = self.state.value
        return payload




def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _isoformat(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _age_seconds(now: datetime, value: datetime) -> int:
    if value > now:
        raise CsvValidationError(
            f"timestamp {_isoformat(value)} is later than selection time {_isoformat(now)}"
        )
    return int((now - value).total_seconds())


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_json_write(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, raw_temp_path = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent,
    )
    temp_path = Path(raw_temp_path)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def _atomic_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, raw_temp_path = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent,
    )
    os.close(descriptor)
    temp_path = Path(raw_temp_path)
    try:
        shutil.copyfile(source, temp_path)
        os.replace(temp_path, destination)
    finally:
        temp_path.unlink(missing_ok=True)


def validate_oracle_csv(
    path: Path,
    *,
    not_after: datetime | None = None,
    expected_year: int = ACTIVE_SEASON.year,
    min_bytes: int = 1_000_000,
    max_bytes: int = 1_000_000_000,
    min_records: int = 12,
    min_valid_ratio: float = 0.95,
) -> ValidationReport:
    not_after = (not_after or _utc_now()).astimezone(timezone.utc)
    try:
        size_bytes = path.stat().st_size
    except FileNotFoundError as error:
        raise CsvValidationError(f"CSV is unavailable: {error}") from error

    if size_bytes > max_bytes:
        raise CsvValidationError(
            f"CSV exceeds the {max_bytes}-byte maximum ({size_bytes} bytes)"
        )

    with path.open("rb") as handle:
        prefix = handle.read(4096).lstrip().lower()
    if b"\x00" in prefix:
        raise CsvValidationError("response contains binary NUL bytes")
    if any(marker in prefix for marker in HTML_MARKERS):
        raise CsvValidationError("response is HTML or a Google Drive quota page, not CSV")
    if size_bytes < min_bytes:
        raise CsvValidationError(
            f"CSV is smaller than the {min_bytes}-byte minimum ({size_bytes} bytes)"
        )

    row_count = 0
    valid_record_count = 0
    games: set[str] = set()
    last_match: datetime | None = None

    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle, strict=True)
            columns = set(reader.fieldnames or ())
            missing = sorted(REQUIRED_COLUMNS - columns)
            if missing:
                raise CsvValidationError(
                    f"CSV is missing required columns: {', '.join(missing)}"
                )

            for row in reader:
                row_count += 1
                position = (row.get("position") or "").strip().lower()
                gameid = (row.get("gameid") or "").strip()
                league = (row.get("league") or "").strip()
                side = (row.get("side") or "").strip().lower()
                patch = (row.get("patch") or "").strip()
                try:
                    row_year = int((row.get("year") or "").strip())
                    match_at = _parse_datetime(row.get("date") or "")
                except (TypeError, ValueError):
                    continue
                if match_at > not_after:
                    raise CsvValidationError(
                        "CSV contains a future match timestamp: "
                        f"{_isoformat(match_at)} > {_isoformat(not_after)}"
                    )

                player_fields_valid = True
                if position in PLAYER_POSITIONS:
                    player_fields_valid = bool(
                        (row.get("participantid") or "").strip()
                        and (row.get("champion") or "").strip()
                        and (row.get("result") or "").strip() in {"0", "1"}
                    )

                if not (
                    gameid
                    and league
                    and side in {"blue", "red"}
                    and patch
                    and position in VALID_POSITIONS
                    and row_year == expected_year
                    and match_at.year == expected_year
                    and player_fields_valid
                ):
                    continue

                valid_record_count += 1
                games.add(gameid)
                if last_match is None or match_at > last_match:
                    last_match = match_at
    except (csv.Error, UnicodeDecodeError) as error:
        raise CsvValidationError(f"response is not a readable CSV: {error}") from error

    if row_count < min_records:
        raise CsvValidationError(
            f"CSV has fewer than {min_records} records ({row_count})"
        )
    required_valid = max(min_records, math.ceil(row_count * min_valid_ratio))
    if valid_record_count < required_valid:
        raise CsvValidationError(
            f"CSV does not contain enough valid {expected_year} Oracle records "
            f"({valid_record_count}/{row_count}; required {required_valid})"
        )
    if not games or last_match is None:
        raise CsvValidationError("CSV has no valid games or match timestamps")

    return ValidationReport(
        sha256=_sha256(path),
        size_bytes=size_bytes,
        row_count=row_count,
        valid_record_count=valid_record_count,
        game_count=len(games),
        last_match_at=_isoformat(last_match),
    )


class OracleDownloader:
    def __init__(
        self,
        *,
        attempts: int = 3,
        backoff_seconds: float = 2.0,
        timeout_seconds: float = 180.0,
        expected_year: int = ACTIVE_SEASON.year,
        min_bytes: int = 1_000_000,
        max_bytes: int = 1_000_000_000,
        min_records: int = 12,
        min_valid_ratio: float = 0.95,
        cache_max_age_hours: float = 168.0,
        sleeper: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        if attempts < 1:
            raise ValueError("attempts must be at least 1")
        self.attempts = attempts
        self.backoff_seconds = backoff_seconds
        self.timeout_seconds = timeout_seconds
        self.expected_year = expected_year
        self.min_bytes = min_bytes
        self.max_bytes = max_bytes
        self.min_records = min_records
        self.min_valid_ratio = min_valid_ratio
        self.cache_max_age_seconds = int(cache_max_age_hours * 3600)
        self.sleeper = sleeper
        self.now = now
    def _validate(self, path: Path, *, not_after: datetime) -> ValidationReport:
        return validate_oracle_csv(
            path,
            not_after=not_after,
            expected_year=self.expected_year,
            min_bytes=self.min_bytes,
            max_bytes=self.max_bytes,
            min_records=self.min_records,
            min_valid_ratio=self.min_valid_ratio,
        )

    def _temporary_path(self, parent: Path, name: str) -> Path:
        parent.mkdir(parents=True, exist_ok=True)
        descriptor, raw_path = tempfile.mkstemp(
            prefix=f".{name}.", suffix=".download", dir=parent,
        )
        os.close(descriptor)
        return Path(raw_path)

    def _try_source(
        self,
        *,
        source: str,
        fetch: Callable[[Path], None],
        temp_parent: Path,
        attempts: list[AttemptReport],
    ) -> tuple[Path, ValidationReport] | None:
        for attempt in range(1, self.attempts + 1):
            temporary = self._temporary_path(temp_parent, source)
            try:
                fetch(temporary)
                report = self._validate(temporary, not_after=self.now().astimezone(timezone.utc))
                attempts.append(AttemptReport(source, attempt, "accepted", "valid CSV"))
                return temporary, report
            except (DiagnosticError, CsvValidationError, TimeoutError, ConnectionError) as error:
                attempts.append(
                    AttemptReport(source, attempt, "rejected",
                                  "invalid_csv" if isinstance(error, CsvValidationError) else "download_failed")
                )
                temporary.unlink(missing_ok=True)
                if attempt < self.attempts:
                    self.sleeper(self.backoff_seconds * (2 ** (attempt - 1)))
        return None

    def _prior_checksum(self, output: Path, cache: Path | None) -> str | None:
        for candidate in (output, cache):
            if candidate is not None and candidate.is_file():
                try:
                    report = self._validate(candidate, not_after=self.now().astimezone(timezone.utc))
                    if candidate == cache:
                        metadata_path = candidate.with_suffix(candidate.suffix + ".metadata.json")
                        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                        if not isinstance(metadata, dict):
                            continue
                        if metadata.get("sha256") != report.sha256:
                            continue
                    return report.sha256
                except (FileNotFoundError, ValueError, CsvValidationError):
                    continue
        return None

    def _base_result(
        self,
        *,
        state: DownloadState,
        source: str,
        output: Path,
        metadata: Path,
        downloaded_at: datetime | None,
        selected_at: datetime,
        report: ValidationReport | None,
        checksum_verified: bool,
        content_changed: bool | None,
        cache_updated: bool,
        attempts: list[AttemptReport],
    ) -> DownloadResult:
        last_match = _parse_datetime(report.last_match_at) if report else None
        data_age = _age_seconds(selected_at, last_match) if last_match else None
        download_age = (
            _age_seconds(selected_at, downloaded_at) if downloaded_at else None
        )
        return DownloadResult(
            state=state,
            source=source,
            output_path=str(output),
            metadata_path=str(metadata),
            downloaded_at=_isoformat(downloaded_at) if downloaded_at else None,
            selected_at=_isoformat(selected_at),
            last_match_at=report.last_match_at if report else None,
            download_age_seconds=download_age,
            data_age_seconds=data_age,
            sha256=report.sha256 if report else None,
            size_bytes=report.size_bytes if report else None,
            row_count=report.row_count if report else None,
            valid_record_count=report.valid_record_count if report else None,
            game_count=report.game_count if report else None,
            checksum_verified=checksum_verified,
            content_changed=content_changed,
            cache_updated=cache_updated,
            attempts=tuple(attempts),
        )

    def _write_result(self, result: DownloadResult, metadata: Path) -> DownloadResult:
        _atomic_json_write(metadata, result.to_dict())
        return result

    def resolve(
        self,
        *,
        file_id: str,
        output_path: Path,
        metadata_path: Path,
        cache_path: Path | None = None,
    ) -> DownloadResult:
        selected_at = self.now().astimezone(timezone.utc)
        attempts: list[AttemptReport] = []
        output_path.parent.mkdir(parents=True, exist_ok=True)
        prior_checksum = self._prior_checksum(output_path, cache_path)

        fresh_sources = (("google-drive-api-oauth", lambda path: download_authenticated(
            file_id, path, timeout=self.timeout_seconds, max_bytes=self.max_bytes,
        )),)

        for source, fetch in fresh_sources:
            accepted = self._try_source(
                source=source,
                fetch=fetch,
                temp_parent=output_path.parent,
                attempts=attempts,
            )
            if accepted is None:
                continue
            temporary, report = accepted
            selected_at = self.now().astimezone(timezone.utc)
            try:
                os.replace(temporary, output_path)
            finally:
                temporary.unlink(missing_ok=True)
            result = self._base_result(
                state=DownloadState.FRESH,
                source=source,
                output=output_path,
                metadata=metadata_path,
                downloaded_at=selected_at,
                selected_at=selected_at,
                report=report,
                checksum_verified=True,
                content_changed=prior_checksum != report.sha256,
                cache_updated=cache_path is not None,
                attempts=attempts,
            )
            self._write_result(result, metadata_path)
            if cache_path is not None:
                _atomic_copy(output_path, cache_path)
                _atomic_json_write(
                    cache_path.with_suffix(cache_path.suffix + ".metadata.json"),
                    result.to_dict(),
                )
            return result

        selected_at = self.now().astimezone(timezone.utc)
        if cache_path is not None and cache_path.is_file():
            try:
                report = self._validate(cache_path, not_after=selected_at)
                cache_metadata_path = cache_path.with_suffix(
                    cache_path.suffix + ".metadata.json"
                )
                cache_metadata: dict[str, object] = {}
                if cache_metadata_path.is_file():
                    cache_metadata = json.loads(cache_metadata_path.read_text(encoding="utf-8"))
                if (not isinstance(cache_metadata, dict)
                        or cache_metadata.get("state") != DownloadState.FRESH
                        or cache_metadata.get("source") != "google-drive-api-oauth"
                        or cache_metadata.get("checksum_verified") is not True
                        or any(cache_metadata.get(k) != v for k, v in asdict(report).items())):
                    raise CsvValidationError("Unverified cache content or origin")
                raw = cache_metadata.get("downloaded_at")
                if not isinstance(raw, str) or not raw.endswith("Z") or raw != cache_metadata.get("selected_at"):
                    raise CsvValidationError("Invalid original cache timestamp")
                downloaded_at = _parse_datetime(raw)
                _age_seconds(downloaded_at, _parse_datetime(report.last_match_at))
                download_age = _age_seconds(selected_at, downloaded_at)
                if (selected_at - downloaded_at).total_seconds() > self.cache_max_age_seconds:
                    raise CsvValidationError("cache expired")
                checksum_verified = True
            except (FileNotFoundError, ValueError, OverflowError, CsvValidationError):
                attempts.append(AttemptReport("cache", 1, "rejected", "invalid or expired cache"))
            else:
                state = DownloadState.CACHED
                _atomic_copy(cache_path, output_path)
                attempts.append(
                    AttemptReport(
                        "cache",
                        1,
                        "accepted",
                        f"valid cache; age={download_age}s; checksum_verified={checksum_verified}",
                    )
                )
                result = self._base_result(
                    state=state,
                    source="cache",
                    output=output_path,
                    metadata=metadata_path,
                    downloaded_at=downloaded_at,
                    selected_at=selected_at,
                    report=report,
                    checksum_verified=checksum_verified,
                    content_changed=False,
                    cache_updated=False,
                    attempts=attempts,
                )
                return self._write_result(result, metadata_path)

        result = self._base_result(
            state=DownloadState.FAILED,
            source="none",
            output=output_path,
            metadata=metadata_path,
            downloaded_at=None,
            selected_at=selected_at,
            report=None,
            checksum_verified=False,
            content_changed=None,
            cache_updated=False,
            attempts=attempts,
        )
        return self._write_result(result, metadata_path)


def _write_github_outputs(result: DownloadResult) -> None:
    output_path = os.environ.get("GITHUB_OUTPUT")
    if not output_path:
        return
    with Path(output_path).open("a", encoding="utf-8") as handle:
        handle.write(f"state={result.state.value}\n")
        handle.write(f"source={result.source}\n")
        handle.write(f"cache_updated={str(result.cache_updated).lower()}\n")
        handle.write(f"content_changed={str(result.content_changed).lower()}\n")
        handle.write(f"downloaded_at={result.downloaded_at or ''}\n")
        handle.write(f"selected_at={result.selected_at}\n")
        handle.write(f"last_match_at={result.last_match_at or ''}\n")
        handle.write(
            f"download_age_seconds={result.download_age_seconds if result.download_age_seconds is not None else ''}\n"
        )
        handle.write(
            f"data_age_seconds={result.data_age_seconds if result.data_age_seconds is not None else ''}\n"
        )


def is_production_current(result: DownloadResult) -> bool:
    """Accept only authenticated live data or a validated current cache."""
    return ((result.state == DownloadState.FRESH and result.source == "google-drive-api-oauth")
            or (result.state == DownloadState.CACHED and result.source == "cache"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Reliably download and validate Oracle's Elixir CSV data."
    )
    parser.add_argument("--file-id", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--metadata", required=True, type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--expected-year", type=int, default=ACTIVE_SEASON.year)
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--backoff-seconds", type=float, default=2.0)
    parser.add_argument("--timeout-seconds", type=float, default=180.0)
    parser.add_argument("--min-bytes", type=int, default=1_000_000)
    parser.add_argument("--max-bytes", type=int, default=1_000_000_000)
    parser.add_argument("--min-records", type=int, default=12)
    parser.add_argument("--cache-max-age-hours", type=float, default=168.0)
    parser.add_argument(
        "--require-production-current",
        action="store_true",
        help=(
            "Fail unless resolution produced a fresh live download or a validated "
            "cache within --cache-max-age-hours. Match age does not affect this gate."
        ),
    )
    parser.add_argument("--allow-unavailable", action="store_true",
                        help="Report an exhausted production search for explicit Solo-only publication.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.allow_unavailable and not args.require_production_current:
        raise ValueError("Production policy required")
    if args.require_production_current and (
        args.expected_year != ACTIVE_SEASON.year or args.file_id != ACTIVE_SEASON.file_id
    ):
        print("Oracle source does not match the active season", file=sys.stderr)
        return 1
    downloader = OracleDownloader(
        attempts=args.attempts,
        backoff_seconds=args.backoff_seconds,
        timeout_seconds=args.timeout_seconds,
        expected_year=args.expected_year,
        min_bytes=args.min_bytes,
        max_bytes=args.max_bytes,
        min_records=args.min_records,
        cache_max_age_hours=min(args.cache_max_age_hours, 48) if args.require_production_current else args.cache_max_age_hours,
    )
    result = downloader.resolve(
        file_id=args.file_id,
        output_path=args.output,
        metadata_path=args.metadata,
        cache_path=args.cache,
    )
    _write_github_outputs(result)
    if result.state == DownloadState.CACHED:
        print("::warning::Live Oracle unavailable. Using verified cache within the original age limit.")
    if args.allow_unavailable and result.state == DownloadState.FAILED:
        print("::warning::Oracle unavailable after authenticated download and cache checks")
        return 0
    print(json.dumps(result.to_dict(), indent=2, sort_keys=True))
    if args.require_production_current:
        return 0 if is_production_current(result) else 1
    return 1 if result.state is DownloadState.FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
