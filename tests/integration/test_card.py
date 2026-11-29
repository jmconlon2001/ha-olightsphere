"""The integration serves the effects card and adds it to every dashboard, exactly once."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.olight_sphere import CARD_FILE, CARD_URL, async_register_card


async def test_card_served_and_registered_once(hass):
    hass.config.components.add("frontend")
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    with patch("homeassistant.components.frontend.add_extra_js_url") as add_js:
        await async_register_card(hass)
        await async_register_card(hass)  # second config entry load / reload
    add_js.assert_called_once()
    url = add_js.call_args.args[1]
    assert url.startswith(f"{CARD_URL}?v=") and len(url.split("?v=")[1]) == 8
    (config,) = hass.http.async_register_static_paths.call_args.args[0]
    assert config.url_path == CARD_URL and config.path == str(CARD_FILE) and CARD_FILE.exists()


async def test_card_skipped_without_frontend(hass):
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    with patch("homeassistant.components.frontend.add_extra_js_url") as add_js:
        await async_register_card(hass)
    add_js.assert_not_called()
