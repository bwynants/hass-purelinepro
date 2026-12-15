"""A fake BLE backend and helpers shared by the client tests.

``FakeBleakClient`` stands in for ``bleak.BleakClient``. The module-level
``backend`` is its remote control: tests set how the next connects behave and
which replies the "hood" sends, and read what happened. ``tests/conftest.py``
resets it before every test.
"""

from __future__ import annotations

import asyncio
import struct
from collections.abc import Callable

from purelinepro_ble.client import PurelineProClient

ADDRESS = "AA:BB:CC:DD:EE:FF"


class Backend:
    """Settings and records of the fake BLE backend."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        # Behaviour
        self.fail_connects: float = 0      # this many next connects fail
        self.connect_delay: float = 0.0    # seconds a connect takes
        self.fail_notify: int = 0          # this many next start_notify calls fail
        self.replies: dict[int, bytes | Callable[[], bytes]] = {}  # per command id
        self.reply_delay: float = 0.01
        # Records
        self.clients: list[FakeBleakClient] = []
        self.connect_attempts: int = 0
        self.established: list[object] = []  # devices given to establish_connection
        self.written: list[str] = []         # frames, over all connections

    @property
    def open_links(self) -> list[FakeBleakClient]:
        return [client for client in self.clients if client.is_connected]


backend = Backend()


class FakeBleakClient:
    """The part of BleakClient the client uses."""

    def __init__(self, address_or_device, disconnected_callback=None, **_kwargs):
        self.is_connected = False
        self.written: list[str] = []
        self._disconnected_callback = disconnected_callback
        self._notify_callback = None
        backend.clients.append(self)

    async def connect(self):
        backend.connect_attempts += 1
        if backend.connect_delay:
            await asyncio.sleep(backend.connect_delay)
        if backend.fail_connects > 0:
            backend.fail_connects -= 1
            raise OSError("connect failed")
        self.is_connected = True

    async def start_notify(self, _uuid, callback):
        if backend.fail_notify > 0:
            backend.fail_notify -= 1
            raise OSError("notify failed")
        self._notify_callback = callback

    async def write_gatt_char(self, _uuid, data, response=False):
        frame = data.decode()
        self.written.append(frame)
        backend.written.append(frame)
        reply = backend.replies.get(int(frame.strip("[]").split(";")[0]))
        if reply is not None and self._notify_callback is not None:
            if callable(reply):
                reply = reply()
            asyncio.get_running_loop().call_later(
                backend.reply_delay, self._notify_callback, 0, reply
            )

    async def disconnect(self):
        if self.is_connected:
            self.is_connected = False
            self._disconnected_callback(self)

    def drop(self):
        """Lose the link, as the backend reports it."""
        self.is_connected = False
        self._disconnected_callback(self)


async def fake_establish_connection(
    client_class, device, name, disconnected_callback=None, **_kwargs
):
    """Stand-in for bleak_retry_connector.establish_connection."""
    client = client_class(device, disconnected_callback=disconnected_callback)
    await client.connect()
    backend.established.append(device)
    return client


# ---------------------------------------------------------------------------
# Packets
# ---------------------------------------------------------------------------

ACK = b"[1;1;1]"


def packet_400(fan_speed: int) -> bytes:
    return struct.pack("<BBBBBBBBHHHH", 1, fan_speed, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)


def packet_402(grease_seconds: int) -> bytes:
    # greasetime is stored big-endian
    return struct.pack("<HBB", 0, 0, 0) + struct.pack(">I", grease_seconds) + bytes(12)


def packet_403(fan_seconds: int) -> bytes:
    return bytes(10) + struct.pack(">I", fan_seconds) + bytes(6)


def packet_404(led_seconds: int) -> bytes:
    return bytes(13) + struct.pack(">I", led_seconds) + bytes(3)


def answer_all_status_requests() -> None:
    """Make the fake hood answer 400, 402, 403 and 404."""
    backend.replies.update(
        {
            400: packet_400(fan_speed=40),
            402: packet_402(grease_seconds=6000),
            403: packet_403(fan_seconds=7200),
            404: packet_404(led_seconds=3600),
        }
    )


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------


class Hood:
    """A connected client plus helpers to answer it."""

    def __init__(self):
        self.states: list[dict] = []
        self.client = PurelineProClient(ADDRESS, self.states.append)

    async def __aenter__(self):
        await self.client.connect()
        self.ble = self.client._client
        return self

    async def __aexit__(self, *_exc):
        await self.client.disconnect()

    def notify_in(self, delay: float, data: bytes) -> None:
        asyncio.get_running_loop().call_later(
            delay, self.client._on_notification, 0, data
        )

    @property
    def merged(self) -> dict:
        merged: dict = {}
        for state in self.states:
            merged.update(state)
        return merged


class _VirtualClockLoop(asyncio.SelectorEventLoop):
    """Event loop whose clock jumps instead of waiting.

    When nothing is ready to run, the loop would sleep until its next timer.
    Here it moves its clock to that timer at once.  Every sleep and timeout
    in a test then takes exactly as long as written, however slow or busy
    the machine is, and the tests do not spend real time waiting.
    """

    def __init__(self) -> None:
        super().__init__()
        # Not zero: a real loop clock never starts there, and the client
        # compares it with "never" timestamps of 0.
        self._virtual_time = 1000.0
        real_select = self._selector.select

        def select(timeout=None):
            if timeout is None:
                # No task can run and no timer is pending: the test hangs.
                raise RuntimeError("test is deadlocked: nothing left to wait for")
            if timeout > 0:
                self._virtual_time += timeout
            return real_select(0)

        self._selector.select = select

    def time(self) -> float:
        return self._virtual_time


def run(test):
    """Run an async test on the virtual clock."""
    with asyncio.Runner(loop_factory=_VirtualClockLoop) as runner:
        runner.run(test())


async def until(condition: Callable[[], object], timeout: float = 3.0) -> None:
    """Wait until ``condition()`` is true; fail the test when it never is."""
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"condition not met within {timeout} s")
        await asyncio.sleep(0.01)
