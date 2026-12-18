"""Base entity for WaterH."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import WaterHCoordinator
from .protocol import BottleModel

MODEL_NAMES = {BottleModel.VITA: "Vita (001)", BottleModel.BOOST: "Boost (003)"}


class WaterHEntity(CoordinatorEntity[WaterHCoordinator]):
    """Common device info / unique id handling."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: WaterHCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.address}_{key}"
        self._attr_translation_key = key
        state = coordinator.data.state if coordinator.data else None
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.address)},
            connections={(CONNECTION_BLUETOOTH, coordinator.address)},
            manufacturer="WaterH",
            model=MODEL_NAMES[coordinator.model],
            name=coordinator.config_entry.title,
            sw_version=state.firmware if state else None,
        )
