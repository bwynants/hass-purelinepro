"""Novy Pureline Pro Home Assistant integration."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .card import async_setup_card
from .const import DOMAIN, PLATFORMS
from .coordinator import (
    PurelineProConfigEntry,
    PurelineProCoordinator,
    auto_off_store,
)
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register services and the card; config entries are set up separately."""
    async_setup_services(hass)
    await async_setup_card(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: PurelineProConfigEntry) -> bool:
    """Set up Pureline Pro from a config entry."""
    coordinator = PurelineProCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: PurelineProConfigEntry) -> bool:
    """Unload a config entry.

    The BLE link is closed by the coordinator's unload callback, which runs
    once this returns True.
    """
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: PurelineProConfigEntry) -> None:
    """Delete the stored Delayed Off countdown together with the entry."""
    await auto_off_store(hass, entry.entry_id).async_remove()
