"""Sensor platform for Novy Pureline Pro."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .entity import build_device_info

if TYPE_CHECKING:
    from .coordinator import PurelineProConfigEntry, PurelineProCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PurelineProConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        [
            OffTimerSensor(coordinator, entry),
            BoostTimerSensor(coordinator, entry),
            GreaseTimerSensor(coordinator, entry),
            OperatingHoursFanSensor(coordinator, entry),
            OperatingHoursLEDSensor(coordinator, entry),
        ]
    )


def _timer_minutes(seconds: int | None) -> float | None:
    """A countdown in minutes, in steps of 0.1 min (6 s).

    The steps are on purpose: a value that changes every second or with
    every 3 s poll would put a row in the recorder each time, up to 1800
    for one 30-minute countdown. The coordinator updates the software
    countdown at the same pace (AUTO_OFF_TICK_S).
    """
    if seconds is None:
        return None
    return round(seconds / 60, 1)


class _BaseSensor(CoordinatorEntity["PurelineProCoordinator"], SensorEntity):
    """All sensors are durations: time left on a timer, or time in use."""

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: PurelineProCoordinator,
        entry: PurelineProConfigEntry,
        unique_suffix: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{unique_suffix}"
        self._attr_device_info = build_device_info(entry.entry_id)

    @property
    def available(self) -> bool:
        return self.coordinator.available


class OffTimerSensor(_BaseSensor):
    """Minutes remaining until the hood switches off.

    Shows the software delayed-off countdown when active, falling back to
    the device's own stop-timer (``stopping`` flag in Packet400).
    """
    _attr_translation_key = "off_timer"
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:timer-off-outline"

    def __init__(self, coordinator: PurelineProCoordinator, entry: PurelineProConfigEntry) -> None:
        super().__init__(coordinator, entry, "sensor_off_timer")

    @property
    def native_value(self) -> float | None:
        # Software countdown (delayed-off button) takes precedence.
        auto_off = self.coordinator.data.get("auto_off_seconds", 0)
        if auto_off:
            return _timer_minutes(auto_off)
        # Fall back to the device's own stop-timer.
        if self.coordinator.data.get("stopping"):
            return _timer_minutes(self.coordinator.data.get("timer_seconds", 0))
        return 0


class BoostTimerSensor(_BaseSensor):
    """Minutes remaining in boost mode."""

    _attr_translation_key = "boost_timer"
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:timer-outline"

    def __init__(self, coordinator: PurelineProCoordinator, entry: PurelineProConfigEntry) -> None:
        super().__init__(coordinator, entry, "sensor_boost_timer")

    @property
    def native_value(self) -> float | None:
        boost = self.coordinator.data.get("boost", False)
        if not boost:
            return 0
        return _timer_minutes(self.coordinator.data.get("timer_seconds", 0))


class GreaseTimerSensor(_BaseSensor):
    """Hours until the grease filter needs cleaning."""

    _attr_translation_key = "grease_filter_timer"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:filter-outline"

    def __init__(self, coordinator: PurelineProCoordinator, entry: PurelineProConfigEntry) -> None:
        super().__init__(coordinator, entry, "sensor_grease_timer")

    @property
    def native_value(self) -> float | None:
        value = self.coordinator.data.get("grease_minutes")
        return value / 60 if value is not None else None


class OperatingHoursFanSensor(_BaseSensor):
    """Total fan operating time in hours."""

    _attr_translation_key = "operating_hours_fan"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    # A lifetime counter: it only goes up.
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_suggested_display_precision = 0
    _attr_icon = "mdi:fan-clock"

    def __init__(self, coordinator: PurelineProCoordinator, entry: PurelineProConfigEntry) -> None:
        super().__init__(coordinator, entry, "sensor_operating_fan")

    @property
    def native_value(self) -> float | None:
        value = self.coordinator.data.get("fan_operating_minutes")
        return value / 60 if value is not None else None




class OperatingHoursLEDSensor(_BaseSensor):
    """Total LED operating time in hours."""

    _attr_translation_key = "operating_hours_led"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    # A lifetime counter: it only goes up.
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_suggested_display_precision = 0
    _attr_icon = "mdi:led-on"

    def __init__(self, coordinator: PurelineProCoordinator, entry: PurelineProConfigEntry) -> None:
        super().__init__(coordinator, entry, "sensor_operating_led")

    @property
    def native_value(self) -> float | None:
        value = self.coordinator.data.get("led_operating_minutes")
        return value / 60 if value is not None else None

