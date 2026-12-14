"""Shared entity helpers for the Novy Pureline Pro integration."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo

from .const import CONF_ADDRESS, DOMAIN

if TYPE_CHECKING:
    from .coordinator import PurelineProConfigEntry


def build_device_info(entry: PurelineProConfigEntry) -> DeviceInfo:
    """Return the DeviceInfo shared by every Pureline Pro entity.

    All platforms expose a single logical device, so they register under the
    same identifier and metadata.

    The firmware version is included when the hood has reported it already;
    the coordinator writes it to the device registry when it arrives or
    changes later (see PurelineProCoordinator._update_device_firmware).
    """
    info = DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        connections={(CONNECTION_BLUETOOTH, entry.data[CONF_ADDRESS])},
        name="Novy Pureline Pro",
        manufacturer="Novy",
        model="Pureline Pro",
    )
    # Only when known: an explicit None would wipe the stored version on
    # every start, until the hood reports it again.
    if firmware := entry.runtime_data.data.get("firmware_version"):
        info["sw_version"] = firmware
    return info
