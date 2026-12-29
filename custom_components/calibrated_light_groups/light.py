"""Expose each calibrated group as a standard Home Assistant light."""
from homeassistant.components.light import LightEntity, ColorMode, ATTR_BRIGHTNESS
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from .const import DOMAIN
from .power import on_targets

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
        self._attr_name = self.calibration["name"] + " Calibrated"
        self.level = 50
        self.remembered = []
        self.unlisten = None

    @property
    def calibration(self):
        return self.manager.groups.get(self.gid, {"members":[]})

    @property
    def leaves(self):
        return self.manager.leaves(self.calibration)

    @property
    def is_on(self):
        return bool(self.manager.active_members(self.leaves))

    @property
    def available(self):
        return any(self.manager.eligible(m) for m in self.leaves)

    @property
    def brightness(self):
        return max(1, round(self.level*255/100))

    @property
    def extra_state_attributes(self):
        return {"master_level":self.level, "entity_id": self.leaves, "group_members": self.calibration["members"], "remembered_lights": self.remembered}

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        old = await self.async_get_last_state()
        if old:
            self.level = max(1, min(100, int(old.attributes.get("master_level", 50))))
            self.remembered = [m for m in old.attributes.get("remembered_lights", []) if m in self.leaves]
        self.refresh_config()

    @callback
    def refresh_config(self):
        self._attr_name = self.calibration["name"] + " Calibrated"
        if self.unlisten:
            self.unlisten()
        if self.hass and self.entity_id:
            self.unlisten = async_track_state_change_event(self.hass, self.leaves, self.changed)
            self.async_write_ha_state()

    @callback
    def changed(self, event):
        self.manager.observe(event)
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self):
        if self.unlisten:
            self.unlisten(); self.unlisten = None
        await super().async_will_remove_from_hass()

    async def async_turn_on(self, **kwargs):
        async with self.manager.lock:
            group = self.calibration
            self.manager.guard(self.leaves)
            active = self.manager.active_members(self.leaves)
            if ATTR_BRIGHTNESS in kwargs:
                value = kwargs[ATTR_BRIGHTNESS]
                if value == 0:
                    batch = self._off(active)
                else:
                    active_only = group.get("active_only", True)
                    level = max(1, min(100, round(value*100/255)))
                    self.level = level
                    # Even an empty active set gets a diagnostic report.
                    batch = self.manager.plan(group, level, active_only=active_only, context=self._context, track=True, group_id=self.gid)
            else:
                available = [m for m in self.leaves if self.manager.eligible(m)]
                restore = group.get("restore_previous", False)
                wanted = on_targets(available, self.remembered, active, restore)
                level = max(1, self.level)
                self.level = level
                batch = self.manager.plan(group, level, active_only=False, members=wanted, context=self._context, track=True, group_id=self.gid, operation="On (restore subset)" if restore else "On (all members)")
            self.async_write_ha_state()
        # The lights answer outside the lock, so other groups are not held up.
        await batch.finish()

    def _off(self, active):
        if active:
            self.remembered = active.copy()
            # Preserve the active subset for each descendant as well.
            from .hierarchy import resolve
            plan = resolve(self.calibration, self.manager.groups)
            child_active = {}
            for m in active:
                for gid, _ in plan[m][1]:
                    child_active.setdefault(gid, []).append(m)
            for gid, members in child_active.items():
                entity = self.manager.entities.get(gid)
                if entity:
                    entity.remembered = members
                    if entity.hass and entity.entity_id:
                        entity.async_write_ha_state()
        return self.manager.plan_off(self.leaves, self.gid, self.level, self._context)

    async def async_turn_off(self, **kwargs):
        async with self.manager.lock:
            self.manager.guard(self.leaves)
            batch = self._off(self.manager.active_members(self.leaves))
        await batch.finish()
