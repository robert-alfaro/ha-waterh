"""Display text ("name" shown on the bottle) for WaterH bottles."""

from __future__ import annotations

from homeassistant.components.text import TextEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import WaterHConfigEntry
from .entity import WaterHEntity
from .signature import MAX_TEXT_LENGTH


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WaterHConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([WaterHDisplayText(entry.runtime_data)])


class WaterHDisplayText(WaterHEntity, TextEntity):
    """Text shown on the bottle display.

    The bottle only receives a rendered image, so it cannot be read back:
    the value shown is the last text set from Home Assistant.
    """

    _attr_icon = "mdi:form-textbox"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min = 0
    _attr_native_max = MAX_TEXT_LENGTH

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "display_text")

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self) -> str | None:
        return self.coordinator.display_text

    async def async_set_value(self, value: str) -> None:
        await self.coordinator.async_set_display_text(value)
