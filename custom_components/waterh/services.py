"""Actions: read the drink log, clear a bottle's history."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import WaterHCoordinator
from .ledger import drink_count, entry_time

ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_START = "start"
ATTR_END = "end"

SERVICE_GET_DRINKS = "get_drinks"
SERVICE_CLEAR_HISTORY = "clear_history"

_ENTRY = {vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string}

GET_DRINKS_SCHEMA = vol.Schema(
    {
        **_ENTRY,
        vol.Optional(ATTR_START): cv.datetime,
        vol.Optional(ATTR_END): cv.datetime,
    }
)
CLEAR_HISTORY_SCHEMA = vol.Schema(_ENTRY)


def _coordinator(hass: HomeAssistant, call: ServiceCall) -> WaterHCoordinator:
    entry = hass.config_entries.async_get_entry(call.data[ATTR_CONFIG_ENTRY_ID])
    if entry is None or entry.domain != DOMAIN:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="unknown_bottle"
        )
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="bottle_not_loaded"
        )
    return entry.runtime_data


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=dt_util.get_default_time_zone())


async def _get_drinks(call: ServiceCall) -> ServiceResponse:
    coordinator = _coordinator(call.hass, call)
    today = dt_util.start_of_local_day()
    start = _aware(call.data.get(ATTR_START, today))
    end = _aware(call.data.get(ATTR_END, start + timedelta(days=1)))
    if end <= start:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="end_before_start"
        )
    entries = await coordinator.async_drinks(start, end)
    tz = dt_util.get_default_time_zone()
    drinks: list[dict[str, Any]] = []
    for entry in entries:
        item: dict[str, Any] = {
            "time": entry_time(entry).replace(tzinfo=tz).isoformat(),
            "amount_ml": entry["ml"],
            "source": entry["src"],
            "drinks": drink_count(entry),
        }
        for key, name in (("temp", "temperature"), ("tds", "tds")):
            if key in entry:
                item[name] = entry[key]
        drinks.append(item)
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "total_ml": sum(item["amount_ml"] for item in drinks),
        "drink_count": sum(item["drinks"] for item in drinks),
        "drinks": drinks,
    }


async def _clear_history(call: ServiceCall) -> None:
    await _coordinator(call.hass, call).async_clear_history()


def async_setup_services(hass: HomeAssistant) -> None:
    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_DRINKS,
        _get_drinks,
        schema=GET_DRINKS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_CLEAR_HISTORY,
        _clear_history,
        schema=CLEAR_HISTORY_SCHEMA,
    )
