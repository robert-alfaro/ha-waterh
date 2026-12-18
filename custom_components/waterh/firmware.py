"""Firmware release lookup (read-only).

The phone app asks WaterH's server which firmware is current for each bottle
model (``GET https://api.waterh.com/config/ble/``, no login). The answer maps
a key per model to a release: version, date, a one-line note and the image URL.
We only read it to report whether an update exists; installing stays in the
phone app.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

RELEASES_URL = "https://api.waterh.com/config/ble/"
# Releases are rare (about one a year per model): once a day is plenty and
# polite to WaterH's server.
RELEASE_CHECK_INTERVAL = timedelta(hours=24)

# Advertised names the app maps to a release key besides the server's own
# ``model`` field (which is the lowercased advertised name, e.g.
# "waterh-boost-32oz"). From BleResponseGroup.getResponseByModel.
_ALIASES = {
    "waterh-boost": "waterhBoost32Oz",
    "waterh-boostlt": "waterhBoostlt32Oz",
    "waterh-boostlite": "waterhBoostlt32Oz",
    "waterh-vita": "waterhBottle1",
    "waterh-bottle-1": "waterhBottle1",
    "mb1": "waterhBottle1",
}


@dataclass(frozen=True)
class FirmwareRelease:
    """The current public release for one bottle model."""

    version: str
    release_date: str | None
    notes: str | None
    url: str | None


def release_for(releases: dict[str, Any], name: str | None) -> FirmwareRelease | None:
    """Pick the release for a bottle by its advertised name."""
    if not name:
        return None
    wanted = name.strip().lower()
    entry = next(
        (
            value
            for value in releases.values()
            if isinstance(value, dict) and str(value.get("model", "")).lower() == wanted
        ),
        None,
    )
    if entry is None and (key := _ALIASES.get(wanted)):
        entry = releases.get(key)
    if not isinstance(entry, dict) or not entry.get("version"):
        return None
    file = entry.get("file") if isinstance(entry.get("file"), dict) else {}
    return FirmwareRelease(
        version=str(entry["version"]),
        release_date=(entry.get("releaseDate") or "")[:10] or None,
        notes=entry.get("releaseNotes"),
        url=file.get("url"),
    )


class FirmwareReleaseCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetches the release table once a day, shared by all bottles."""

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=None,
            name=f"{DOMAIN} firmware releases",
            update_interval=RELEASE_CHECK_INTERVAL,
        )

    async def _async_update_data(self) -> dict[str, Any]:
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                RELEASES_URL, timeout=aiohttp.ClientTimeout(total=30)
            ) as resp:
                resp.raise_for_status()
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise UpdateFailed(f"Could not fetch WaterH firmware releases: {err}") from err
        if not isinstance(data, dict):
            raise UpdateFailed("Unexpected firmware release response")
        return data


def get_release_coordinator(hass: HomeAssistant) -> FirmwareReleaseCoordinator:
    """One shared coordinator for every configured bottle."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if (coordinator := domain_data.get("firmware_releases")) is None:
        coordinator = domain_data["firmware_releases"] = FirmwareReleaseCoordinator(hass)
    return coordinator
