"""Persistence, physical-light control and administrator-only editor API."""
import asyncio
import logging
from uuid import uuid4
from copy import deepcopy
from homeassistant.components import websocket_api
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.state import async_reproduce_state
from homeassistant.exceptions import HomeAssistantError
try:
    import probatio as schema
except ImportError:
    import voluptuous as schema
from .const import DOMAIN
from .curves import interpolate, percent, validate_group

_LOGGER = logging.getLogger(__name__)

class Manager:
    def __init__(self, hass):
        self.hass = hass
        self.store = Store(hass, 1, DOMAIN)
        self.groups = {}
        self.entities = {}
        self.add_entities = None
        self.session = None
        self.lock = asyncio.Lock()

    async def load(self):
        data = await self.store.async_load() or {}
        self.groups = data.get("groups", {})

    def list_groups(self):
        return [{**deepcopy(g), "id": gid,
                 "entity_id": getattr(self.entities.get(gid), "entity_id", None)}
                for gid, g in self.groups.items()]

    def eligible(self, entity_id, allow_missing=False):
        registry = er.async_get(self.hass)
        entry = registry.async_get(entity_id)
        if entry and entry.platform == DOMAIN:
            return False
        state = self.hass.states.get(entity_id)
        if state is None or state.state in ("unavailable", "unknown"):
            return allow_missing and not (state and state.attributes.get("entity_id"))
        modes = set(state.attributes.get("supported_color_modes") or [])
        return not state.attributes.get("entity_id") and bool(modes - {"onoff", "unknown"})

    async def save(self, payload):
        gid = payload.get("id")
        if gid is not None and (not isinstance(gid, str) or gid not in self.groups):
            raise ValueError("Group no longer exists")
        if self.session:
            raise ValueError("Finish live editing before saving group settings")
        group = validate_group(payload)
        existing = self.groups.get(gid, {})
        for member in group["members"]:
            if not self.eligible(member, member in existing.get("members", [])):
                raise ValueError(f"Not an eligible individual dimmable light: {member}")
        gid = gid or uuid4().hex
        updated = {**self.groups, gid: group}
        await self.store.async_save({"groups": updated})
        self.groups = updated
        if gid in self.entities:
            self.entities[gid].refresh_config()
        else:
            from .light import CalibratedLight
            entity = self.entities[gid] = CalibratedLight(self, gid)
            self.add_entities([entity])
        return {"id": gid}

    async def delete(self, gid):
        if gid not in self.groups:
            raise ValueError("Group no longer exists")
        if self.session:
            raise ValueError("Finish live editing first")
        updated = {k:v for k,v in self.groups.items() if k != gid}
        await self.store.async_save({"groups": updated})
        entity = self.entities.pop(gid, None)
        if entity and entity.entity_id:
            registry = er.async_get(self.hass)
            if registry.async_get(entity.entity_id):
                registry.async_remove(entity.entity_id)
            else:
                await entity.async_remove()
        self.groups = updated

    def on_members(self, members):
        return [m for m in members if (s := self.hass.states.get(m)) and s.state == "on" and self.eligible(m)]

    async def apply(self, group, level, *, active_only=True, members=None, context=None):
        candidates = members if members is not None else group["members"]
        # Batch equal outputs, but recheck that active-only targets are still on.
        targets = {}
        for m in candidates:
            if not self.eligible(m) or (active_only and m not in self.on_members([m])):
                continue
            value = percent(interpolate(group["points"], group["curves"][m], level))
            targets.setdefault(value, []).append(m)
        async def send(value, ids):
            if active_only:
                ids = self.on_members(ids)
            if ids:
                await self.hass.services.async_call("light", "turn_on", {"entity_id":ids, "brightness_pct":value}, blocking=True, context=context)
        results = await asyncio.gather(*(send(v, ids) for v, ids in targets.items()), return_exceptions=True)
        errors = [str(x) for x in results if isinstance(x, Exception)]
        if errors:
            raise HomeAssistantError("Some light commands failed: " + "; ".join(errors))
        return sum(map(len, targets.values()))

    def guard(self, members):
        if self.session and set(members).intersection(self.session["members"]):
            raise HomeAssistantError("These lights are in a live calibration session")

    def session_for(self, payload, user):
        s = self.session
        if not s or s["token"] != payload.get("token") or s["user"] != user:
            raise ValueError("Live session ended. Start live editing again.")
        self.reset_timer(s)
        return s

    def reset_timer(self, s):
        if s.get("timer"):
            s["timer"]()
        async def expire(_now):
            async with self.lock:
                if self.session is s:
                    try:
                        await self.end_session(True)
                    except Exception:
                        _LOGGER.exception("Automatic calibration restoration failed")
        s["timer"] = async_call_later(self.hass, 900, expire)

    async def end_session(self, restore, context=None):
        s = self.session
        if not s:
            return
        if s.get("timer"):
            s["timer"]()
        self.session = None
        if restore:
            await async_reproduce_state(self.hass, s["snapshot"], context=context)

    async def close(self):
        async with self.lock:
            await self.end_session(True)

    async def dispatch(self, op, payload, user, context):
        async with self.lock:
            if op == "list":
                return {"groups":self.list_groups(), "live_busy":self.session is not None}
            if op == "save":
                return await self.save(payload)
            if op == "delete":
                await self.delete(payload.get("id")); return {}
            if op == "start":
                if self.session:
                    raise ValueError("A live session is already running. End it or wait for timeout.")
                draft = dict(payload.get("group", {}))
                if not str(draft.get("name") or "").strip():
                    draft["name"] = "Unsaved calibration"
                group = validate_group(draft)
                invalid = [m for m in group["members"] if not self.eligible(m)]
                if invalid:
                    raise ValueError("Unavailable or not dimmable: " + ", ".join(invalid))
                states = [self.hass.states.get(m) for m in group["members"]]
                s = self.session = {"token":uuid4().hex, "user":user, "members":group["members"], "snapshot":states}
                self.reset_timer(s)
                return {"token":s["token"]}
            if op == "recover":
                if self.session and self.session["user"] != user:
                    raise ValueError("Another administrator owns the session")
                await self.end_session(True, context); return {}
            s = self.session_for(payload, user)
            if op == "end":
                await self.end_session(payload.get("restore", True) is not False, context); return {}
            if op == "adjust":
                member, value = payload.get("member"), payload.get("value")
                if member not in s["members"] or type(value) is not int or not 1 <= value <= 100 or not self.eligible(member):
                    raise ValueError("Invalid light or brightness")
                await self.hass.services.async_call("light", "turn_on", {"brightness_pct":value}, target={"entity_id":member}, blocking=True, context=context)
                return {}
            if op == "preview":
                draft = dict(payload.get("group", {}))
                if not str(draft.get("name") or "").strip():
                    draft["name"] = "Unsaved calibration"
                group = validate_group(draft)
                if group["members"] != s["members"]:
                    raise ValueError("Membership changed; end and restart live editing")
                level = payload.get("level")
                if type(level) is not int or not 1 <= level <= 100:
                    raise ValueError("Invalid master level")
                active = payload.get("active_only", False) is True
                if active:
                    # Test the original active set even after calibrating all lamps.
                    original_off = [st.entity_id for st in s["snapshot"] if st.state == "off" and st.entity_id in self.on_members(s["members"])]
                    if original_off:
                        await self.hass.services.async_call("light", "turn_off", {"entity_id":original_off}, blocking=True, context=context)
                    original_on = [st.entity_id for st in s["snapshot"] if st.state == "on"]
                    count = await self.apply(group, level, active_only=False, members=original_on, context=context)
                else:
                    count = await self.apply(group, level, active_only=False, context=context)
                return {"count":count}
            if op == "capture":
                values = {}
                missing = []
                for m in s["members"]:
                    st = self.hass.states.get(m)
                    b = st.attributes.get("brightness") if st and st.state == "on" else None
                    if not isinstance(b, (int,float)) or b <= 0:
                        missing.append(m)
                    else:
                        values[m] = percent(b*100/255)
                return {"values":values,"missing":missing}
            raise ValueError("Unknown operation")

@websocket_api.websocket_command({"type": f"{DOMAIN}/command", schema.Required("op"): str, schema.Optional("payload", default={}): dict})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_command(hass, connection, msg):
    manager = hass.data.get(DOMAIN)
    if not manager:
        connection.send_error(msg["id"], "not_loaded", "Add the integration first")
        return
    try:
        result = await manager.dispatch(msg["op"], msg["payload"], connection.user.id, connection.context(msg))
    except (ValueError, HomeAssistantError) as exc:
        connection.send_error(msg["id"], "operation_failed", str(exc))
    except Exception:
        _LOGGER.exception("Calibration command failed")
        connection.send_error(msg["id"], "operation_failed", "See Home Assistant logs for details")
    else:
        connection.send_result(msg["id"], result)

def register_commands(hass):
    websocket_api.async_register_command(hass, ws_command)
