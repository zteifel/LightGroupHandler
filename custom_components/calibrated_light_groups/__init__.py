"""Calibrated light groups: local-only sidebar and light platform."""
from pathlib import Path
from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.helpers import config_validation as cv
from .const import DOMAIN, PANEL
from .manager import Manager, register_commands

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

async def async_setup(hass, config):
    await hass.http.async_register_static_paths([StaticPathConfig(
        f"/{PANEL}-assets", str(Path(__file__).parent / "www"), False)])
    register_commands(hass)
    return True

async def async_setup_entry(hass, entry):
    manager = Manager(hass)
    await manager.load()
    hass.data[DOMAIN] = manager
    await hass.config_entries.async_forward_entry_setups(entry, ["light"])
    await panel_custom.async_register_panel(
        hass, frontend_url_path=PANEL, webcomponent_name=PANEL,
        sidebar_title="Calibrated Lights", sidebar_icon="mdi:lightbulb-group",
        module_url=f"/{PANEL}-assets/editor.js?v=0.3.4", require_admin=True)
    return True

async def async_unload_entry(hass, entry):
    manager = hass.data[DOMAIN]
    await manager.close()
    if not await hass.config_entries.async_unload_platforms(entry, ["light"]):
        return False
    frontend.async_remove_panel(hass, PANEL)
    hass.data.pop(DOMAIN, None)
    return True
