"""Firmware update entity for WaterH bottles (check only, no install)."""

from __future__ import annotations

from homeassistant.components import bluetooth
from homeassistant.components.update import UpdateDeviceClass, UpdateEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_LOCAL_NAME
from .coordinator import WaterHConfigEntry, WaterHCoordinator
from .entity import WaterHEntity
from .firmware import (
    FirmwareRelease,
    FirmwareReleaseCoordinator,
    get_release_coordinator,
    release_for,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WaterHConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities(
        [WaterHFirmwareUpdate(entry.runtime_data, get_release_coordinator(hass))]
    )


def _advertised_name(coordinator: WaterHCoordinator) -> str | None:
    """The bottle's Bluetooth name, which is what the app keys releases on."""
    entry = coordinator.config_entry
    if name := entry.data.get(CONF_LOCAL_NAME):
        return name
    info = bluetooth.async_last_service_info(
        coordinator.hass, coordinator.address, connectable=False
    )
    if info and info.name:
        return info.name
    return entry.title


class WaterHFirmwareUpdate(WaterHEntity, UpdateEntity):
    """Reports whether WaterH has published newer firmware for this bottle.

    Installing is left to the phone app: the OTA can't be tested on hardware
    yet and a failed flash through a proxy could leave the bottle unusable.
    """

    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self, coordinator: WaterHCoordinator, releases: FirmwareReleaseCoordinator
    ) -> None:
        super().__init__(coordinator, "firmware_update")
        self._releases = releases
        self._model_name = _advertised_name(coordinator)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._releases.async_add_listener(self._on_releases))
        if self._releases.data is None:
            # Shared by all bottles; the first one to load triggers the fetch.
            self.hass.async_create_task(self._releases.async_request_refresh())

    @callback
    def _on_releases(self) -> None:
        self.async_write_ha_state()

    @property
    def _release(self) -> FirmwareRelease | None:
        if not self._releases.data:
            return None
        return release_for(self._releases.data, self._model_name)

    @property
    def available(self) -> bool:
        return self.installed_version is not None

    @property
    def installed_version(self) -> str | None:
        data = self.coordinator.data
        return data.state.firmware if data and data.state else None

    @property
    def latest_version(self) -> str | None:
        # None (state "unknown") until the release table has been fetched,
        # or if WaterH publishes nothing for this model.
        release = self._release
        return release.version if release else None

    @property
    def release_summary(self) -> str | None:
        release = self._release
        if release is None:
            return None
        parts = [release.notes or f"Version {release.version}"]
        if release.release_date:
            parts.append(f"(released {release.release_date})")
        parts.append("Install it from the WaterH phone app.")
        return " ".join(parts)[:255]

    @property
    def title(self) -> str | None:
        return "WaterH bottle firmware"
