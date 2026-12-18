"""Drink ledger: the single record every intake value is derived from.

Each entry is one amount of water at one time, stored as a small dict:

    {"ts": "2026-12-18T10:14:00", "ml": 70, "src": "log"}

``ts`` is the bottle's local wall-clock time (naive ISO), like the bottle's
own records. ``src`` says how we know about it:

- ``log``: an exact record from the bottle's offline log.
- ``counter``: estimated from a rise in the bottle's daily counter between
  two contacts (several sips may be merged into one entry).
- ``catchup``: intake the bottle had already counted when HA first read it
  that day; an amount, not a drink (``n`` = 0).
- ``migrated``: one entry per day carried over from the old per-day totals.

``n`` is the number of drinks the entry stands for (1 when absent).

The current year lives in the main store; past years are moved to one file
per year that is never rewritten again (see the coordinator).
"""

from __future__ import annotations

from bisect import insort
from datetime import datetime
from typing import Any

SRC_LOG = "log"
SRC_COUNTER = "counter"
SRC_CATCHUP = "catchup"
SRC_MIGRATED = "migrated"


def entry_time(entry: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(entry["ts"])


def drink_count(entry: dict[str, Any]) -> int:
    return entry.get("n", 1)


class DrinkLedger:
    """View over the ``drinks`` part of the coordinator's stored data."""

    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data
        data.setdefault("drinks", [])
        # Totals of years moved to their own file, by year ("2026": ml).
        data.setdefault("year_totals", {})
        # Intake from before the ledger existed with no date (old prunes).
        data.setdefault("base_total", 0)

    @property
    def entries(self) -> list[dict[str, Any]]:
        return self._data["drinks"]

    @property
    def year_totals(self) -> dict[str, int]:
        return self._data["year_totals"]

    @property
    def base_total(self) -> int:
        return self._data["base_total"]

    def add(
        self, when: datetime, ml: int, src: str, n: int = 1, **extra: Any
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "ts": when.replace(tzinfo=None, microsecond=0).isoformat(),
            "ml": int(ml),
            "src": src,
        }
        if n != 1:
            entry["n"] = n
        entry.update({k: v for k, v in extra.items() if v is not None})
        insort(self.entries, entry, key=lambda item: item["ts"])
        return entry

    def day(self, day: str) -> list[dict[str, Any]]:
        return [e for e in self.entries if e["ts"][:10] == day]

    def day_total(self, day: str) -> int:
        return sum(e["ml"] for e in self.day(day))

    def day_count(self, day: str) -> int:
        return sum(drink_count(e) for e in self.day(day))

    @property
    def total(self) -> int:
        return (
            self.base_total
            + sum(self.year_totals.values())
            + sum(e["ml"] for e in self.entries)
        )

    def reduce_catchup(self, day: str, amount: int) -> None:
        """An exact log record explains part of an earlier catch-up amount."""
        for entry in self.day(day):
            if amount <= 0:
                return
            if entry["src"] != SRC_CATCHUP:
                continue
            taken = min(entry["ml"], amount)
            entry["ml"] -= taken
            amount -= taken
        self.entries[:] = [
            e for e in self.entries if not (e["src"] == SRC_CATCHUP and e["ml"] <= 0)
        ]

    def pop_years_before(self, year: int) -> dict[int, list[dict[str, Any]]]:
        """Remove and return entries of years before ``year``, by year."""
        old: dict[int, list[dict[str, Any]]] = {}
        keep = []
        for entry in self.entries:
            entry_year = int(entry["ts"][:4])
            if entry_year < year:
                old.setdefault(entry_year, []).append(entry)
            else:
                keep.append(entry)
        self.entries[:] = keep
        return old

    def clear(self) -> None:
        self.entries.clear()
        self.year_totals.clear()
        self._data["base_total"] = 0
