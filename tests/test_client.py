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
