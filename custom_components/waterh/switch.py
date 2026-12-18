"""Show-name switch for WaterH bottles."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import WaterHConfigEntry
from .entity import WaterHEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WaterHConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([WaterHShowName(entry.runtime_data)])


class WaterHShowName(WaterHEntity, SwitchEntity):
    """The app's "Show bottle name in display" switch.

    On uploads the display text image, off clears it from the bottle.
    """

    _attr_icon = "mdi:card-account-details-outline"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "show_name")

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.coordinator.display_show

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_display_show(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_display_show(False)
