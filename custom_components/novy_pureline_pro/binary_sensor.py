"""Binary sensor platform for Novy Pureline Pro."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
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
    async_add_entities([
        CleanGreaseFilterSensor(entry.runtime_data, entry),
        DelayedOffActiveSensor(entry.runtime_data, entry),
    ])


class _BasePurelineBinarySensor(
    CoordinatorEntity["PurelineProCoordinator"], BinarySensorEntity
):
    """Shared base for Pureline Pro binary sensors."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, coordinator: "PurelineProCoordinator", entry: "PurelineProConfigEntry"
    ) -> None:
        super().__init__(coordinator)
        self._attr_device_info = build_device_info(entry)

    @property
    def available(self) -> bool:
        return self.coordinator.available


class CleanGreaseFilterSensor(_BasePurelineBinarySensor):
    """Binary sensor that indicates when the grease filter needs cleaning."""

    _attr_translation_key = "clean_grease_filter"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_icon = "mdi:filter-remove"

    def __init__(
        self, coordinator: "PurelineProCoordinator", entry: "PurelineProConfigEntry"
    ) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_clean_grease"

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.get("grease_dirty")



class DelayedOffActiveSensor(_BasePurelineBinarySensor):
    """On while a countdown is running that ends with the fan off.

    Lets an automation tell the two ways a Delayed Off ends apart without
    guessing from the Off Timer and the fan speed: this sensor off with
    the fan off means the countdown ran out, off with the fan still on
    means it was cancelled (the fan speed was raised).
    """

    _attr_translation_key = "delayed_off_active"
    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_entity_category = None
    _attr_icon = "mdi:timer-off-outline"

    def __init__(
        self, coordinator: "PurelineProCoordinator", entry: "PurelineProConfigEntry"
    ) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_delayed_off_active"

    @property
    def available(self) -> bool:
        # The software countdown runs in Home Assistant, so its state is
        # known while the link is down. Staying available then keeps the
        # change from on to off in one step, which is what automations
        # trigger on; through "unavailable" they would miss the end.
        return (
            self.coordinator.delayed_off_countdown_running
            or self.coordinator.available
        )

    @property
    def is_on(self) -> bool:
        return self.coordinator.delayed_off_active
