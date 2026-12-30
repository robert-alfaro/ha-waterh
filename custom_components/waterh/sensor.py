"""Sensors for WaterH bottles."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfTemperature,
    UnitOfVolume,
)

try:  # HA 2026.8+
    from homeassistant.const import UnitOfRatio

    PPM = UnitOfRatio.PARTS_PER_MILLION
except ImportError:  # older releases
    from homeassistant.const import CONCENTRATION_PARTS_PER_MILLION as PPM
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import WaterHConfigEntry, WaterHData
from .entity import WaterHEntity
from .protocol import BottleModel


@dataclass(frozen=True, kw_only=True)
class WaterHSensorDescription(SensorEntityDescription):
    """Describes a WaterH sensor."""

    value_fn: Callable[[WaterHData], Any]
    models: tuple[BottleModel, ...] = (BottleModel.VITA, BottleModel.BOOST)
    # Live sensors need a fresh connection; history sensors come from storage.
    live: bool = True
    # Value is in mL and follows the integration's volume unit option.
    volume: bool = False


def _st(attr: str) -> Callable[[WaterHData], Any]:
    return lambda d: getattr(d.state, attr) if d.state else None


SENSORS: tuple[WaterHSensorDescription, ...] = (
    WaterHSensorDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_st("battery"),
    ),
    WaterHSensorDescription(
        key="water_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_st("temperature"),
        models=(BottleModel.VITA,),
    ),
    WaterHSensorDescription(
        key="tds",
        native_unit_of_measurement=PPM,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:water-opacity",
        value_fn=_st("tds"),
        models=(BottleModel.VITA,),
    ),
    WaterHSensorDescription(
        key="water_level",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:cup-water",
        value_fn=lambda d: d.state.volume_percent if d.state else None,
        models=(BottleModel.VITA,),
    ),
    WaterHSensorDescription(
        key="water_volume_raw",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=_st("volume"),
        models=(BottleModel.VITA,),
    ),
    WaterHSensorDescription(
        key="intake_today",
        device_class=SensorDeviceClass.VOLUME,
        volume=True,
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:cup-water",
        value_fn=lambda d: d.today_ml,
        live=False,
    ),
    WaterHSensorDescription(
        key="goal_progress",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:bullseye-arrow",
        # The bottle drops the decimals (9.88% shows as 9%). Keep them here;
        # the precision shown can be changed per entity.
        suggested_display_precision=1,
        value_fn=lambda d: d.goal_percent,
        live=False,
    ),
    WaterHSensorDescription(
        key="drinks_today",
        state_class=SensorStateClass.TOTAL_INCREASING,
        icon="mdi:counter",
        value_fn=lambda d: d.drinks_today,
        live=False,
    ),
    WaterHSensorDescription(
        key="intake_total",
        device_class=SensorDeviceClass.VOLUME,
        volume=True,
        # No state class: the long-term history is the imported
        # "waterh:<bottle>_intake" statistic, timed by when you drank.
        icon="mdi:water",
        value_fn=lambda d: d.total_ml,
        live=False,
    ),
    WaterHSensorDescription(
        key="last_drink",
        device_class=SensorDeviceClass.VOLUME,
        volume=True,
        icon="mdi:cup-outline",
        value_fn=lambda d: d.last_drink_ml,
        live=False,
    ),
    WaterHSensorDescription(
        key="last_drink_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d: d.last_drink_at,
        live=False,
    ),
    WaterHSensorDescription(
        key="last_contact",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.last_contact,
        live=False,
    ),
    WaterHSensorDescription(
        key="bottle_clock",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda d: (
            d.state.bottle_time.isoformat(sep=" ")
            if d.state and d.state.bottle_time
            else None
        ),
    ),
    WaterHSensorDescription(
        key="firmware",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_st("firmware"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WaterHConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        WaterHSensor(coordinator, desc)
        for desc in SENSORS
        if coordinator.model in desc.models
    )


class WaterHSensor(WaterHEntity, SensorEntity):
    """A WaterH sensor."""

    entity_description: WaterHSensorDescription

    def __init__(self, coordinator, description: WaterHSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description
        if description.volume:
            # The bottle measures in mL. Home Assistant converts for display;
            # the option picks the unit a newly created entity starts with
            # (it can be changed per entity in its settings afterwards).
            fl_oz = coordinator.uses_fl_oz
            self._attr_native_unit_of_measurement = UnitOfVolume.MILLILITERS
            self._attr_suggested_unit_of_measurement = (
                UnitOfVolume.FLUID_OUNCES if fl_oz else UnitOfVolume.MILLILITERS
            )
            self._attr_suggested_display_precision = 1 if fl_oz else 0

    @property
    def available(self) -> bool:
        if not self.entity_description.live:
            return self.coordinator.data is not None
        # The bottle sleeps most of the time: keep showing the last known
        # value instead of flapping to unavailable (see "Last contact").
        return self.coordinator.data is not None and self.coordinator.data.state is not None

    @property
    def native_value(self) -> Any:
        if self.coordinator.data is None:
            return None
        return self.entity_description.value_fn(self.coordinator.data)
