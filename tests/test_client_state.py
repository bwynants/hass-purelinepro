"""Tests for the connection state machine of PurelineProClient.

Connecting, losing the link, reconnecting, closing, the polling loop and
what is logged along the way. The reply handling of a connected client is
covered by test_client.py.
"""

from __future__ import annotations

import asyncio
import math
import sys
import types

import pytest

from fake_ble import (
    ACK,
    ADDRESS,
    answer_all_status_requests,
    backend,
    fake_establish_connection,
    run,
    until,
)
from purelinepro_ble import client as client_mod
from purelinepro_ble.client import PurelineProClient


@pytest.fixture(autouse=True)
def short_delays(monkeypatch):
    """Shrink every wait of the client so a state change takes milliseconds."""
    monkeypatch.setattr(client_mod, "_SETTLE_DELAY_S", 0.02)
    monkeypatch.setattr(client_mod, "_WRITE_GAP_S", 0.01)
    monkeypatch.setattr(client_mod, "RECONNECT_DELAY_S", 0.05)
    monkeypatch.setattr(client_mod, "REQUEST_TIMEOUT_S", 0.2)
    monkeypatch.setattr(client_mod, "RESYNC_DRAIN_S", 0.02)
    monkeypatch.setattr(client_mod, "_STATUS_CYCLE_SLEEP", 0.05)


@pytest.fixture
def retry_connector(monkeypatch):
    """Make bleak_retry_connector importable, as inside Home Assistant."""
    module = types.ModuleType("bleak_retry_connector")
    module.establish_connection = fake_establish_connection
    monkeypatch.setitem(sys.modules, "bleak_retry_connector", module)


def make_client(**kwargs) -> PurelineProClient:
    return PurelineProClient(ADDRESS, lambda _state: None, **kwargs)


# ---------------------------------------------------------------------------
# Connecting
# ---------------------------------------------------------------------------


def test_new_client_is_disconnected():
    async def test():
        client = make_client()
        assert not client.is_connected
        assert backend.clients == []
        with pytest.raises(RuntimeError, match="Not connected"):
            await client.send_command(400, 0)

    run(test)


def test_connect_opens_the_link_and_subscribes():
    async def test():
        client = make_client()
        await client.connect()

        assert client.is_connected
        assert client._notification_active
        assert backend.clients[0]._notify_callback is not None

        await client.disconnect()

    run(test)


def test_connect_when_connected_does_nothing():
    async def test():
        client = make_client()
        await client.connect()
        await client.connect()

        assert backend.connect_attempts == 1
        assert len(backend.clients) == 1

        await client.disconnect()

    run(test)


def test_failed_connect_raises_and_can_be_retried():
    async def test():
        client = make_client()
        backend.fail_connects = 1

        with pytest.raises(OSError, match="connect failed"):
            await client.connect()
        assert not client.is_connected
        assert not client._connect_lock.locked()

        await client.connect()
        assert client.is_connected

        await client.disconnect()

    run(test)


def test_concurrent_connects_share_one_link():
    async def test():
        client = make_client()
        backend.connect_delay = 0.1

        await asyncio.gather(client.connect(), client.connect(), client.connect())

        assert client.is_connected
        assert backend.connect_attempts == 1

        await client.disconnect()

    run(test)


def test_connect_during_the_settle_window_waits_for_a_usable_link(monkeypatch):
    monkeypatch.setattr(client_mod, "_SETTLE_DELAY_S", 0.2)

    async def test():
        client = make_client()
        first = asyncio.ensure_future(client.connect())
        await until(lambda: client.is_connected)
        assert not client._notification_active  # link up, not subscribed yet

        # A second caller does not return on the half-ready link.
        await client.connect()
        assert client._notification_active
        assert backend.connect_attempts == 1

        await first
        await client.disconnect()

    run(test)


def test_connect_waiting_for_another_attempt_sees_the_client_close():
    async def test():
        client = make_client()
        backend.connect_delay = 0.1
        first = asyncio.ensure_future(client.connect())
        await asyncio.sleep(0.01)
        second = asyncio.ensure_future(client.connect())
        await asyncio.sleep(0.01)

        await client.disconnect()

        for attempt in (first, second):
            with pytest.raises(RuntimeError, match="closed"):
                await attempt
        assert backend.connect_attempts == 1  # the waiter made no attempt
        assert backend.open_links == []

    run(test)


def test_waiting_connect_takes_over_when_the_first_fails():
    async def test():
        client = make_client()
        backend.connect_delay = 0.1
        backend.fail_connects = 1

        first, second = await asyncio.gather(
            client.connect(), client.connect(), return_exceptions=True
        )

        assert isinstance(first, OSError)
        assert second is None
        assert client.is_connected
        assert backend.connect_attempts == 2

        await client.disconnect()

    run(test)


def test_failed_subscription_closes_the_link_and_retries():
    async def test():
        client = make_client()
        backend.fail_notify = 1

        with pytest.raises(OSError, match="notify failed"):
            await client.connect()

        # No half-open link is left behind ...
        assert not client.is_connected
        assert backend.open_links == []
        # ... and the reconnect loop gets the client connected after all.
        await until(lambda: client.is_connected and client._notification_active)

        await client.disconnect()

    run(test)


def test_can_attempt_connect_respects_progress_and_cooldown():
    async def test():
        client = make_client()
        client._connect_cooldown = 0.1
        backend.connect_delay = 0.05
        assert client.can_attempt_connect()

        connecting = asyncio.ensure_future(client.connect())
        await asyncio.sleep(0.01)
        assert not client.can_attempt_connect()  # a connect is in progress

        await connecting
        assert not client.can_attempt_connect()  # just tried: cooling down

        await asyncio.sleep(0.15)
        assert client.can_attempt_connect()

        await client.disconnect()

    run(test)


# ---------------------------------------------------------------------------
# Connecting inside Home Assistant (a BLEDevice factory is given)
# ---------------------------------------------------------------------------


def test_device_from_the_factory_goes_to_the_retry_connector(retry_connector):
    async def test():
        device = object()
        client = make_client(ble_device_factory=lambda: device)

        await client.connect()

        assert client.is_connected
        assert backend.established == [device]

        await client.disconnect()

    run(test)


def test_unknown_device_is_not_connected_by_address(retry_connector):
    async def test():
        client = make_client(ble_device_factory=lambda: None)

        with pytest.raises(RuntimeError, match="not found"):
            await client.connect()

        # No attempt behind Home Assistant's back.
        assert backend.clients == []
        assert not client.is_connected

    run(test)


def test_factory_is_asked_again_on_every_attempt(retry_connector):
    async def test():
        devices = [None, object()]
        client = make_client(ble_device_factory=lambda: devices.pop(0))

        with pytest.raises(RuntimeError):
            await client.connect()
        await client.connect()

        assert client.is_connected
        assert devices == []

        await client.disconnect()

    run(test)


# ---------------------------------------------------------------------------
# Losing the link and reconnecting
# ---------------------------------------------------------------------------


def test_lost_link_is_reported_and_restored():
    async def test():
        lost: list[bool] = []
        client = PurelineProClient(
            ADDRESS, lambda _state: None, on_disconnect=lambda: lost.append(True)
        )
        await client.connect()
        first_link = backend.clients[0]

        first_link.drop()

        assert not client.is_connected
        assert not client._notification_active
        assert lost == [True]

        await until(lambda: client.is_connected and client._notification_active)
        assert len(backend.clients) == 2
        assert lost == [True]

        await client.disconnect()

    run(test)


def test_repeated_disconnect_reports_count_once():
    """A proxy can report the same disconnect more than once."""

    async def test():
        lost: list[bool] = []
        client = PurelineProClient(
            ADDRESS, lambda _state: None, on_disconnect=lambda: lost.append(True)
        )
        await client.connect()
        link = backend.clients[0]

        link.drop()
        link.drop()
        link.drop()

        assert lost == [True]
        await until(lambda: client.is_connected)
        assert len(backend.clients) == 2  # one reconnect, not three

        await client.disconnect()

    run(test)


def test_reconnect_keeps_trying_until_the_hood_is_back():
    async def test():
        client = make_client()
        await client.connect()
        backend.fail_connects = 3

        backend.clients[0].drop()
        await until(lambda: client.is_connected)

        # The first connect, three failures and the one that succeeded.
        assert backend.connect_attempts == 5

        await client.disconnect()

    run(test)


def test_reconnect_waits_longer_after_every_failure(monkeypatch):
    async def test():
        waits: list[float] = []
        real_sleep = asyncio.sleep

        async def recording_sleep(delay, *args):
            waits.append(delay)
            await real_sleep(0)

        client = make_client()
        await client.connect()
        backend.fail_connects = 4

        monkeypatch.setattr(asyncio, "sleep", recording_sleep)
        backend.clients[0].drop()
        for _ in range(200):
            if client.is_connected:
                break
            await real_sleep(0.005)
        monkeypatch.setattr(asyncio, "sleep", real_sleep)

        assert client.is_connected
        delay = client_mod.RECONNECT_DELAY_S
        backoff = [w for w in waits if w >= delay]
        assert backoff == pytest.approx([delay * 1.5**n for n in range(5)])

        await client.disconnect()

    run(test)


# ---------------------------------------------------------------------------
# Closing
# ---------------------------------------------------------------------------


def test_disconnect_closes_and_stays_closed():
    async def test():
        client = make_client()
        await client.connect()

        await client.disconnect()

        assert not client.is_connected
        assert backend.open_links == []
        # Longer than the reconnect delay: nothing comes back.
        await asyncio.sleep(0.2)
        assert not client.is_connected
        assert len(backend.clients) == 1
        with pytest.raises(RuntimeError, match="closed"):
            await client.connect()

    run(test)


def test_disconnect_during_the_reconnect_wait_stops_it():
    async def test():
        client = make_client()
        await client.connect()
        backend.fail_connects = math.inf
        backend.clients[0].drop()
        await until(lambda: backend.connect_attempts >= 3)

        await client.disconnect()
        attempts = backend.connect_attempts
        backend.fail_connects = 0
        await asyncio.sleep(0.4)

        assert backend.connect_attempts == attempts
        assert not client.is_connected

    run(test)


def test_disconnect_while_connecting_gives_the_link_back(retry_connector):
    async def test():
        client = make_client(ble_device_factory=object)
        backend.connect_delay = 0.1

        connecting = asyncio.ensure_future(client.connect())
        await asyncio.sleep(0.02)
        await client.disconnect()

        with pytest.raises(RuntimeError, match="closed"):
            await connecting
        assert not client.is_connected
        assert backend.open_links == []

    run(test)


def test_disconnect_while_connecting_by_address_gives_the_link_back():
    """The same, on the plain BleakClient path used outside Home Assistant."""

    async def test():
        client = make_client()
        backend.connect_delay = 0.1

        connecting = asyncio.ensure_future(client.connect())
        await asyncio.sleep(0.02)
        await client.disconnect()

        with pytest.raises(RuntimeError, match="closed"):
            await connecting
        assert not client.is_connected
        assert backend.open_links == []

    run(test)


def test_start_polling_reopens_a_closed_client():
    async def test():
        client = make_client()
        answer_all_status_requests()
        await client.connect()
        await client.disconnect()

        await client.start_polling()
        await until(lambda: client.is_connected)

        assert len(backend.clients) == 2

        await client.disconnect()

    run(test)


def test_disconnect_of_a_client_that_never_connected():
    async def test():
        client = make_client()
        await client.disconnect()

        assert not client.is_connected
        assert backend.clients == []

    run(test)


# ---------------------------------------------------------------------------
# Sending, as far as it depends on the connection state
# ---------------------------------------------------------------------------


def test_send_waits_for_the_notification_subscription(monkeypatch):
    monkeypatch.setattr(client_mod, "_SETTLE_DELAY_S", 0.3)

    async def test():
        client = make_client()
        backend.replies[28] = ACK

        connecting = asyncio.ensure_future(client.connect())
        await until(lambda: client.is_connected)
        assert not client._notification_active  # link up, not subscribed yet

        sending = asyncio.ensure_future(client.send_command(28, 1, 50))
        await asyncio.sleep(0.1)
        assert backend.written == []  # a reply now would be lost

        reply = await sending
        assert backend.written == ["[28;1;50]"]
        assert reply == {"type": "ack", "raw": "1;1;1"}

        await connecting
        await client.disconnect()

    run(test)


def test_send_gives_up_when_the_link_drops_before_the_subscription(monkeypatch):
    monkeypatch.setattr(client_mod, "_SETTLE_DELAY_S", 0.3)

    async def test():
        client = make_client()

        connecting = asyncio.ensure_future(client.connect())
        await until(lambda: client.is_connected)
        sending = asyncio.ensure_future(client.send_command(28, 1, 50))
        await asyncio.sleep(0.05)

        backend.clients[0].drop()

        with pytest.raises(RuntimeError, match="Disconnected"):
            await sending
        assert backend.written == []
        with pytest.raises(RuntimeError):
            await connecting

        await client.disconnect()

    run(test)


def test_commands_go_out_one_at_a_time():
    async def test():
        client = make_client()
        await client.connect()

        first = asyncio.ensure_future(client.send_command(28, 1, 50))
        second = asyncio.ensure_future(client.send_command(21, 1, 200))
        await asyncio.sleep(0.05)

        # The second command waits for the reply to the first.
        assert backend.written == ["[28;1;50]"]

        client._on_notification(0, ACK)
        await first
        await until(lambda: len(backend.written) == 2)
        assert backend.written == ["[28;1;50]", "[21;1;200]"]

        client._on_notification(0, ACK)
        await second

        await client.disconnect()

    run(test)


def test_send_after_a_reconnect_uses_the_new_link():
    async def test():
        client = make_client()
        backend.replies[28] = ACK
        await client.connect()
        await client.send_command(28, 1, 50)

        backend.clients[0].drop()
        with pytest.raises(RuntimeError, match="Not connected"):
            await client.send_command(28, 1, 60)

        await until(lambda: client.is_connected and client._notification_active)
        await client.send_command(28, 1, 70)

        assert backend.clients[0].written == ["[28;1;50]"]
        assert backend.clients[1].written == ["[28;1;70]"]

        await client.disconnect()

    run(test)


# ---------------------------------------------------------------------------
# The polling loop
# ---------------------------------------------------------------------------


def test_polling_connects_and_starts_with_the_full_status_cycle():
    async def test():
        states: list[dict] = []
        client = PurelineProClient(ADDRESS, states.append)
        answer_all_status_requests()

        await client.start_polling()
        await until(lambda: len(backend.written) >= 7, timeout=5)

        assert client.is_connected
        assert backend.written[:4] == ["[400;0]", "[402;0]", "[403;0]", "[404;0]"]
        # After the cycle: the main status only.
        assert set(backend.written[4:7]) == {"[400;0]"}

        merged: dict = {}
        for state in states:
            merged.update(state)
        assert merged["fan_speed"] == 40
        assert merged["grease_minutes"] == 100
        assert merged["fan_operating_minutes"] == 120
        assert merged["led_operating_minutes"] == 60

        await client.disconnect()

    run(test)


def test_full_status_cycle_returns_every_tenth_poll(monkeypatch):
    monkeypatch.setattr(client_mod, "_STATUS_CYCLE_INTERVAL", 3)
    monkeypatch.setattr(client_mod, "_STATUS_CYCLE_SLEEP", 0.01)

    async def test():
        client = make_client()
        answer_all_status_requests()

        await client.start_polling()
        await until(lambda: len(backend.written) >= 10, timeout=5)

        cycle = ["[400;0]", "[402;0]", "[403;0]", "[404;0]"]
        assert backend.written[:10] == cycle + ["[400;0]", "[400;0]"] + cycle

        await client.disconnect()

    run(test)


def test_start_polling_twice_runs_one_loop():
    async def test():
        client = make_client()
        answer_all_status_requests()

        await client.start_polling()
        task = client._poll_task
        await client.start_polling()

        assert client._poll_task is task
        await until(lambda: client.is_connected)
        assert backend.connect_attempts == 1

        await client.disconnect()

    run(test)


def test_polling_waits_for_a_hood_that_is_not_there_yet():
    async def test():
        client = make_client()
        answer_all_status_requests()
        backend.fail_connects = 3

        await client.start_polling()
        await until(lambda: client.is_connected)

        assert backend.connect_attempts == 4
        await until(lambda: "[400;0]" in backend.written)

        await client.disconnect()

    run(test)


def test_polling_pauses_while_disconnected_and_restarts_with_the_full_cycle():
    async def test():
        client = make_client()
        answer_all_status_requests()
        await client.start_polling()
        await until(lambda: len(backend.written) >= 6, timeout=5)
        first_link = backend.clients[0]

        # The hood is gone for a while.
        backend.fail_connects = math.inf
        first_link.drop()
        await asyncio.sleep(0.2)
        written = len(backend.written)
        await asyncio.sleep(0.2)
        assert len(backend.written) == written  # nothing is sent into the void

        # It is back: slow-changing values are refreshed first.
        backend.fail_connects = 0
        await until(lambda: client.is_connected, timeout=5)
        new_link = backend.clients[-1]
        await until(lambda: len(new_link.written) >= 5, timeout=5)
        assert new_link.written[:4] == ["[400;0]", "[402;0]", "[403;0]", "[404;0]"]

        await client.disconnect()

    run(test)


def test_disconnect_stops_the_polling():
    async def test():
        client = make_client()
        answer_all_status_requests()
        await client.start_polling()
        await until(lambda: len(backend.written) >= 5, timeout=5)

        await client.disconnect()
        written = len(backend.written)
        await asyncio.sleep(0.3)

        assert len(backend.written) == written
        assert client._poll_task is None
        assert client._reconnect_task is None

    run(test)


# ---------------------------------------------------------------------------
# Logging of connection problems
# ---------------------------------------------------------------------------


def test_outage_is_logged_once_it_lasts_and_again_when_it_ends(monkeypatch, caplog):
    monkeypatch.setattr(client_mod, "CONNECTION_PROBLEM_LOG_DELAY_S", 0.3)

    def warnings():
        return [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]

    async def test():
        client = make_client()
        answer_all_status_requests()
        backend.fail_connects = math.inf

        await client.start_polling()

        # A short outage is not worth a warning.
        await until(lambda: backend.connect_attempts >= 2)
        assert warnings() == []

        # A lasting one is: once, however many attempts follow.
        await until(lambda: len(warnings()) >= 1)
        attempts = backend.connect_attempts
        await until(lambda: backend.connect_attempts >= attempts + 3)
        assert len(warnings()) == 1
        assert "unreachable" in warnings()[0]

        # And one line when the hood is back.
        backend.fail_connects = 0
        await until(lambda: len(warnings()) >= 2)
        assert client.is_connected
        assert "reachable again" in warnings()[1]
        await asyncio.sleep(0.2)
        assert len(warnings()) == 2

        await client.disconnect()

    with caplog.at_level("DEBUG", logger=client_mod.__name__):
        run(test)


def test_short_outage_leaves_no_warning(caplog):
    async def test():
        client = make_client()
        await client.connect()
        backend.fail_connects = 2

        backend.clients[0].drop()
        await until(lambda: client.is_connected)

        await client.disconnect()

    with caplog.at_level("DEBUG", logger=client_mod.__name__):
        run(test)

    assert [r for r in caplog.records if r.levelname == "WARNING"] == []
    assert any("Connect to" in r.getMessage() for r in caplog.records)
