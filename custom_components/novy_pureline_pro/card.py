"""The Novy Pureline Pro dashboard card, served by the integration.

``www/pureline-pro-card.js`` is loaded into every frontend page through
``add_extra_js_url``, so installing the integration is all it takes: there is
no dashboard resource to add.
"""

from __future__ import annotations

from pathlib import Path

from homeassistant.components import frontend
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .const import DOMAIN

_FILE = "pureline-pro-card.js"
_URL = f"/{DOMAIN}/{_FILE}"


async def async_setup_card(hass: HomeAssistant) -> None:
    """Serve the card and load it; called once per Home Assistant run."""
    path = Path(__file__).parent / "www" / _FILE
    await hass.http.async_register_static_paths(
        [StaticPathConfig(_URL, str(path), cache_headers=False)]
    )
    # The version in the URL makes browsers fetch the card again after an
    # update instead of running a cached copy.
    integration = await async_get_integration(hass, DOMAIN)
    frontend.add_extra_js_url(hass, f"{_URL}?v={integration.version}")
