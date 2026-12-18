"""Buttons for WaterH bottles."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import WaterHConfigEntry, WaterHCoordinator
from .entity import WaterHEntity
from .protocol import CMD_CONTROL_LIGHT


@dataclass(frozen=True, kw_only=True)
class WaterHButtonDescription(ButtonEntityDescription):
    """Describes a WaterH button."""

    press_fn: Callable[[WaterHCoordinator], Awaitable[None]]


BUTTONS: tuple[WaterHButtonDescription, ...] = (
    WaterHButtonDescription(
        key="refresh",
        icon="mdi:refresh",
        press_fn=lambda c: c.async_refresh_now(),
    ),
    WaterHButtonDescription(
        key="flash_light",
        icon="mdi:lightbulb-on",
        press_fn=lambda c: c.async_send_raw([CMD_CONTROL_LIGHT]),
    ),
    WaterHButtonDescription(
        key="sync_time",
        icon="mdi:clock-check",
        entity_category=EntityCategory.CONFIG,
        press_fn=lambda c: c.async_sync_time(),
    ),
    WaterHButtonDescription(
        key="recalibrate",
        icon="mdi:scale-balance",
        entity_category=EntityCategory.CONFIG,
        press_fn=lambda c: c.async_recalibrate(),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WaterHConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities(WaterHButton(entry.runtime_data, desc) for desc in BUTTONS)


class WaterHButton(WaterHEntity, ButtonEntity):
    """A WaterH button."""

    entity_description: WaterHButtonDescription

    def __init__(self, coordinator, description: WaterHButtonDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        return True

    async def async_press(self) -> None:
        await self.entity_description.press_fn(self.coordinator)
