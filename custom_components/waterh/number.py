"""Daily goal number for WaterH bottles."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import ML_PER_FL_OZ
from .coordinator import WaterHConfigEntry
from .entity import WaterHEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WaterHConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([WaterHGoal(entry.runtime_data, "daily_goal")])


class WaterHGoal(WaterHEntity, NumberEntity):
    """Daily drinking goal stored on the bottle."""

    _attr_device_class = NumberDeviceClass.VOLUME
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:flag-checkered"

    def __init__(self, coordinator, key: str) -> None:
        super().__init__(coordinator, key)
        self._fl_oz = coordinator.uses_fl_oz
        if self._fl_oz:
            self._attr_native_unit_of_measurement = UnitOfVolume.FLUID_OUNCES
            self._attr_native_min_value = 17
            self._attr_native_max_value = 203
            self._attr_native_step = 1
        else:
            self._attr_native_unit_of_measurement = UnitOfVolume.MILLILITERS
            self._attr_native_min_value = 500
            self._attr_native_max_value = 6000
            self._attr_native_step = 50

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self) -> float | None:
        goal = self.coordinator.goal
        if goal is None or not self._fl_oz:
            return goal
        return round(goal / ML_PER_FL_OZ)

    async def async_set_native_value(self, value: float) -> None:
        if self._fl_oz:
            # Same rounding as the app's oz -> mL goal conversion.
            ml = round(value * ML_PER_FL_OZ / 10) * 10
        else:
            ml = int(value)
        await self.coordinator.async_set_goal(ml)
