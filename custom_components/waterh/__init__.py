"""WaterH smart bottle integration (Bluetooth / ESPHome BLE proxy)."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import WaterHConfigEntry, WaterHCoordinator
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TEXT,
    Platform.TIME,
    Platform.UPDATE,
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's actions."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: WaterHConfigEntry) -> bool:
    """Set up a WaterH bottle from a config entry."""
    coordinator = WaterHCoordinator(hass, entry)
    await coordinator.async_load()
    entry.runtime_data = coordinator
    entry.async_on_unload(coordinator.async_shutdown)

    # Reset "today" at local midnight even if the bottle is out of range.
    entry.async_on_unload(
        async_track_time_change(
            hass,
            lambda _now: coordinator.async_midnight_rollover(),
            hour=0,
            minute=0,
            second=5,
        )
    )
    entry.async_on_unload(entry.add_update_listener(_async_reload))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Don't block startup on the bottle being awake; poll in the background.
    entry.async_create_background_task(
        hass, coordinator.async_refresh(), f"waterh first refresh {entry.title}"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: WaterHConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_reload(hass: HomeAssistant, entry: WaterHConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
