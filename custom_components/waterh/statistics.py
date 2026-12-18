"""Hourly intake statistics imported from the drink ledger.

Each bottle gets an external statistic ``waterh:<address>_intake`` (mL, a
running sum), so drinks land in the hour they were actually taken, even
when the bottle's offline log reports them much later. Long-term statistics
are kept forever and can be charted by day / week / month with the stock
statistics-graph card.

When an earlier hour changes, every later hour's running sum is rewritten
from the ledger, which is cheap (a few hundred rows a month).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import logging
from typing import Any

from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


def intake_statistic_id(address: str) -> str:
    return f"{DOMAIN}:{address.replace(':', '').lower()}_intake"


def _recorder_ready(hass: HomeAssistant) -> bool:
    return "recorder" in hass.config.components


def _hour_utc(naive_local: datetime) -> datetime:
    """Start of the UTC hour containing a bottle (local wall-clock) time."""
    aware = naive_local.replace(tzinfo=dt_util.get_default_time_zone())
    return dt_util.as_utc(aware).replace(minute=0, second=0, microsecond=0)


def hourly_rows(
    entries: list[dict[str, Any]], since: datetime, base: int
) -> list[tuple[datetime, int]]:
    """Running-sum rows (UTC hour start, sum) for hours from ``since`` on.

    ``base`` is everything before the entries given (older years, undated
    totals); entries before ``since``'s hour add to it too.
    """
    first_hour = _hour_utc(since)
    running = base
    buckets: dict[datetime, int] = defaultdict(int)
    for entry in entries:
        hour = _hour_utc(datetime.fromisoformat(entry["ts"]))
        if hour < first_hour:
            running += entry["ml"]
        else:
            buckets[hour] += entry["ml"]
    rows = []
    for hour in sorted(buckets):
        running += buckets[hour]
        rows.append((hour, running))
    return rows


def async_import_intake_statistics(
    hass: HomeAssistant,
    address: str,
    name: str,
    entries: list[dict[str, Any]],
    since: datetime,
    base: int,
) -> bool:
    """Queue the rows from ``since``'s hour on. False if there's no recorder."""
    if not _recorder_ready(hass):
        return False
    # Imported here so the integration still loads without the recorder.
    from homeassistant.components.recorder.models import (  # noqa: PLC0415
        StatisticData,
        StatisticMetaData,
    )
    from homeassistant.components.recorder.statistics import (  # noqa: PLC0415
        async_add_external_statistics,
    )

    metadata: dict[str, Any] = {
        "has_sum": True,
        "name": f"{name} water intake",
        "source": DOMAIN,
        "statistic_id": intake_statistic_id(address),
        "unit_of_measurement": UnitOfVolume.MILLILITERS,
    }
    try:
        from homeassistant.components.recorder.models import (  # noqa: PLC0415
            StatisticMeanType,
        )
        from homeassistant.util.unit_conversion import (  # noqa: PLC0415
            VolumeConverter,
        )

        metadata["mean_type"] = StatisticMeanType.NONE
        metadata["unit_class"] = VolumeConverter.UNIT_CLASS
    except ImportError:  # Home Assistant before 2025.x
        metadata["has_mean"] = False

    rows = hourly_rows(entries, since, base)
    if not rows:
        return True
    async_add_external_statistics(
        hass,
        StatisticMetaData(**metadata),
        [StatisticData(start=hour, sum=total, state=total) for hour, total in rows],
    )
    _LOGGER.debug(
        "%s: wrote %s hourly intake rows from %s",
        address,
        len(rows),
        rows[0][0],
    )
    return True


def async_clear_intake_statistics(hass: HomeAssistant, address: str) -> None:
    if not _recorder_ready(hass):
        return
    from homeassistant.components.recorder import get_instance  # noqa: PLC0415

    get_instance(hass).async_clear_statistics([intake_statistic_id(address)])
