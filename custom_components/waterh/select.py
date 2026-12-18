"""Reminder light selects for WaterH bottles."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import WaterHConfigEntry
from .entity import WaterHEntity
from .protocol import REMINDER_INTERVALS, LightColor, LightMode, ReminderMode


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WaterHConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        [
            WaterHLightMode(coordinator, "light_mode"),
            WaterHLightColor(coordinator, "light_color"),
            WaterHReminderMode(coordinator, "reminder_mode"),
            WaterHReminderInterval(coordinator, "reminder_interval"),
        ]
    )


class _Base(WaterHEntity, SelectEntity):
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def available(self) -> bool:
        return True


class WaterHLightMode(_Base):
    """Reminder light animation."""

    _attr_options = [m.value for m in LightMode]
    _attr_icon = "mdi:lightbulb-auto"

    @property
    def current_option(self) -> str:
        return self.coordinator.light_mode.value

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_light(mode=LightMode(option))


class WaterHLightColor(_Base):
    """Reminder light colour."""

    _attr_options = [c.value for c in LightColor]
    _attr_icon = "mdi:palette"

    @property
    def current_option(self) -> str:
        return self.coordinator.light_color.value

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_light(color=LightColor(option))


class WaterHReminderMode(_Base):
    """Hydration reminder: off, periodic or smart (read from the bottle)."""

    _attr_options = [m.value for m in ReminderMode]
    _attr_icon = "mdi:bell-ring-outline"

    @property
    def current_option(self) -> str:
        return self.coordinator.reminder.mode.value

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_reminder(mode=ReminderMode(option))


class WaterHReminderInterval(_Base):
    """Minutes between reminders (smart: minutes without drinking)."""

    _attr_options = [str(m) for m in REMINDER_INTERVALS]
    _attr_icon = "mdi:timer-outline"
    _attr_unit_of_measurement = "min"

    @property
    def current_option(self) -> str | None:
        value = str(self.coordinator.reminder.interval_min)
        return value if value in self.options else None

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_reminder(interval_min=int(option))
