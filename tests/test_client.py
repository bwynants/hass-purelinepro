"""Tests for the reply handling of PurelineProClient.

A fake BLE backend stands in for bleak; the tests play the hood by handing
notifications to the client at chosen moments. Plain pytest, no asyncio
plugin: every test runs its own event loop.
"""

from __future__ import annotations

import asyncio
import struct
import sys
import time
import types

import pytest

from purelinepro_ble import client as client_mod
from purelinepro_ble.client import PurelineProClient


class FakeBleakClient:
    """The part of BleakClient the client uses; records what is written."""

    def __init__(self, address, disconnected_callback=None):
        self.is_connected = False
        self.written: list[str] = []
        self._disconnected_callback = disconnected_callback

    async def connect(self):
        self.is_connected = True

    async def start_notify(self, *_args):
        pass

    async def write_gatt_char(self, _uuid, data, response=False):
        self.written.append(data.decode())

    async def disconnect(self):
        if self.is_connected:
            self.is_connected = False
            self._disconnected_callback(self)

    def drop(self):
        """Lose the link, as the backend reports it."""
        self.is_connected = False
        self._disconnected_callback(self)


@pytest.fixture(autouse=True)
def fast_fake_ble(monkeypatch):
    fake_bleak = types.ModuleType("bleak")
    fake_bleak.BleakClient = FakeBleakClient
    monkeypatch.setitem(sys.modules, "bleak", fake_bleak)
    # A None entry makes the import fail, so the client takes its plain
    # BleakClient path instead of bleak_retry_connector.
    monkeypatch.setitem(sys.modules, "bleak_retry_connector", None)
    # A command waits 0.2 s after its write, then this long for the reply.
    monkeypatch.setattr(client_mod, "REQUEST_TIMEOUT_S", 0.3)
    monkeypatch.setattr(client_mod, "RESYNC_DRAIN_S", 0.3)


def packet_400(fan_speed: int) -> bytes:
    return struct.pack("<BBBBBBBBHHHH", 1, fan_speed, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)


def packet_402(grease_seconds: int) -> bytes:
    # greasetime is stored big-endian
    return struct.pack("<HBB", 0, 0, 0) + struct.pack(">I", grease_seconds) + bytes(12)


def packet_403(fan_seconds: int) -> bytes:
    return bytes(10) + struct.pack(">I", fan_seconds) + bytes(6)


class Hood:
    """A connected client plus helpers to answer it."""

    def __init__(self):
        self.states: list[dict] = []
        self.client = PurelineProClient("AA:BB:CC:DD:EE:FF", self.states.append)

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


def run(test):
    asyncio.run(test())


def test_late_402_reply_is_not_parsed_as_403():
    async def test():
        async with Hood() as hood:
            # 402 is answered too late: after its timeout (0.5 s).
            hood.notify_in(0.7, packet_402(grease_seconds=6000))
            with pytest.raises(TimeoutError):
                await hood.client.send_command(402, 0)

            # The next command resyncs first; its 400 reply comes after the
            # late 402 reply, as the hood answers in order.
            hood.notify_in(0.4, packet_400(fan_speed=40))
            hood.notify_in(0.9, packet_403(fan_seconds=7200))
            reply = await hood.client.send_command(403, 0)

            assert hood.ble.written == ["[402;0]", "[400;0]", "[403;0]"]
            assert reply["state"]["fan_operating_minutes"] == 120
            assert hood.merged["fan_speed"] == 40
            # The late 402 reply was dropped, not taken for anything.
            assert "grease_minutes" not in hood.merged

    run(test)


def test_late_ack_does_not_answer_the_status_request():
    async def test():
        async with Hood() as hood:
            hood.notify_in(0.7, b"[1;1;1]")
            with pytest.raises(TimeoutError):
                await hood.client.send_command(28, 1, 50)

            hood.notify_in(0.4, packet_400(fan_speed=50))
            reply = await hood.client.send_command(400, 0)

            # The 400 request was its own resync marker: no extra request.
            assert hood.ble.written == ["[28;1;50]", "[400;0]"]
            assert reply["type"] == "status"
            assert reply["state"]["fan_speed"] == 50

    run(test)


def test_resync_happens_once():
    async def test():
        async with Hood() as hood:
            with pytest.raises(TimeoutError):
                await hood.client.send_command(402, 0)

            hood.notify_in(0.1, packet_400(fan_speed=40))
            hood.notify_in(0.5, b"[1;1;1]")
            await hood.client.send_command(28, 1, 50)
            hood.notify_in(0.1, b"[1;1;1]")
            await hood.client.send_command(28, 1, 60)

            assert hood.ble.written == [
                "[402;0]", "[400;0]", "[28;1;50]", "[28;1;60]",
            ]

    run(test)


def test_late_400_reply_after_a_400_timeout():
    async def test():
        async with Hood() as hood:
            # The first 400 is answered late, with the state of that moment.
            hood.notify_in(0.6, packet_400(fan_speed=10))
            with pytest.raises(TimeoutError):
                await hood.client.send_command(400, 0)

            # The next 400 takes the late reply; its own reply follows right
            # behind and must not be left over for the command after it.
            hood.notify_in(0.3, packet_400(fan_speed=50))
            await hood.client.send_command(400, 0)
            assert hood.merged["fan_speed"] == 50

            hood.notify_in(0.1, packet_402(grease_seconds=6000))
            reply = await hood.client.send_command(402, 0)
            assert reply["state"]["grease_minutes"] == 100

    run(test)


def test_400_reply_is_dropped_while_waiting_for_402():
    async def test():
        async with Hood() as hood:
            hood.notify_in(0.05, packet_400(fan_speed=40))
            hood.notify_in(0.1, packet_402(grease_seconds=6000))
            reply = await hood.client.send_command(402, 0)

            assert reply["type"] == "status"
            assert reply["state"]["grease_minutes"] == 100
            assert "fan_speed" not in hood.merged

    run(test)


def test_disconnect_fails_the_waiting_command_at_once(monkeypatch):
    monkeypatch.setattr(client_mod, "REQUEST_TIMEOUT_S", 5)

    async def test():
        async with Hood() as hood:
            asyncio.get_running_loop().call_later(0.3, hood.ble.drop)
            started = time.monotonic()
            with pytest.raises(ConnectionError):
                await hood.client.send_command(28, 1, 50)
            assert time.monotonic() - started < 1

    run(test)


def test_disconnect_clears_a_pending_resync():
    async def test():
        async with Hood() as hood:
            with pytest.raises(TimeoutError):
                await hood.client.send_command(402, 0)
            assert hood.client._resync_needed

            hood.ble.drop()
            assert not hood.client._resync_needed

    run(test)


# ---------------------------------------------------------------------------
# Task ownership and cancellation
# ---------------------------------------------------------------------------


def test_background_tasks_come_from_the_task_factory():
    async def test():
        created: list[str] = []

        def factory(coro, name):
            created.append(name)
            return asyncio.create_task(coro, name=name)

        client = PurelineProClient(
            "AA:BB:CC:DD:EE:FF", lambda _state: None, task_factory=factory
        )
        await client.start_polling()
        await asyncio.sleep(0.7)  # poll loop connects (0.5 s settle delay)
        assert client.is_connected
        client._client.drop()  # link lost: the reconnect loop starts
        await asyncio.sleep(0)

        assert created == [
            "purelinepro_poll_AA:BB:CC:DD:EE:FF",
            "purelinepro_reconnect_AA:BB:CC:DD:EE:FF",
        ]
        await client.disconnect()

    run(test)


def test_cancel_during_connect_closes_the_link():
    async def test():
        client = PurelineProClient("AA:BB:CC:DD:EE:FF", lambda _state: None)
        task = asyncio.create_task(client.connect())
        await asyncio.sleep(0.2)  # link is up, notifications not yet active
        ble = client._client
        assert ble.is_connected

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert not ble.is_connected
        assert client._client is None
        assert not client.is_connected
        # Cancelled means stopped: nothing reconnects behind the caller's back.
        assert client._reconnect_task is None

    run(test)


def test_disconnect_closes_the_client_before_its_first_await():
    """Home Assistant cancels the tasks right after disconnect() first yields."""

    async def test():
        async with Hood() as hood:
            await hood.client.start_polling()
            # Started the way Home Assistant starts an unload callback: the
            # coroutine runs up to its first real suspension point at once.
            closing = asyncio.Task(
                hood.client.disconnect(),
                loop=asyncio.get_running_loop(),
                eager_start=True,
            )
            assert not closing.done()  # it is waiting for the poll task
            assert hood.client._closed
            await closing

    run(test)


def test_externally_cancelled_tasks_do_not_come_back():
    """What Home Assistant does on unload: disconnect() starts, tasks are cancelled."""

    async def test():
        tasks: list[asyncio.Task] = []

        def factory(coro, name):
            task = asyncio.create_task(coro, name=name)
            tasks.append(task)
            return task

        client = PurelineProClient(
            "AA:BB:CC:DD:EE:FF", lambda _state: None, task_factory=factory
        )
        await client.start_polling()
        await asyncio.sleep(0.7)
        ble = client._client

        closing = asyncio.ensure_future(client.disconnect())
        await asyncio.sleep(0)
        for task in tasks:
            task.cancel()
        await closing
        await asyncio.sleep(0.3)

        assert all(task.done() for task in tasks)
        assert len(tasks) == 1  # the poll loop only: no reconnect was started
        assert not ble.is_connected
        assert not client.is_connected

    run(test)


# ---------------------------------------------------------------------------
# Logging of failed status polls
# ---------------------------------------------------------------------------


def test_failed_polls_are_logged_once_they_last(monkeypatch, caplog):
    monkeypatch.setattr(client_mod, "_STATUS_CYCLE_SLEEP", 0.05)
    monkeypatch.setattr(client_mod, "REQUEST_TIMEOUT_S", 0.05)
    monkeypatch.setattr(client_mod, "RESYNC_DRAIN_S", 0.05)
    monkeypatch.setattr(client_mod, "CONNECTION_PROBLEM_LOG_DELAY_S", 1.0)
    # Only the first poll is the long 400/402/403/404 cycle (about 2 s here,
    # its failures are not counted); every later one is a single 400 request.
    monkeypatch.setattr(client_mod, "_STATUS_CYCLE_INTERVAL", 1000)

    def warnings():
        return [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]

    async def test():
        async with Hood() as hood:
            await hood.client.start_polling()

            # The hood answers nothing. Early failures are debug only.
            await asyncio.sleep(2.6)
            assert warnings() == []
            assert any(
                r.levelname == "DEBUG" and r.getMessage().startswith("Poll error")
                for r in caplog.records
            )

            # Still silent after the delay: one warning, not one per poll.
            await asyncio.sleep(1.9)
            assert len(warnings()) == 1
            assert "not answering status requests" in warnings()[0]

            # The hood answers again: one line to say so.
            original_write = hood.ble.write_gatt_char

            async def answering_write(uuid, data, response=False):
                await original_write(uuid, data, response)
                if data.startswith(b"[400"):
                    hood.notify_in(0.01, packet_400(fan_speed=40))

            hood.ble.write_gatt_char = answering_write
            await asyncio.sleep(1.0)
            assert len(warnings()) == 2
            assert "answers status requests again" in warnings()[1]

    with caplog.at_level("DEBUG", logger=client_mod.__name__):
        run(test)
