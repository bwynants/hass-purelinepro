"""Pure async BLE client for Novy Pureline Pro (no Home Assistant dependency)."""

from __future__ import annotations

import asyncio
import logging
import struct
from collections.abc import Callable, Coroutine
from typing import Any

from .const import (
    CMD_HOOD_STATUS,
    CMD_HOOD_STATUS_402,
    CMD_HOOD_STATUS_403,
    CMD_HOOD_STATUS_404,
    HOOD_STATUS_CMDS,
    PACKET_400_SIZE,
    RECONNECT_DELAY_S,
    REQUEST_TIMEOUT_S,
    RESYNC_DRAIN_S,
    UART_RX_CHAR_UUID,
    UART_TX_CHAR_UUID,
)
from .models import Packet400, Packet402, Packet403, Packet404

_LOGGER = logging.getLogger(__name__)

# Callback type: receives a dict of state-key -> value updates
StateCallback = Callable[[dict[str, Any]], None]

# Factory that returns an up-to-date BLEDevice (or None). Provided by the HA
# coordinator so that every connect() attempt uses the best available backend.
BLEDeviceFactory = Callable[[], Any]  # Returns bleak.backends.device.BLEDevice | None

# Creates the client's background tasks (poll loop, reconnect loop) from a
# coroutine and a task name. Lets the owner tie them to its own lifecycle:
# the HA coordinator makes them config entry tasks, cancelled on unload.
TaskFactory = Callable[[Coroutine[Any, Any, None], str], "asyncio.Task[None]"]


def _create_task(coro: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
    return asyncio.create_task(coro, name=name)

# Seconds between polls: request the main status packet (400) every 3s.
_STATUS_CYCLE_SLEEP = 3
# Every Nth poll (~30s) also refresh the slow-changing extended status (402/403/404).
_STATUS_CYCLE_INTERVAL = 10

# A connection problem is only logged once the hood has been unreachable this
# long. BLE links through a proxy drop and come back within seconds many times
# a day; logging every failed attempt buried the log in warnings (119 in ten
# minutes while the hood was off). Shorter outages are logged at debug level.
CONNECTION_PROBLEM_LOG_DELAY_S = 300

_STATUS_CYCLE_EXTRA_CMDS = [CMD_HOOD_STATUS, CMD_HOOD_STATUS_402, CMD_HOOD_STATUS_403, CMD_HOOD_STATUS_404]

class PurelineProClient:
    """Async BLE protocol client for the Novy Pureline Pro extractor hood.

    Manages the BLE connection and Nordic UART Service (NUS) communication.
    Parsed state is delivered via the ``on_state_update`` callback as a dict
    of state-key/value pairs that change on each received packet.

    All public methods are coroutines and must be awaited inside an
    already-running asyncio event loop.

    Args:
        address: Bluetooth MAC address of the hood (e.g. ``"AA:BB:CC:DD:EE:FF"``).
        on_state_update: Called synchronously whenever new state arrives.
        on_disconnect: Optional callback invoked on unexpected disconnection.
        ble_device_factory: Optional callable returning a BLEDevice for the
            current address; used with ``bleak_retry_connector`` when running
            inside Home Assistant.
        task_factory: Optional callable that creates the client's background
            tasks; plain ``asyncio.create_task`` when omitted.

    The tasks may be cancelled from outside (Home Assistant does so when the
    config entry unloads). Call ``disconnect()`` as well: cancelling the tasks
    alone leaves the BLE link open.
    """

    def __init__(
        self,
        address: str,
        on_state_update: StateCallback,
        on_disconnect: Callable[[], None] | None = None,
        ble_device_factory: BLEDeviceFactory | None = None,
        task_factory: TaskFactory | None = None,
    ) -> None:
        self._address = address
        self._on_state_update = on_state_update
        self._on_disconnect_cb = on_disconnect
        self._ble_device_factory = ble_device_factory
        self._task_factory: TaskFactory = task_factory or _create_task

        self._client: Any = None  # BleakClient at runtime
        self._poll_task: asyncio.Task[None] | None = None
        self._reconnect_task: asyncio.Task[None] | None = None
        
        self._last_connect_attempt: float = 0.0
        # Loop time of the first failed connect attempt of the current outage
        # (None while connected), and whether that outage has been logged.
        self._down_since: float | None = None
        self._down_logged: bool = False
        # The same for a hood that is connected but does not answer the
        # status poll: loop time of the first failed poll, and whether the
        # problem has been logged.
        self._poll_failing_since: float | None = None
        self._poll_failure_logged: bool = False
        self._connect_cooldown = 8.0   # seconds

        self.fast_count : int = 0

        # Guards against concurrent connect() calls (e.g. reconnect loop +
        # coordinator BT-advertisement callback racing each other).
        self._connecting: bool = False

        # Set by disconnect(): the link is being taken down on purpose, so the
        # disconnected callback must not reconnect and a connect attempt that
        # is still in flight must give its connection back. start_polling()
        # clears it again.
        self._closed: bool = False

        # Tracks which extended-status command (402/403/404) is in-flight so
        # _handle_notification can disambiguate Packet402 vs Packet404 (both
        # happen to be 20 bytes).
        self._pending_status_cmd: int | None = None

        # we should not start sending commands until the notification subscription is active, otherwise the device drops them on the floor and we get out of sync with pending_count
        self._notification_active : bool = False

        # Counts entity commands or status request sent but not yet ACK-ed by the device.
        # so we never overlap commands with cmds or status polls.
        self._response_future: asyncio.Future | None = None

        # Reply stream resynchronisation (see send_command). After a timeout
        # the late reply may still arrive and would be taken for the reply to
        # the next command; replies carry no request id.
        self._resync_needed: bool = False   # send a marker request first
        self._resync_drain: bool = False    # a 400 timed out: also drain after the marker
        self._strict_reply: bool = False    # the marker request is waiting
        self._draining: bool = False        # listening for a second 400 reply

        # Serialises all GATT writes — prevents concurrent TX from poll loop
        # and command handlers racing each other and overwhelming the BLE proxy.
        self._send_command_lock: asyncio.Lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def is_connected(self) -> bool:
        """Return True when the BLE link is established."""
        return self._client is not None and self._client.is_connected

    async def connect(self) -> None:
        """Open the BLE connection and subscribe to NUS notifications.

        Guards against concurrent calls: if a connect attempt is already in
        progress the second caller waits for it to finish rather than returning
        immediately, so callers always see a settled is_connected state.

        A failure is noted for the outage log (see _note_connect_failure) and
        re-raised; callers log it at debug level only.
        """
        _LOGGER.debug("connect() Pureline Pro")
        if self._closed:
            raise RuntimeError("Client is closed — call start_polling() to reopen")
        if self.is_connected:
            _LOGGER.debug("connect() called but already connected — skipping")
            return
        if self._connecting:
            # Another coroutine is mid-connect — wait for it to settle.
            _LOGGER.debug("connect() waiting for in-progress connect to settle")
            while self._connecting and not self.is_connected:
                await asyncio.sleep(0.2)
            # If that attempt succeeded we're done; otherwise fall through and
            # try again ourselves.
            if self.is_connected:
                _LOGGER.debug("connect() settled — already connected")
                return
            _LOGGER.debug("connect() settled — not connected, retrying")

        self._connecting = True
        try:
            await self._do_connect()
        except Exception as err:
            self._note_connect_failure(err)
            raise
        finally:
            self._connecting = False
        self._note_connected()

    def _note_connect_failure(self, err: Exception) -> None:
        """Log a connection problem, but only once it has lasted a while."""
        now = asyncio.get_running_loop().time()
        if self._down_since is None:
            self._down_since = now
        down_for = now - self._down_since
        if not self._down_logged and down_for >= CONNECTION_PROBLEM_LOG_DELAY_S:
            self._down_logged = True
            _LOGGER.warning(
                "Pureline Pro %s unreachable for %d min, still retrying: %s",
                self._address, down_for // 60, err,
            )
        else:
            _LOGGER.debug("Connect to %s failed: %s", self._address, err)

    def _note_connected(self) -> None:
        """End the current outage; say so if it was logged."""
        if self._down_logged and self._down_since is not None:
            down_for = asyncio.get_running_loop().time() - self._down_since
            _LOGGER.warning(
                "Pureline Pro %s reachable again after %d min",
                self._address, down_for // 60,
            )
        self._down_since = None
        self._down_logged = False

    async def _do_connect(self) -> None:
        """Internal: perform the actual BLE connection."""
        self._last_connect_attempt = asyncio.get_running_loop().time()
        from bleak import BleakClient  # lazy — avoids blocking import at module load

        ble_device = self._ble_device_factory() if self._ble_device_factory else None

        if ble_device is not None:
            try:
                from bleak_retry_connector import establish_connection
                self._client = await establish_connection(
                    BleakClient,
                    ble_device,
                    self._address,
                    disconnected_callback=self._on_bleak_disconnected,
                )
            except ImportError:
                # Fallback if bleak_retry_connector not available (standalone use)
                self._client = BleakClient(
                    self._address,
                    disconnected_callback=self._on_bleak_disconnected,
                )
                await self._client.connect()
        elif self._ble_device_factory is not None:
            # Factory is set (HA context) but device is not currently visible.
            # Do NOT fall back to raw BleakClient — HA's BLE stack will reject it.
            raise RuntimeError(
                f"BLE device {self._address} not found in HA registry — "
                "ensure the hood is powered on and in range"
            )
        else:
            # Standalone (non-HA) use: connect directly by address
            self._client = BleakClient(
                self._address,
                disconnected_callback=self._on_bleak_disconnected,
            )
            await self._client.connect()

        # The link is up but not usable until the notification subscription
        # is active. If anything fails from here on, drop the link again:
        # a connected client without notifications would make connect() return
        # early ("already connected") while send_command() waits forever.
        try:
            if self._closed:
                raise RuntimeError("Client was closed while connecting")

            # Small settle delay: ESPHome BT proxies occasionally drop the link if
            # GATT operations start too quickly after the connection is established.
            await asyncio.sleep(0.5)

            if self._client is None:
                raise RuntimeError("Disconnected before the notification subscription")
            await self._client.start_notify(UART_TX_CHAR_UUID, self._on_notification)

            if self._closed:
                raise RuntimeError("Client was closed while connecting")
        except asyncio.CancelledError:
            # Whoever cancels this task is stopping the client: close the
            # link, and do not start a reconnect behind their back.
            await self._drop_connection(reconnect=False)
            raise
        except Exception:
            await self._drop_connection()
            raise

        _LOGGER.debug("Connected to Pureline Pro %s", self._address)
        self._notification_active = True
        self.fast_count = 0

    async def _drop_connection(self, reconnect: bool = True) -> None:
        """Close a link whose setup failed; by default a retry follows."""
        client = self._client
        # Detach first: the disconnected callback then sees the link as
        # already handled and leaves the decision to reconnect to this method.
        self._client = None
        self._notification_active = False
        if client is not None:
            try:
                await client.disconnect()
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Closing half-open connection failed: %s", err)
            # is_connected was briefly True: tell the owner it is not any more.
            if self._on_disconnect_cb:
                self._on_disconnect_cb()
        if reconnect:
            self._schedule_reconnect()

    async def disconnect(self) -> None:
        """Stop the polling loop and close the BLE connection.

        The client stays closed (no reconnects, connect() refused) until
        start_polling() is called again.
        """
        # Before anything else, and before the first await: closing the link
        # below fires the disconnected callback, which would otherwise start a
        # new reconnect task. Home Assistant also relies on it: on unload it
        # starts this coroutine, lets it run up to its first await and then
        # cancels the client's tasks, which must find the client closed.
        self._closed = True
        await self.stop_polling()
        client = self._client
        if client:
            try:
                await client.disconnect()
            except Exception:
                pass
            self._client = None
        self._notification_active = False
        self._fail_pending_command()
        # The disconnected callback runs while the link closes; make sure it
        # left no reconnect behind.
        if self._reconnect_task and not self._reconnect_task.done():
            self._reconnect_task.cancel()
        self._reconnect_task = None

    async def send_command(self, cmd_id: int, *args: int) -> dict[str, Any] | None:
        """Send an ASCII command frame: ``[cmd_id;arg1;arg2...]``

        Returns the decoded reply (see ``_handle_notification``) or ``None``.

        Serialised via a write lock so that concurrent callers (poll loop +
        entity command handlers) never overlap GATT writes.

        Args:
            cmd_id: Command identifier (see ``const`` module).
            *args:  Optional integer arguments.

        After a timeout the next call first sends a status request (400) to
        resynchronise the reply stream, so that a late reply to the timed-out
        command is not taken for the reply to the new one.

        Raises:
            BleakError: If the BLE write fails.
            RuntimeError: If not connected.
            TimeoutError: If no reply arrives in time (also when the
                resynchronising status request gets none).
            ConnectionError: If the link drops while waiting for the reply.
        """
        if not self.is_connected:
            raise RuntimeError("Not connected — call connect() first")

        while not self._notification_active:
            if not self.is_connected:
                raise RuntimeError("Disconnected while waiting for notification subscription")
            _LOGGER.debug("send_command waiting for notification subscription to become active")
            await asyncio.sleep(0.2)

        if args:
            frame = f"[{cmd_id};{';'.join(str(a) for a in args)}]"
        else:
            frame = f"[{cmd_id}]"

        async with self._send_command_lock:  # This enforces "at most 1 command"
            if self._resync_needed:
                # A reply to an earlier, timed-out command may still arrive.
                # A status request (400) goes out first as a marker: the hood
                # answers in order, so whatever comes before its 16-byte reply
                # is stale and is dropped (see _reply_acceptable).
                if cmd_id == CMD_HOOD_STATUS:
                    # This command is itself a usable marker.
                    return await self._transact(cmd_id, frame, marker=True)
                await self._transact(CMD_HOOD_STATUS, f"[{CMD_HOOD_STATUS};0]", marker=True)
            return await self._transact(cmd_id, frame)

    async def _transact(
        self, cmd_id: int, frame: str, marker: bool = False
    ) -> dict[str, Any] | None:
        """Write one frame and wait for its reply. Call with the send lock held.

        Args:
            marker: This is the status request that resynchronises the reply
                stream after a timeout; only its own 16-byte reply is accepted.
        """
        if self._response_future and not self._response_future.done():
            # This should never happen because of the lock, but safety first
            self._response_future.cancel()

        _LOGGER.debug("TX: %s%s", frame, " (resync)" if marker else "")
        if cmd_id in HOOD_STATUS_CMDS:
            self._pending_status_cmd = cmd_id
        self._strict_reply = marker

        # Create a new future for this command
        loop = asyncio.get_running_loop()
        self._response_future = loop.create_future()

        try:
            await self._client.write_gatt_char(UART_RX_CHAR_UUID, frame.encode(), response=False)

            # 200 ms gap between writes — the BLE proxy and device drop the
            # connection when writes arrive too quickly (observed at RSSI ≈ -80 dBm).
            await asyncio.sleep(0.2)

            # Wait for notification or timeout
            response = await asyncio.wait_for(self._response_future, REQUEST_TIMEOUT_S)

        except asyncio.TimeoutError:
            _LOGGER.debug("TX failed due to timeout for: %s", frame)
            # Clean up on timeout
            if self._response_future and not self._response_future.done():
                self._response_future.cancel()
            # The reply may still come, and would then be taken for the reply
            # to the next command: resynchronise before sending that one.
            self._resync_needed = True
            if cmd_id == CMD_HOOD_STATUS:
                self._resync_drain = True
            raise TimeoutError(
                f"Command '{frame}' timed out after {REQUEST_TIMEOUT_S}s"
            ) from None
        except Exception:
            _LOGGER.debug("TX failed for: %s", frame)
            if self._response_future and not self._response_future.done():
                self._response_future.cancel()
            raise
        finally:
            if cmd_id in HOOD_STATUS_CMDS:
                self._pending_status_cmd = None
            self._strict_reply = False
            future = self._response_future
            if future and future.done() and not future.cancelled():
                # Mark a disconnect error as seen when another error won.
                future.exception()
            self._response_future = None  # Clean up

        if marker:
            self._resync_needed = False
            if self._resync_drain:
                # The reply just accepted may have been the late reply to the
                # timed-out status request; the real one then follows right
                # behind. Take it in here (see _on_notification) so it does
                # not end up as the reply to the next command.
                self._resync_drain = False
                self._draining = True
                try:
                    await asyncio.sleep(RESYNC_DRAIN_S)
                finally:
                    self._draining = False

        return response


    async def start_polling(self) -> None:
        """Start the background polling loop (connects if not already connected)."""
        self._closed = False
        if self._poll_task and not self._poll_task.done():
            return
        self._poll_task = self._task_factory(
            self._poll_loop(), f"purelinepro_poll_{self._address}"
        )


    async def stop_polling(self) -> None:
        """Cancel the background polling loop and suppress further auto-reconnects."""
        # Cancel any pending reconnect before it can re-establish the connection.
        if self._reconnect_task and not self._reconnect_task.done():
            self._reconnect_task.cancel()
            try:
                await self._reconnect_task
            except asyncio.CancelledError:
                pass
        self._reconnect_task = None
        if self._poll_task and not self._poll_task.done():
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
        self._poll_task = None

    # ------------------------------------------------------------------
    # Internal — connection management
    # ------------------------------------------------------------------

    def _on_bleak_disconnected(self, _client: Any) -> None:
        if self._client is None:
            # Already handled (callback sometimes fires multiple times via proxy)
            return
        _LOGGER.debug("Pureline Pro %s  disconnected", self._address)
        self._client = None
        # Clear all pending-response flags and fail the command that is
        # waiting for a reply, so send_command() returns immediately instead
        # of waiting out the timeout.
        self._pending_status_cmd = None
        self._notification_active = False
        self._fail_pending_command()

        # Request a full 402/403/404 cycle after the next reconnect so state
        # is refreshed as soon as the connection is restored.
        if self._on_disconnect_cb:
            self._on_disconnect_cb()
        self._schedule_reconnect()

    def _fail_pending_command(self) -> None:
        """The link is gone: no reply will come, and none is left over."""
        future = self._response_future
        if future and not future.done():
            future.set_exception(
                ConnectionError("Disconnected while waiting for a reply")
            )
        # A new connection starts a fresh reply stream.
        self._resync_needed = False
        self._resync_drain = False

    def _schedule_reconnect(self) -> None:
        """Start the reconnect task, unless closed or one is already running."""
        if self._closed:
            return
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = self._task_factory(
                self._reconnect(), f"purelinepro_reconnect_{self._address}"
            )

    async def _reconnect(self) -> None:
        attempt = 0
        while True:
            await asyncio.sleep(RECONNECT_DELAY_S * (1.5 ** attempt))  # 8s → 12s → 18s...
            attempt = min(attempt + 1, 6)  # cap backoff

            if self.is_connected or self._closed:
                return

            try:
                await self.connect()
                _LOGGER.debug("Reconnected successfully")
                return
            except Exception as err:
                # Already noted by connect(); logged once the outage lasts.
                _LOGGER.debug("Reconnect attempt failed: %s", err)

    # ----------------------------------------x--------------------------
    # Internal — notification / packet parsing
    # ------------------------------------------------------------------

    def _on_notification(self, _handle: int, data: bytes) -> None:
        if self._response_future and not self._response_future.done():
            if not self._reply_acceptable(data):
                _LOGGER.debug(
                    "Dropping stale reply (%d bytes, waiting for %s): %s",
                    len(data), self._pending_status_cmd, data.hex(),
                )
                return
            # You might want to decode/parse the data here
            try:
                response = self._handle_notification(data)
                self._response_future.set_result(response)
            except Exception as e:
                _LOGGER.debug("_on_notification exception: %s", e)
                # The future may have been resolved or cancelled in the
                # meantime (or set_result() itself raised InvalidStateError);
                # never set_exception() on an already-done future — that would
                # raise inside the BLE notification handler.
                if not self._response_future.done():
                    self._response_future.set_exception(e)
        elif self._draining and self._is_status_400(data):
            # Second 400 reply after a resync: this is the current state, the
            # one accepted before it was the late reply.
            state = self._parse_400(data)
            if state:
                self._on_state_update(state)
        else:
            # Unexpected notification (or previous one timed out)
            _LOGGER.debug("Unexpected notification: %s", data.hex())

    @staticmethod
    def _is_ack(data: bytes) -> bool:
        return data.startswith(b"[") and data.endswith(b"]")

    @classmethod
    def _is_status_400(cls, data: bytes) -> bool:
        return len(data) == PACKET_400_SIZE and not cls._is_ack(data)

    def _reply_acceptable(self, data: bytes) -> bool:
        """Return False for a packet that cannot be the awaited reply.

        Only status requests are checked; any reply is taken for the other
        commands. The 400 reply is 16 bytes and the 402/403/404 replies are
        longer, so a reply of the other kind belongs to an earlier request.
        While the resync marker is waiting, nothing but its own 16-byte reply
        is accepted, ACKs included.
        """
        pending = self._pending_status_cmd
        if pending is None:
            return True
        if self._is_ack(data):
            return not self._strict_reply
        if pending == CMD_HOOD_STATUS:
            return len(data) == PACKET_400_SIZE
        return len(data) != PACKET_400_SIZE

    def can_attempt_connect(self) -> bool:
        """Return whether we're allowed to attempt a connection now."""
        if self._connecting:
            return False
        now = asyncio.get_running_loop().time()
        return now - self._last_connect_attempt >= self._connect_cooldown

    def _handle_notification(self, data: bytes) -> dict[str, Any]:
        """Route an incoming BLE payload to the correct packet parser.

        Returns a description of the reply, which ``send_command`` hands back
        to its caller: ``{"type": "ack", "raw": "1;1;1"}`` for ASCII ACKs,
        ``{"type": "status", "raw": <hex>, "state": {...}}`` for a parsed
        status packet, ``{"type": "unknown", "raw": <hex>}`` otherwise.
        """

        # ACK strings arrive as ASCII, e.g. ``[1;1;1]`` (one value per command).
        if self._is_ack(data):
            content = data[1:-1].decode(errors="replace")
            _LOGGER.debug("ACK: [%s]", content)
            return {"type": "ack", "raw": content}

        size = len(data)
        state: dict[str, Any] | None = None

        _LOGGER.debug("Packet len %d payload: %s pending_cmd=%s", size, data.hex(), self._pending_status_cmd)

        if self._pending_status_cmd == CMD_HOOD_STATUS:
            state = self._parse_400(data)
            if state is None:
                _LOGGER.debug("Packet400 parse failed for %d-byte payload: %s", size, data.hex())

        elif self._pending_status_cmd == CMD_HOOD_STATUS_402:
            state = self._parse_402(data)
            if state is None:
                _LOGGER.debug("Packet402 parse failed for %d-byte payload: %s", size, data.hex())

        elif self._pending_status_cmd == CMD_HOOD_STATUS_403:
            state = self._parse_403(data)
            if state is None:
                _LOGGER.debug("Packet403 parse failed for %d-byte payload: %s", size, data.hex())

        elif self._pending_status_cmd == CMD_HOOD_STATUS_404:
            state = self._parse_404(data)
            if state is None:
                _LOGGER.debug("Packet404 parse failed for %d-byte payload: %s", size, data.hex())

        else:
            _LOGGER.debug("Unhandled notification: %d bytes, pending_cmd=%s, data=%s", size, self._pending_status_cmd, data.hex())

        if state:
            self._on_state_update(state)
            return {"type": "status", "raw": data.hex(), "state": state}
        return {"type": "unknown", "raw": data.hex()}

    # ------------------------------------------------------------------
    # Internal — individual packet parsers
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_400(data: bytes) -> dict[str, Any] | None:
        try:
            pkt = Packet400.from_bytes(data)
        except (ValueError, struct.error) as err:
            _LOGGER.debug("Packet400 parse error: %s", err)
            return None
        return {
            "fan_state": pkt.fan_state,
            "fan_speed": pkt.fanspeed,
            "light_state": pkt.light_state,
            "light_mode": pkt.lightmode,
            "brightness": pkt.brightness,
            "brightness_pct": pkt.brightness_pct,
            "colortemp": pkt.colortemp,
            "color_temp_mireds": pkt.color_temp_mireds,
            "boost": pkt.boost,
            "stopping": pkt.stopping,
            "timer_seconds": pkt.timer_seconds,
            "grease_dirty": pkt.grease_dirty,
        }

    @staticmethod
    def _parse_402(data: bytes) -> dict[str, Any] | None:
        try:
            pkt = Packet402.from_bytes(data)
        except (ValueError, struct.error) as err:
            _LOGGER.debug("Packet402 parse error: %s", err)
            return None
        return {
            "recirculate": pkt.recirculate,
            "grease_minutes": pkt.grease_minutes,
            "firmware_version": pkt.firmware_version,
        }

    @staticmethod
    def _parse_403(data: bytes) -> dict[str, Any] | None:
        try:
            pkt = Packet403.from_bytes(data)
        except (ValueError, struct.error) as err:
            _LOGGER.debug("Packet403 parse error: %s", err)
            return None
        return {
            "fan_operating_minutes": pkt.fan_operating_minutes,
            "switch_off_fan_speed": pkt.switch_off_fan_speed,
        }

    @staticmethod
    def _parse_404(data: bytes) -> dict[str, Any] | None:
        try:
            pkt = Packet404.from_bytes(data)
        except (ValueError, struct.error) as err:
            _LOGGER.debug("Packet404 parse error: %s", err)
            return None
        return {
            "led_operating_minutes": pkt.led_operating_minutes,
        }

    # ------------------------------------------------------------------
    # Internal — polling loop
    # ------------------------------------------------------------------


    async def _run_extra_status_cycle(self) -> None:
        """Poll 402 / 403 / 404 in sequence (used at startup and after reconnect)."""
        for cmd in _STATUS_CYCLE_EXTRA_CMDS:
            if not self.is_connected:
                _LOGGER.debug("STATUS_CYCLE aborted — not connected at cmd %d", cmd)
                return
            try:
                await self.send_command(cmd, 0)
            except Exception as err:
                _LOGGER.debug("STATUS_CYCLE cmd %d error: %s", cmd, err)
            await asyncio.sleep(0.2)

    async def _poll_loop(self) -> None:
        _LOGGER.debug("Poll loop starting")

        # Wait for the first successful connection.  During HA startup the BLE
        # device is often not in the cache yet, so connect() may fail.  Rather
        # than exiting permanently we retry until either we succeed or
        # stop_polling() is called.  _on_bt_advertisement may establish the
        # connection concurrently — we'll detect that via is_connected.
        while not self.is_connected:
            try:
                await self.connect()
            except Exception as err:
                # Already noted by connect(); logged once the outage lasts.
                _LOGGER.debug(
                    "Initial connect failed: %s — retrying in %ds",
                    err, RECONNECT_DELAY_S,
                )
                await asyncio.sleep(RECONNECT_DELAY_S)

        _LOGGER.debug("Poll loop connected — running initial STATUS_CYCLE")

        self.fast_count = 0
        while True:
            if not self.is_connected:
                # Disconnected — reconnect is handled by _on_bleak_disconnected /
                # _reconnect() / _on_bt_advertisement.  Just wait here.
                # From here on it is a connection problem, logged as such.
                self._poll_failing_since = None
                self._poll_failure_logged = False
                await asyncio.sleep(1)
                continue

            try:
                if self.fast_count == 0:
                    await self._run_extra_status_cycle()
                else:
                    await self.send_command(CMD_HOOD_STATUS, 0)
                    self._note_poll_ok()

                self.fast_count += 1
                if self.fast_count >= _STATUS_CYCLE_INTERVAL:
                    self.fast_count = 0

            except asyncio.CancelledError:
                raise
            except Exception as err:
                self._note_poll_failure(err)
            await asyncio.sleep(_STATUS_CYCLE_SLEEP)

    def _note_poll_failure(self, err: Exception) -> None:
        """Log a failed status poll, but only once polling keeps failing.

        A single timeout or a poll cut off by a dropped link is routine and
        goes to the debug log, like short connection outages. A warning is
        logged once when the hood stays connected without answering.
        """
        now = asyncio.get_running_loop().time()
        if self._poll_failing_since is None:
            self._poll_failing_since = now
        failing_for = now - self._poll_failing_since
        if (
            not self._poll_failure_logged
            and failing_for >= CONNECTION_PROBLEM_LOG_DELAY_S
        ):
            self._poll_failure_logged = True
            _LOGGER.warning(
                "Pureline Pro %s connected but not answering status requests "
                "for %d min, still trying: %s",
                self._address, failing_for // 60, err,
            )
        else:
            _LOGGER.debug("Poll error: %s", err)

    def _note_poll_ok(self) -> None:
        """A status poll was answered; say so if the problem was logged."""
        if self._poll_failure_logged and self._poll_failing_since is not None:
            failing_for = asyncio.get_running_loop().time() - self._poll_failing_since
            _LOGGER.warning(
                "Pureline Pro %s answers status requests again after %d min",
                self._address, failing_for // 60,
            )
        self._poll_failing_since = None
        self._poll_failure_logged = False
