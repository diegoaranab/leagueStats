"""Inspect the public, rendered tier list before applying recommendation filters."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup, Tag

from .solo_snapshot import ALLOWED_TIERS, FAILURES, MIN_PICK_RATE, matches_context


HEADERS = "Rank Icon Name Tier Lane Win Pick Ban PBI Games Rank Win Games Delta Elo".split()
ROW = 'div[class~="h-[52px]"]'
BUILD_LINK = re.compile(r"^/lol/[^/]+/build/")
DECIMAL = r"\d+(?:\.\d+)?"
SCARCITY = re.compile(r"\b(?:not enough (?:games|matches|data)|insufficient (?:games|matches|data))\b", re.I)


@dataclass
class Acquisition:
    reason: str | None = None
    rows: list[dict] = field(default_factory=list)
    observed: int = 0
    malformed: int = 0
    rejected: int = 0

    def diagnostics(self) -> dict:
        return {
            "observed": self.observed,
            "valid": self.observed - self.malformed,
            "malformed": self.malformed,
            "rejected": self.rejected,
            "accepted": len(self.rows),
        }


def integer(text: str) -> int:
    if not re.fullmatch(r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)", text):
        raise ValueError("malformed_number")
    return int(text.replace(",", ""))


def number(text: str, minimum: float = 0) -> float:
    if not re.fullmatch(rf"[+-]?{DECIMAL}", text):
        raise ValueError("malformed_number")
    value = float(text)
    if not math.isfinite(value) or not minimum <= value <= 100:
        raise ValueError("malformed_number")
    return value


def extract_row(row: Tag, config, lane: str) -> dict:
    cells = row.find_all("div", recursive=False)
    if len(cells) != len(HEADERS) or any(
        cell.get("q:key", str(i)) != str(i) for i, cell in enumerate(cells)
    ):
        raise ValueError("columns")
    values = [cell.get_text(" ", strip=True) for cell in cells]
    link = cells[2].find("a", href=BUILD_LINK)
    if not link or not values[2] or "|" in values[2] or not re.fullmatch(r"[SABCD][+-]?", values[3]):
        raise ValueError("malformed_row")
    url = "https://lolalytics.com" + link["href"]
    role = cells[4].find("img")
    if not matches_context(url, config.context, lane, build=True) or (
        role and role.get("alt") and role["alt"].lower() != f"{lane} lane"
    ):
        raise ValueError("context")
    icon = cells[1].find("img", src=re.compile(r"/champx\d+/"))
    win = re.fullmatch(rf"({DECIMAL})(?:\s+([+-])\s*({DECIMAL}))?", values[5])
    if not win:
        raise ValueError("malformed_number")
    rank = integer(values[0])
    if rank <= 0 or integer(values[9]) < 0:
        raise ValueError("malformed_number")
    rate = number(win[1])
    delta = None if values[13] in ("", "—", "-") else number(values[13], -100)
    if delta is not None and not 0 <= round(rate + delta, 2) <= 100:
        raise ValueError("malformed_number")
    if icon and not icon["src"].startswith("https://"):
        raise ValueError("malformed_row")
    return {
        "lane": lane, "rank": rank, "name": values[2],
        "icon_url": icon["src"] if icon else None, "champion_url": url,
        "tier": values[3], "win_rate": rate,
        "win_delta": number(win[2] + win[3], -100) if win[2] else None,
        "pick_rate": number(values[6]), "ban_rate": number(values[7]),
        "pbi": integer(values[8]),
        "delta": delta,
    }


def inspect_lane(html: str, config, lane: str) -> Acquisition:
    soup = BeautifulSoup(html, "html.parser")
    headers = soup.select("[data-col]")
    labels = [cell.get_text(" ", strip=True).partition(" ")[0] for cell in headers]
    if labels != HEADERS or any(cell["data-col"] != str(i) for i, cell in enumerate(headers)):
        return Acquisition("columns" if headers else "structure")
    selected = soup.select_one('a[href^="/lol/tierlist/"][class~="border-[#888888]"]')
    if selected and not matches_context("https://lolalytics.com" + selected["href"], config.context, lane):
        return Acquisition("context")
    result = Acquisition()
    names = set()
    rows = soup.select(ROW)
    if not rows:
        if soup.find("a", href=BUILD_LINK):
            return Acquisition("structure")
        # A missing table or an empty response alone says nothing about volume.
        notice = soup.select_one('main [role="status"], main [role="alert"]')
        if notice and SCARCITY.search(notice.get_text(" ", strip=True)):
            return Acquisition("insufficient_source")
        return Acquisition("empty_extraction")
    if any(link.find_parent("div", class_="h-[52px]") is None
           for link in soup.find_all("a", href=BUILD_LINK)):
        result.reason = "structure"
    for row in rows:
        if "animate-pulse" in row.get("class", []):
            result.reason = "incomplete_load"
            continue
        result.observed += 1
        try:
            item = extract_row(row, config, lane)
            key = item["name"].casefold()
            if key in names:
                raise ValueError("duplicate")
            names.add(key)
            if item["rank"] != result.observed:
                raise ValueError("rank_gap")
        except ValueError as exc:
            result.malformed += 1
            result.reason = result.reason or (str(exc) if str(exc) in FAILURES else "malformed_row")
            continue
        if item["tier"] not in ALLOWED_TIERS or item["pick_rate"] < MIN_PICK_RATE:
            result.rejected += 1
        else:
            result.rows.append(item)
    if not result.reason and not result.rows:
        result.reason = "no_eligible"
    return result
