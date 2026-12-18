"""Binary sensors for WaterH bottles."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import WaterHConfigEntry
from .entity import WaterHEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WaterHConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([WaterHChargingSensor(entry.runtime_data, "charging")])


class WaterHChargingSensor(WaterHEntity, BinarySensorEntity):
    """Whether the bottle is on its charger."""

    _attr_device_class = BinarySensorDeviceClass.BATTERY_CHARGING

    @property
    def available(self) -> bool:
        return bool(
            self.coordinator.data and self.coordinator.data.state
        )

    @property
    def is_on(self) -> bool | None:
        state = self.coordinator.data.state if self.coordinator.data else None
        return state.charging if state else None
