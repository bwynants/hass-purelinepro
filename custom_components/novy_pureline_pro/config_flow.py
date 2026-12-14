"""Config flow for Novy Pureline Pro integration."""

from __future__ import annotations

import re
from typing import Any

import voluptuous as vol

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_AMBI_ON_DELAYED_OFF,
    DEFAULT_AMBI_ON_DELAYED_OFF,
    UART_SERVICE_UUID,
)

# Sentinel value used in the device-picker to route to manual MAC entry.
# It is also the translation key of that option (selector.device.options in
# the translation files), so it has to be a valid key: lower case, no leading
# or trailing underscore.
_MANUAL_MAC_KEY = "manual"


def _is_valid_mac(address: str) -> bool:
    return bool(re.match(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$", address))


# The Novy Cloud hood advertises the truncated name "Clou" together with this
# Nordic buttonless-DFU service UUID, not a "Pureline…" name.  The name alone
# is too short to be proof, so both are required.  manifest.json has the same
# pair as a discovery matcher.
_CLOUD_NAME_PREFIX = "clou"
_CLOUD_SERVICE_UUID = "8ec90001-f315-4f60-9fb8-838830daea50"


def _is_pureline_device(info: BluetoothServiceInfoBleak) -> bool:
    """Return True if the advertisement is from a supported Novy hood.

    A Pureline Pro is recognised by its advertised name, a Novy Cloud by its
    name plus its DFU service UUID.  The Nordic UART Service UUID is not
    proof: many unrelated BLE devices offer that service.
    """
    name = (info.name or "").lower()
    if name.startswith("pureline"):
        return True
    return name.startswith(_CLOUD_NAME_PREFIX) and _CLOUD_SERVICE_UUID in (
        s.lower() for s in info.service_uuids
    )


def _has_uart_service(info: BluetoothServiceInfoBleak) -> bool:
    """Return True if the device advertises the Nordic UART Service."""
    return UART_SERVICE_UUID.lower() in (s.lower() for s in info.service_uuids)


def _device_label(info: BluetoothServiceInfoBleak) -> str:
    """Human-readable label for a discovered BLE device."""
    name = info.name or "Pureline Pro"
    return f"{name} ({info.address})"


class PurelineProConfigFlow(ConfigFlow, domain="novy_pureline_pro"):
    """Handle a config flow for Novy Pureline Pro.

    Discovery path (automatic):
        HA sees a hood's advertisement (see manifest.json) → async_step_bluetooth
        → async_step_bluetooth_confirm → entry created.

    Manual path (user clicks "Add integration"):
        async_step_user scans HA's BT cache for matching devices and shows
        a picker.  If none are found the user can enter a MAC address directly
        via async_step_manual.
    """

    VERSION = 1

    def __init__(self) -> None:
        self._discovered_address: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> PurelineProOptionsFlow:
        """Return the options flow (Configure button on the integration)."""
        return PurelineProOptionsFlow()

    # ------------------------------------------------------------------
    # Automatic Bluetooth discovery (passive, triggered by HA)
    # ------------------------------------------------------------------

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Called by HA when a matching device is seen in BLE advertisements."""
        # Extra guard on top of the name matcher in manifest.json.
        if not _is_pureline_device(discovery_info):
            return self.async_abort(reason="not_supported")

        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured(
            updates={CONF_ADDRESS: discovery_info.address}
        )
        self._discovered_address = discovery_info.address
        self.context["title_placeholders"] = {
            "name": discovery_info.name or discovery_info.address
        }
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask the user to confirm the auto-discovered device."""
        if user_input is not None:
            return self.async_create_entry(
                title=f"Pureline Pro ({self._discovered_address})",
                data={CONF_ADDRESS: self._discovered_address},
            )
        # No fields: mark the step as a plain confirmation for the frontend.
        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={
                "name": self.context.get("title_placeholders", {}).get(
                    "name", self._discovered_address
                ),
                "address": self._discovered_address,
            },
        )

    # ------------------------------------------------------------------
    # User-initiated flow: show discovered devices or fall back to manual
    # ------------------------------------------------------------------

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show a picker of nearby Pureline Pro devices.

        Reads HA's Bluetooth advertisement cache (no active scan started here;
        HA's BT scanner runs continuously in the background).  Devices that
        are already configured are excluded.  If no candidates are found the
        flow jumps directly to manual MAC entry.
        """
        already_configured: set[str] = {
            entry.data[CONF_ADDRESS]
            for entry in self._async_current_entries(include_ignore=False)
            if CONF_ADDRESS in entry.data
        }

        candidates: dict[str, str] = {
            info.address: _device_label(info)
            for info in async_discovered_service_info(self.hass, connectable=True)
            # Wider than automatic discovery: the user picks, and the label
            # shows the advertised name, so a hood advertising another name
            # can still be chosen here.
            if (_is_pureline_device(info) or _has_uart_service(info))
            and info.address not in already_configured
        }

        if not candidates:
            # Nothing in the BT cache — go straight to manual entry
            return await self.async_step_manual()

        # The devices found, plus an option that routes to manual MAC entry.
        # That option is translated through translation_key; its label here
        # is the fallback for languages without a translation.
        device_selector = SelectSelector(
            SelectSelectorConfig(
                options=[
                    *(
                        SelectOptionDict(value=address, label=label)
                        for address, label in candidates.items()
                    ),
                    SelectOptionDict(
                        value=_MANUAL_MAC_KEY, label="Enter MAC address manually…"
                    ),
                ],
                mode=SelectSelectorMode.DROPDOWN,
                translation_key="device",
            )
        )

        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            if address == _MANUAL_MAC_KEY:
                return await self.async_step_manual()

            await self.async_set_unique_id(address)
            self._abort_if_unique_id_configured(updates={CONF_ADDRESS: address})
            return self.async_create_entry(
                title=f"Pureline Pro ({address})",
                data={CONF_ADDRESS: address},
            )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): device_selector}),
        )

    # ------------------------------------------------------------------
    # Manual MAC address entry (fallback / advanced)
    # ------------------------------------------------------------------

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow the user to type a Bluetooth MAC address directly."""
        errors: dict[str, str] = {}

        if user_input is not None:
            address = user_input[CONF_ADDRESS].strip().upper()
            if not _is_valid_mac(address):
                errors[CONF_ADDRESS] = "invalid_mac"
            else:
                await self.async_set_unique_id(address)
                self._abort_if_unique_id_configured(updates={CONF_ADDRESS: address})
                return self.async_create_entry(
                    title=f"Pureline Pro ({address})",
                    data={CONF_ADDRESS: address},
                )

        return self.async_show_form(
            step_id="manual",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): str}),
            errors=errors,
        )


class PurelineProOptionsFlow(OptionsFlow):
    """Options: behaviour toggles that do not need a reload.

    The entities read ``entry.options`` at the moment they act, so saving the
    form is enough; the entry is not reloaded.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_AMBI_ON_DELAYED_OFF,
                        default=self.config_entry.options.get(
                            CONF_AMBI_ON_DELAYED_OFF, DEFAULT_AMBI_ON_DELAYED_OFF
                        ),
                    ): bool,
                }
            ),
        )
