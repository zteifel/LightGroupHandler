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
import voluptuous as schema
from .const import DOMAIN
from .curves import percent, validate_group
from .hierarchy import child_id, resolve, validate_hierarchy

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

    def leaves(self, group):
        return list(resolve(group, self.groups))

    def member_leaves(self, member):
        gid = child_id(member)
        return self.leaves(self.groups[gid]) if gid in self.groups else ([] if gid else [member])

    def eligible(self, entity_id, allow_missing=False):
        gid = child_id(entity_id)
        if gid is not None:
            return gid in self.groups and (allow_missing or any(self.eligible(m) for m in self.member_leaves(entity_id)))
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
                raise ValueError(f"Not an eligible light or calibrated group: {member}")
        gid = gid or uuid4().hex
        updated = {**self.groups, gid: group}
        validate_hierarchy(updated)  # Includes all parents of the edited group.
        await self.store.async_save({"groups": updated})
        self.groups = updated
        if gid in self.entities:
            self.entities[gid].refresh_config()
        else:
            from .light import CalibratedLight
            entity = self.entities[gid] = CalibratedLight(self, gid)
            self.add_entities([entity])
        for entity in self.entities.values():
            if entity.gid != gid and entity.hass and entity.entity_id:
                entity.refresh_config()
        return {"id": gid}

    async def delete(self, gid):
        if gid not in self.groups:
            raise ValueError("Group no longer exists")
        if self.session:
            raise ValueError("Finish live editing first")
        parents = [g["name"] for g in self.groups.values() if "group:" + gid in g["members"]]
        if parents:
            raise ValueError("Remove this group from its parent(s) first: " + ", ".join(parents))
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
        plan = resolve(group, self.groups, level)
        return await self.send_plan(plan, active_only=active_only, members=members, context=context)

    async def send_plan(self, plan, *, active_only=True, members=None, context=None):
        allowed = set(members) if members is not None else set(plan)
        targets = {}
        for m, (value, _chain) in plan.items():
            if m not in allowed or not self.eligible(m) or (active_only and m not in self.on_members([m])):
                continue
            targets.setdefault(value, []).append(m)

        async def send(value, ids):
            if active_only:
                ids = self.on_members(ids)
            if ids:
                await self.hass.services.async_call("light", "turn_on", {"entity_id":ids, "brightness_pct":value}, blocking=True, context=context)
            return ids

        results = await asyncio.gather(*(send(v, ids) for v, ids in targets.items()), return_exceptions=True)
        sent = [m for result in results if isinstance(result, list) for m in result]
        # Reflect the command on child master dimmers, without re-entering the lock.
        for m in sent:
            for gid, value in plan[m][1]:
                entity = self.entities.get(gid)
                if entity:
                    entity.level = value
                    if entity.hass and entity.entity_id:
                        entity.async_write_ha_state()
        errors = [str(x) for x in results if isinstance(x, Exception)]
        if errors:
            raise HomeAssistantError("Some light commands failed: " + "; ".join(errors))
        return len(sent)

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
            try:
                await async_reproduce_state(self.hass, s["snapshot"], context=context)
            finally:
                for gid, level in s.get("levels", {}).items():
                    entity = self.entities.get(gid)
                    if entity:
                        entity.level = level
                        if entity.hass and entity.entity_id:
                            entity.async_write_ha_state()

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
                gid = draft.get("id")
                plan = resolve(group, self.groups, ancestors=(gid,) if gid else ())
                invalid = [m for m in plan if not self.eligible(m)]
                if invalid:
                    raise ValueError("Unavailable or not dimmable: " + ", ".join(invalid))
                states = [self.hass.states.get(m) for m in plan]
                levels = {child: self.entities[child].level for _, chain in plan.values() for child, _ in chain if child in self.entities}
                s = self.session = {"token":uuid4().hex, "user":user, "members":list(plan), "direct":group["members"], "snapshot":states, "levels":levels, "root":gid}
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
                if member not in s["direct"] or type(value) is not int or not 1 <= value <= 100 or not self.eligible(member):
                    raise ValueError("Invalid member or brightness")
                gid = child_id(member)
                if gid is None:
                    await self.hass.services.async_call("light", "turn_on", {"brightness_pct":value}, target={"entity_id":member}, blocking=True, context=context)
                else:
                    plan = {m: (b, [(gid, value), *chain]) for m, (b, chain) in resolve(self.groups[gid], self.groups, value, (gid,)).items()}
                    await self.send_plan(plan, active_only=False, context=context)
                return {}
            if op == "preview":
                draft = dict(payload.get("group", {}))
                if not str(draft.get("name") or "").strip():
                    draft["name"] = "Unsaved calibration"
                group = validate_group(draft)
                if group["members"] != s["direct"]:
                    raise ValueError("Membership changed; end and restart live editing")
                plan = resolve(group, self.groups, ancestors=(s["root"],) if s["root"] else ())
                if set(plan) != set(s["members"]):
                    raise ValueError("Hierarchy changed; end and restart live editing")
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
                for m in s["direct"]:
                    gid = child_id(m)
                    if gid is not None:
                        entity = self.entities.get(gid)
                        if entity and self.on_members(self.member_leaves(m)):
                            values[m] = entity.level
                        else:
                            missing.append(m)
                        continue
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
