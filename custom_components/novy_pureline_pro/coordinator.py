"""Home Assistant coordinator wrapping the purelinepro_ble library."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Coroutine
from typing import Any

from homeassistant.components.bluetooth import (
    BluetoothCallbackMatcher,
    BluetoothChange,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
    async_ble_device_from_address,
    async_last_service_info,
    async_register_callback,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import CMD_HOOD_STATUS, CMD_FAN_STATE, CONF_ADDRESS, DOMAIN
from .purelinepro_ble import PurelineProClient
from .purelinepro_ble.const import HOOD_STATUS_CMDS

_LOGGER = logging.getLogger(__name__)

type PurelineProConfigEntry = ConfigEntry["PurelineProCoordinator"]

# Delayed Off: seconds between attempts to switch the fan off once the
# countdown has expired, and how long after the deadline to keep trying.
# Past that the fan is left alone: switching it off hours later would hit
# whoever is cooking by then.
AUTO_OFF_RETRY_S = 10
# Seconds between updates of the countdown shown by the Off Timer sensor,
# which counts in steps of 0.1 min. Updating every second would write a
# state, and a recorder row, 1800 times in a 30-minute countdown.
AUTO_OFF_TICK_S = 6
AUTO_OFF_GIVE_UP_S = 3600


def auto_off_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Storage of the Delayed Off deadline of one config entry."""
    return Store(hass, 1, f"{DOMAIN}.{entry_id}.auto_off")


class PurelineProCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Thin HA coordinator that owns a PurelineProClient and distributes state.

    BLE device tracking strategy
    -----------------------------
    Rather than calling ``async_ble_device_from_address`` at every connect
    attempt (which fails when the device has not recently advertised), the
    coordinator registers a persistent Bluetooth callback.  Each time HA's
    scanner sees an advertisement from the hood, the callback fires and:

    * updates ``_ble_device`` with a fresh BLEDevice (including the correct
      adapter / proxy path for ``bleak_retry_connector``), and
    * triggers ``client.connect()`` if we are currently disconnected.

    The callback is unregistered automatically when the config entry is
    unloaded via ``entry.async_on_unload``.

    Lifecycle
    ---------
    Every task (the client's poll and reconnect loops, connects triggered by
    an advertisement, the Delayed Off countdown) is a background task of the
    config entry, so Home Assistant cancels them when the entry unloads or
    its setup fails. The BLE link is closed by ``disconnect``, registered
    with ``entry.async_on_unload`` and for the Home Assistant stop event.
    """

    config_entry: PurelineProConfigEntry

    def __init__(self, hass: HomeAssistant, entry: PurelineProConfigEntry) -> None:
        super().__init__(hass, _LOGGER, name=DOMAIN, config_entry=entry)
        self._address: str = entry.data[CONF_ADDRESS]
        self.data: dict[str, Any] = {}
        self._ble_device: Any = None  # BLEDevice, kept fresh by BT callback

        self._client: PurelineProClient = PurelineProClient(
            address=self._address,
            on_state_update=self._on_state_update,
            on_disconnect=self._on_disconnect,
            ble_device_factory=self._get_ble_device,
            task_factory=self._create_background_task,
        )

        # Software auto-off countdown (mirrors C++ auto_off_timer_).
        self._auto_off_task: asyncio.Task[None] | None = None
        # Fan speed the countdown runs at (the switch-off speed). A later
        # increase means someone wants the hood back at full strength (hood
        # buttons, app or HA), so the countdown is dropped instead of
        # switching the fan off under their hands.
        self._auto_off_speed: int | None = None
        # Wall-clock time (time.time()) the countdown ends; None when no
        # countdown is running. Stored on disk so it survives a restart.
        self._auto_off_deadline: float | None = None
        # True while the countdown itself switches the fan off.
        self._auto_off_switching: bool = False
        self._auto_off_store = auto_off_store(hass, entry.entry_id)

        # Firmware version last written to the device registry.
        self._device_firmware: str | None = None

    # ------------------------------------------------------------------
    # DataUpdateCoordinator hooks
    # ------------------------------------------------------------------

    async def _async_setup(self) -> None:
        """One-time setup called automatically on the first coordinator refresh."""
        _LOGGER.info("Setting up Pureline Pro %s", self._address)

        # Close the BLE link when the entry unloads, when its setup fails
        # further on, and when Home Assistant stops (entries are not unloaded
        # then). Registered first on purpose: unload callbacks run in reverse
        # order, so the advertisement callback below is gone before the link
        # closes and cannot start a new connect meanwhile.
        self.config_entry.async_on_unload(self.disconnect)
        self.config_entry.async_on_unload(
            self.hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STOP, self._async_on_hass_stop
            )
        )
        
        # Seed from HA's BT cache — try connectable first, then any advertisement.
        # Do NOT block here waiting for an advertisement: config-entry setup must
        # return promptly.  Connecting (with retries) happens in the background
        # via the poll loop and the advertisement callback registered below.
        self._ble_device = async_ble_device_from_address(
            self.hass, self._address, connectable=True
        ) or async_ble_device_from_address(
            self.hass, self._address, connectable=False
        )

        if self._ble_device:
            _LOGGER.info(
                "BT cache hit for %s on setup (connectable=%s)",
                self._address,
                getattr(self._ble_device, "connectable", "?"),
            )
        else:
            # Log what devices HA *can* see to help diagnose range / adapter issues
            last = async_last_service_info(self.hass, self._address, connectable=False)
            if last:
                _LOGGER.info(
                    "Device %s last seen at %s (rssi=%d) — not currently in cache",
                    self._address,
                    last.advertisement.local_name or last.name,
                    last.rssi,
                )
            else:
                # Debug only: at startup the hood is often not advertised yet.
                # A lasting outage is logged by the client after 5 minutes.
                _LOGGER.debug(
                    "Device %s not found in HA Bluetooth registry at all. "
                    "Make sure the hood is powered on and the HA Bluetooth "
                    "integration (or an ESPHome BT proxy) can reach it. "
                    "The integration will connect automatically once an "
                    "advertisement is received.",
                    self._address,
                )

        # Register a persistent callback — NOT restricted to connectable=True so
        # we catch the device even when it sends non-connectable advertisements.
        # HA calls it immediately if the device is already in the cache.
        cancel = async_register_callback(
            self.hass,
            self._on_bt_advertisement,
            BluetoothCallbackMatcher(address=self._address),
            BluetoothScanningMode.ACTIVE,
        )
        self.config_entry.async_on_unload(cancel)
        
        await self._async_restore_auto_off()

        # Start the polling loop (connects as soon as BLEDevice becomes available)
        await self._client.start_polling()

    async def _async_update_data(self) -> dict[str, Any]:
        """Return cached state — all updates arrive as BLE push notifications."""
        return self.data

    # ------------------------------------------------------------------
    # Bluetooth advertisement callback
    # ------------------------------------------------------------------

    @callback
    def _on_bt_advertisement(
        self,
        service_info: BluetoothServiceInfoBleak,
        change: BluetoothChange,
    ) -> None:
        """Called by HA whenever the hood sends a BLE advertisement.

        Keeps _ble_device up-to-date (the BLEDevice carries the adapter /
        proxy path needed by bleak_retry_connector) and triggers a connect
        attempt if we are currently disconnected.
        """
        self._ble_device = service_info.device
        _LOGGER.debug(
            "Advertisement from %s  rssi=%d  connectable=%s  connected=%s",
            service_info.address,
            service_info.rssi,
            service_info.connectable,
            self._client.is_connected,
        )
        # Only attempt to connect when we have a connectable device
        if not self._client.is_connected and service_info.connectable and self._client.can_attempt_connect():
            self._create_background_task(
                self._connect_quietly(), f"purelinepro_connect_{self._address}"
            )

    def _create_background_task(
        self, coro: Coroutine[Any, Any, None], name: str
    ) -> asyncio.Task[None]:
        """Create a task that ends with the config entry.

        Does not hold up the startup of Home Assistant and is cancelled when
        the entry unloads. Also handed to the BLE client for its own loops.
        """
        return self.config_entry.async_create_background_task(
            self.hass, coro, name, eager_start=False
        )

    async def _async_on_hass_stop(self, _event: Event) -> None:
        """Release the hood when Home Assistant stops."""
        await self.disconnect()

    async def _connect_quietly(self) -> None:
        """Connect from an advertisement; a failure is the client's to log.

        The client notes every failed attempt and logs the outage once it has
        lasted; without this wrapper the exception would surface as an
        unretrieved task error on every advertisement-triggered attempt.
        """
        try:
            await self._client.connect()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Connect on advertisement failed: %s", err)

    # ------------------------------------------------------------------
    # Public helpers used by entity platforms
    # ------------------------------------------------------------------

    def _get_ble_device(self) -> Any:
        """Return the most recently seen BLEDevice (for bleak_retry_connector).

        Falls back to HA's BT cache (both connectable and non-connectable) when
        the advertisement callback has not yet fired.
        """
        if self._ble_device is None:
            # Prefer connectable advertisement; fall back to any advertisement
            self._ble_device = async_ble_device_from_address(
                self.hass, self._address, connectable=True
            ) or async_ble_device_from_address(
                self.hass, self._address, connectable=False
            )
        return self._ble_device

    @property
    def available(self) -> bool:
        """Return True when the BLE link is established."""
        return self._client.is_connected

    async def disconnect(self) -> None:
        """Disconnect BLE and stop the software auto-off countdown task.

        The stored deadline is kept: the countdown resumes when the entry is
        set up again (reload, restart of Home Assistant).

        Nothing here may await before the client's disconnect() is entered:
        on unload Home Assistant cancels the entry's tasks right after this
        coroutine reaches its first await, and the client must be closed by
        then (see PurelineProClient.disconnect).
        """
        self._stop_auto_off_task()
        await self._client.disconnect()

    async def send_command(
        self, cmd_id: int, *args: int, reply_optional: bool = False
    ) -> None:
        """Forward an entity command to the hood; raise when it fails.

        A failure reaches the caller as a HomeAssistantError, so the UI and
        automations see that the hood did not get the command.

        A failed status request (400/402/403/404) is the exception: entities
        send one after their command only to update faster, and the poll loop
        asks again within seconds. It is logged at debug level only.

        Args:
            reply_optional: The hood may not answer this command; a missing
                reply is then not an error.
        """
        if cmd_id in HOOD_STATUS_CMDS:
            try:
                await self._client.send_command(cmd_id, *args)
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Status request %d failed: %s", cmd_id, err)
            return
        if not self._client.is_connected:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="not_connected"
            )
        try:
            await self._client.send_command(cmd_id, *args)
        except TimeoutError as err:
            if not reply_optional:
                raise self._command_error(cmd_id, err) from err
            _LOGGER.debug("No reply to command %d (none required)", cmd_id)
        except Exception as err:
            raise self._command_error(cmd_id, err) from err

    @staticmethod
    def _command_error(cmd_id: int, err: Exception) -> HomeAssistantError:
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="send_command_failed",
            translation_placeholders={"command": str(cmd_id), "error": str(err)},
        )

    async def async_send_raw_command(self, cmd_id: int, *args: int) -> dict[str, Any] | None:
        """Forward a command, return the hood's reply, raise on failure.

        Used by the ``send_command`` service, which hands the reply back to
        its caller and also reports a failed status request.
        """
        try:
            return await self._client.send_command(cmd_id, *args)
        except Exception as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="send_command_failed",
                translation_placeholders={"command": str(cmd_id), "error": str(err)},
            ) from err

    # ------------------------------------------------------------------
    # Callbacks from PurelineProClient
    # ------------------------------------------------------------------

    def _on_state_update(self, state: dict[str, Any]) -> None:
        """Merge incoming state and notify all HA entities."""
        previous_speed = self.data.get("fan_speed")
        self.data.update(state)
        firmware = state.get("firmware_version")
        if firmware and firmware != self._device_firmware:
            self._update_device_firmware(firmware)
        # Cancel software auto-off if the hood's own stop-timer became active
        # (C++ comment: "we can not have 2 timers running"), if the fan has
        # been turned off by other means, or if the fan speed was raised
        # above the countdown speed: whoever did that (hood buttons, app, HA)
        # wants the hood running, the countdown must not switch it off.
        if (
            self._auto_off_task
            and not self._auto_off_task.done()
            and not self._auto_off_switching
        ):
            device_timer_active = state.get("stopping") and state.get("timer_seconds", 0) > 0
            fan_is_off = state.get("fan_state") is False
            # A real increase versus the last known speed is required: the
            # first status packet after the Delayed Off button may still
            # carry the pre-countdown (higher) speed, and that must not
            # cancel the countdown it belongs to. Without a last known speed
            # (first packet of a countdown restored after a restart) any
            # speed above the countdown speed means it was raised meanwhile.
            new_speed = state.get("fan_speed")
            speed_raised = (
                new_speed is not None
                and self._auto_off_speed is not None
                and (previous_speed is None or new_speed > previous_speed)
                and new_speed > self._auto_off_speed
            )
            if device_timer_active or fan_is_off or speed_raised:
                self._cancel_auto_off(
                    f"device_timer={device_timer_active} fan_off={fan_is_off} "
                    f"speed_raised={speed_raised} ({previous_speed}->{new_speed})"
                )
        self.async_set_updated_data(self.data)

    def _update_device_firmware(self, firmware: str) -> None:
        """Show the hood's firmware version on its device page.

        The version comes with the 402 status packet, usually after the
        entities, and with them the device, have been created.
        """
        registry = dr.async_get(self.hass)
        entry_id = self.config_entry.entry_id
        # Looked up through the config entry: async_get_device is deprecated
        # and its replacements do not exist in older Home Assistant versions.
        device = next(
            (
                entry
                for entry in dr.async_entries_for_config_entry(registry, entry_id)
                if (DOMAIN, entry_id) in entry.identifiers
            ),
            None,
        )
        if device is None:
            # Not registered yet: build_device_info supplies the version
            # when the entities are added.
            return
        if device.sw_version != firmware:
            registry.async_update_device(device.id, sw_version=firmware)
        self._device_firmware = firmware

    @property
    def delayed_off_countdown_running(self) -> bool:
        """True while the software countdown of the Delayed Off button runs.

        Known without the hood: the countdown runs in Home Assistant.
        """
        return self._auto_off_deadline is not None

    @property
    def delayed_off_active(self) -> bool:
        """True while a countdown is running that ends with the fan off.

        That is the software countdown of the Delayed Off button, from the
        button press until the fan is off (also while switching off is
        being retried), or the hood's own stop timer. Raising the fan speed
        ends the software countdown, and with it this.
        """
        if self._auto_off_deadline is not None:
            return True
        return bool(
            self.data.get("stopping") and self.data.get("timer_seconds", 0) > 0
        )

    def start_auto_off(self, duration_seconds: int, speed: int | None = None) -> None:
        """Start (or restart) the software delayed-off countdown.

        Runs a background task that updates
        ``coordinator.data["auto_off_seconds"]`` every 6 seconds so the Off Timer
        sensor shows the remaining time, and turns the fan off when it expires.
        The deadline is stored on disk, so the countdown survives a reload of
        the entry and a restart of Home Assistant.

        Args:
            duration_seconds: Countdown length (300 s normally, 1800 s in
                recirculate mode — matches C++ 5 / 30 min logic).
            speed: Fan speed the countdown runs at. A later increase above
                it cancels the countdown (see ``_on_state_update``). None
                keeps the old behaviour: only fan-off or the device timer
                cancel it.
        """
        self._stop_auto_off_task()
        self._auto_off_speed = speed
        self._auto_off_deadline = time.time() + duration_seconds
        self._save_auto_off()
        self._start_auto_off_task()

    def _start_auto_off_task(self) -> None:
        """Run the countdown as a task that ends with the config entry."""
        self._auto_off_task = self.config_entry.async_create_background_task(
            self.hass,
            self._auto_off_run(),
            name=f"purelinepro_auto_off_{self._address}",
        )

    def _stop_auto_off_task(self) -> None:
        """Stop the countdown task; the stored deadline is left alone."""
        if self._auto_off_task and not self._auto_off_task.done():
            self._auto_off_task.cancel()
        self._auto_off_task = None

    def _cancel_auto_off(self, reason: str) -> None:
        """Drop a running software countdown, if any, without touching the fan."""
        if self._auto_off_deadline is not None:
            _LOGGER.debug("Auto-off cancelled (%s)", reason)
        self._stop_auto_off_task()
        self._clear_auto_off()

    def _clear_auto_off(self) -> None:
        """Forget the countdown, in memory and on disk."""
        self._auto_off_deadline = None
        self._auto_off_speed = None
        self._save_auto_off()
        self.data["auto_off_seconds"] = 0

    def _save_auto_off(self) -> None:
        self._auto_off_store.async_delay_save(self._auto_off_store_data, 1)

    def _auto_off_store_data(self) -> dict[str, Any]:
        if self._auto_off_deadline is None:
            return {}
        return {"deadline": self._auto_off_deadline, "speed": self._auto_off_speed}

    async def _async_restore_auto_off(self) -> None:
        """Pick up a countdown that was running when the entry was unloaded."""
        stored = await self._auto_off_store.async_load()
        if not stored or stored.get("deadline") is None:
            return
        deadline = float(stored["deadline"])
        if time.time() >= deadline + AUTO_OFF_GIVE_UP_S:
            _LOGGER.warning(
                "Delayed Off of %s expired more than %d min ago while Home "
                "Assistant was not running; the fan is left as it is",
                self._address, AUTO_OFF_GIVE_UP_S // 60,
            )
            self._save_auto_off()  # deadline is None: clears the stored one
            return
        self._auto_off_deadline = deadline
        self._auto_off_speed = stored.get("speed")
        _LOGGER.debug(
            "Restored Delayed Off countdown, %d s left",
            max(0, deadline - time.time()),
        )
        self._start_auto_off_task()

    async def _auto_off_run(self) -> None:
        """Count down to the deadline, then switch the fan off.

        Switching off is retried until the hood confirms it: the BLE link
        drops regularly, and a single lost command would leave the fan
        running for good.
        """
        deadline = self._auto_off_deadline
        if deadline is None:
            return
        while (remaining := deadline - time.time()) > 0:
            self.data["auto_off_seconds"] = math.ceil(remaining)
            self.async_set_updated_data(self.data)
            # Sleep to the next multiple of the tick, so the steps stay
            # aligned for a countdown of any length (also a restored one).
            await asyncio.sleep(remaining % AUTO_OFF_TICK_S or AUTO_OFF_TICK_S)
        self.data["auto_off_seconds"] = 0
        self.async_set_updated_data(self.data)

        _LOGGER.info("Auto-off timer expired — turning fan off")
        while not await self._auto_off_switch_off():
            if time.time() >= deadline + AUTO_OFF_GIVE_UP_S:
                _LOGGER.warning(
                    "Delayed Off of %s: the fan could not be switched off "
                    "within %d min after the countdown, giving up",
                    self._address, AUTO_OFF_GIVE_UP_S // 60,
                )
                break
            await asyncio.sleep(AUTO_OFF_RETRY_S)
        self._auto_off_task = None
        self._clear_auto_off()
        self.async_set_updated_data(self.data)

    async def _auto_off_switch_off(self) -> bool:
        """Switch the fan off; return True when nothing is left to do."""
        if not self._client.is_connected:
            return False
        try:
            # Fresh state first: the link may have been down (or Home
            # Assistant restarted) since the last status packet. This runs
            # through _on_state_update, which cancels the countdown, and with
            # it this task, when the fan is off or was turned up.
            await self._client.send_command(CMD_HOOD_STATUS, 0)
            if self._auto_off_deadline is None:
                return True  # cancelled by that status packet
            if not self.data.get("fan_state"):
                return True
            speed = self.data.get("fan_speed")
            if (
                self._auto_off_speed is not None
                and speed is not None
                and speed > self._auto_off_speed
            ):
                _LOGGER.debug(
                    "Auto-off skipped: fan at %s, above countdown speed %s",
                    speed, self._auto_off_speed,
                )
                return True
            # Our own fan-off must not count as "switched off by other means".
            self._auto_off_switching = True
            await self._client.send_command(CMD_FAN_STATE, 1, 0)
            await self._client.send_command(CMD_HOOD_STATUS, 0)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Auto-off: switching the fan off failed, retrying: %s", err)
            return False
        finally:
            self._auto_off_switching = False
        return self.data.get("fan_state") is False

    def _on_disconnect(self) -> None:
        _LOGGER.debug("Pureline Pro %s disconnected", self._address)
        # No status packet arrives while the link is down, so nothing else
        # would make the entities write their state: tell them now, so they
        # turn unavailable instead of showing the last known state.
        self.async_update_listeners()
        # PurelineProClient handles automatic reconnect; _on_bt_advertisement
        # will re-seed _ble_device when the hood starts advertising again.
