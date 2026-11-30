"""Readers and matchers for human-readable Testimony CSV and Lecture Series TXT tables."""

from __future__ import annotations

import csv
from datetime import date, datetime, time
import logging
from pathlib import Path
import re

from chapelsound.namer.models import TestimonyEntry

_SERIES_LINE_RE = re.compile(r"^\s*(\d+)\s+(.+?)\s*$")
_VALID_PERIODS = {
    "morning": "Morning",
    "afternoon": "Afternoon",
    "evening": "Evening",
}


def get_time_period(dt: datetime) -> str:
    """Map recording start time to ``Morning``, ``Afternoon``, or ``Evening``."""
    t = dt.time()
    if t < time(12, 0):
        return "Morning"
    if t <= time(17, 0):
        return "Afternoon"
    return "Evening"


def load_testimony_table(
    path: Path | None,
    logger: logging.Logger | None = None,
) -> list[TestimonyEntry]:
    """Load testimony CSV rows (``YYYY-MM-DD,Period,Name``), tolerating BOM and bad rows."""
    if path is None or not path.is_file():
        return []

    entries: list[TestimonyEntry] = []
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            for line_no, row in enumerate(reader, start=1):
                if not row or all(not cell.strip() for cell in row):
                    continue
                if len(row) < 3:
                    if logger:
                        logger.warning(
                            "Testimony table %s line %d: expected 3 columns, got %d; skipping.",
                            path,
                            line_no,
                            len(row),
                        )
                    continue
                date_raw, period_raw, name_raw = (
                    row[0].strip(),
                    row[1].strip(),
                    row[2].strip(),
                )
                try:
                    entry_date = date.fromisoformat(date_raw)
                except ValueError:
                    if logger:
                        logger.warning(
                            "Testimony table %s line %d: invalid ISO date %r; skipping.",
                            path,
                            line_no,
                            date_raw,
                        )
                    continue
                period = _VALID_PERIODS.get(period_raw.lower())
                if period is None:
                    if logger:
                        logger.warning(
                            "Testimony table %s line %d: invalid period %r; skipping.",
                            path,
                            line_no,
                            period_raw,
                        )
                    continue
                if not name_raw:
                    if logger:
                        logger.warning(
                            "Testimony table %s line %d: empty name; skipping.",
                            path,
                            line_no,
                        )
                    continue
                entries.append(
                    TestimonyEntry(
                        entry_date=entry_date, period=period, name=name_raw
                    )
                )
    except OSError as exc:
        if logger:
            logger.warning("Could not read testimony table %s: %s", path, exc)
        return []
    return entries


class TestimonyMatcher:
    """Stateful sequential matcher over testimony table rows for a single batch."""

    def __init__(self, entries: list[TestimonyEntry]) -> None:
        self._entries = entries
        self._claimed: set[int] = set()

    def claim_name(self, recorded_at: datetime) -> str:
        target_date = recorded_at.date()
        target_period = get_time_period(recorded_at)

        for idx, entry in enumerate(self._entries):
            if idx in self._claimed:
                continue
            if entry.entry_date == target_date and entry.period == target_period:
                self._claimed.add(idx)
                return entry.name

        for idx, entry in enumerate(self._entries):
            if idx in self._claimed:
                continue
            if entry.entry_date == target_date:
                self._claimed.add(idx)
                return entry.name

        return "Unknown"


def load_series_table(
    path: Path | None,
    logger: logging.Logger | None = None,
) -> dict[int, str]:
    """Load lecture series table (``WW Series Title``), ignoring non-matching lines."""
    if path is None or not path.is_file():
        return {}

    mapping: dict[int, str] = {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        if logger:
            logger.warning("Could not read lecture series table %s: %s", path, exc)
        return {}

    for line in text.splitlines():
        match = _SERIES_LINE_RE.match(line)
        if not match:
            continue
        week_num = int(match.group(1))
        title = match.group(2).strip()
        if title:
            mapping[week_num] = title
    return mapping
