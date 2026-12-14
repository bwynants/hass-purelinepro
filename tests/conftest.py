"""Fixtures shared by the client tests."""

import sys
import types

import pytest

from fake_ble import FakeBleakClient, backend
from purelinepro_ble import client as client_mod


@pytest.fixture(autouse=True)
def fake_ble(monkeypatch):
    """Replace bleak by the fake backend, reset for every test."""
    backend.reset()
    fake_bleak = types.ModuleType("bleak")
    fake_bleak.BleakClient = FakeBleakClient
    monkeypatch.setitem(sys.modules, "bleak", fake_bleak)
    # A None entry makes the import fail, so the client takes its plain
    # BleakClient path unless a test installs fake_establish_connection.
    monkeypatch.setitem(sys.modules, "bleak_retry_connector", None)
    # A command waits 0.2 s after its write, then this long for the reply.
    monkeypatch.setattr(client_mod, "REQUEST_TIMEOUT_S", 0.3)
    monkeypatch.setattr(client_mod, "RESYNC_DRAIN_S", 0.3)
    return backend
