"""Expose each calibrated group as a standard Home Assistant light."""
from homeassistant.components.light import LightEntity, ColorMode, ATTR_BRIGHTNESS
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from .const import DOMAIN

async def async_setup_entry(hass, entry, async_add_entities):
    manager = hass.data[DOMAIN]
    manager.add_entities = async_add_entities
    for gid in manager.groups:
        manager.entities[gid] = CalibratedLight(manager, gid)
    async_add_entities(list(manager.entities.values()))

class CalibratedLight(LightEntity, RestoreEntity):
    _attr_should_poll = False
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_icon = "mdi:lightbulb-group"

    def __init__(self, manager, gid):
        self.manager = manager
        self.gid = gid
        self._attr_unique_id = gid
        self._attr_name = self.group["name"] + " Calibrated"
        self.level = 50
        self.remembered = []
        self.unlisten = None

    @property
    def group(self):
        return self.manager.groups.get(self.gid, {"members":[]})

    @property
    def is_on(self):
        return bool(self.manager.on_members(self.group["members"]))

    @property
    def available(self):
        return any(self.manager.eligible(m) for m in self.group["members"])

    @property
    def brightness(self):
        return max(1, round(self.level*255/100))

    @property
    def extra_state_attributes(self):
        return {"master_level":self.level, "entity_id": self.group["members"], "remembered_lights": self.remembered}

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        old = await self.async_get_last_state()
        if old:
            self.level = max(1, min(100, int(old.attributes.get("master_level", 50))))
            self.remembered = [m for m in old.attributes.get("remembered_lights", []) if m in self.group["members"]]
        self.refresh_config()

    @callback
    def refresh_config(self):
        self._attr_name = self.group["name"] + " Calibrated"
        if self.unlisten:
            self.unlisten()
        if self.hass and self.entity_id:
            self.unlisten = async_track_state_change_event(self.hass, self.group["members"], self.changed)
            self.async_write_ha_state()

    @callback
    def changed(self, _event):
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self):
        if self.unlisten:
            self.unlisten(); self.unlisten = None
        await super().async_will_remove_from_hass()

    async def async_turn_on(self, **kwargs):
        async with self.manager.lock:
            group = self.group
            self.manager.guard(group["members"])
            active = self.manager.on_members(group["members"])
            if ATTR_BRIGHTNESS in kwargs:
                value = kwargs[ATTR_BRIGHTNESS]
                if value == 0:
                    if active:
                        await self._off(active)
                    return
                if not active:
                    return  # A dimming command must never wake inactive lights.
                level = max(1, min(100, round(value*100/255)))
                await self.manager.apply(group, level, context=self._context)
                self.level = level
            elif not active:
                available = [m for m in group["members"] if self.manager.eligible(m)]
                wanted = [m for m in self.remembered if m in available] or available
                await self.manager.apply(group, self.level, active_only=False, members=wanted, context=self._context)
            self.async_write_ha_state()

    async def _off(self, active):
        if active:
            self.remembered = active.copy()
            await self.hass.services.async_call("light", "turn_off", {"entity_id":active}, blocking=True, context=self._context)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs):
        async with self.manager.lock:
            self.manager.guard(self.group["members"])
            await self._off(self.manager.on_members(self.group["members"]))
