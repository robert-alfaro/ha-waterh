"""Reminder hours for WaterH bottles."""

from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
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
    coordinator = entry.runtime_data
    async_add_entities(
        [
            WaterHReminderTime(coordinator, "reminder_start", "start_min"),
            WaterHReminderTime(coordinator, "reminder_end", "end_min"),
        ]
    )


class WaterHReminderTime(WaterHEntity, TimeEntity):
    """Start ("wake up") or end ("sleep") of the reminder window."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:clock-outline"

    def __init__(self, coordinator, key: str, field: str) -> None:
        super().__init__(coordinator, key)
        self._field = field

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self) -> time:
        minutes = getattr(self.coordinator.reminder, self._field)
        return time(minutes // 60 % 24, minutes % 60)

    async def async_set_value(self, value: time) -> None:
        await self.coordinator.async_set_reminder(
            **{self._field: value.hour * 60 + value.minute}
        )
