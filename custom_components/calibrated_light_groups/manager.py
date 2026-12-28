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
from .color import color_args, capture_color, colors_for_plan, validate_color
from .capabilities import is_onoff, is_supported_light, output_for_state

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
        self.parked = set()  # Temporarily off because a calibration curve reached zero.
        self.last_dimming = {}  # In-memory diagnostic report by group ID.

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
        return is_supported_light(state)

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

    def active_members(self, members):
        return [m for m in members if self.eligible(m) and (m in self.parked or m in self.on_members([m]))]

    def observe(self, event):
        member = event.data.get("entity_id")
        old, new = event.data.get("old_state"), event.data.get("new_state")
        if self.session and member in self.session["members"]:
            return
        if new and new.state == "on" and (not old or old.state != "on"):
            self.parked.discard(member)

    def notify(self):
        for entity in self.entities.values():
            if entity.hass and entity.entity_id:
                entity.async_write_ha_state()

    async def apply(self, group, level, *, active_only=True, members=None, context=None, track=False, group_id=None, operation="Dim"):
        plan = resolve(group, self.groups, level)
        colors = colors_for_plan(group, self.groups, level, plan)
        report = {"master":level, "active_only":active_only, "operation":operation, "lights":[]}
        try:
            return await self.send_plan(plan, active_only=active_only, members=members, context=context, colors=colors, track=track, report=report)
        finally:
            if group_id is not None:
                self.last_dimming[group_id] = report
                self.notify()

    async def send_plan(self, plan, *, active_only=True, members=None, context=None, colors=None, track=False, report=None):
        allowed = set(members) if members is not None else set(plan)
        active = self.active_members if track else self.on_members
        sent = []
        errors = []
        rows = report["lights"] if report is not None else []
        # Send one physical light at a time: avoid competing service calls on
        # shared bridges, and isolate failures rather than dropping other lights.
        for m, (value, chain) in plan.items():
            state = self.hass.states.get(m)
            binary = is_onoff(state)
            value = output_for_state(state, value)
            row = {"entity_id":m, "state":state.state if state else "missing", "target":value, "onoff":binary, "status":""}
            rows.append(row)
            if m not in allowed:
                row["status"] = "Not in selected subset"
                continue
            if not self.eligible(m):
                row["status"] = "Skipped: unavailable or unsupported"
                continue
            if active_only and m not in active([m]):
                row["status"] = "Skipped: independently off"
                continue
            try:
                if value == 0:
                    if m in self.on_members([m]):
                        await self.hass.services.async_call("light", "turn_off", {}, target={"entity_id":m}, blocking=True, context=context)
                    if track:
                        self.parked.add(m)
                    row["status"] = "Off by calibration"
                elif binary:
                    if not state or state.state != "on":
                        await self.hass.services.async_call("light", "turn_on", {}, target={"entity_id":m}, blocking=True, context=context)
                        row["status"] = "On (switch command)"
                    else:
                        row["status"] = "On (switch already on)"
                    if track:
                        self.parked.discard(m)
                else:
                    requested_color = (colors or {}).get(m)
                    attrs = color_args(state, requested_color)
                    try:
                        await self.hass.services.async_call("light", "turn_on", {"brightness_pct":value, **attrs}, target={"entity_id":m}, blocking=True, context=context)
                        row["status"] = "Brightness sent" if not attrs else "Brightness and color sent"
                        if requested_color and not attrs:
                            row["status"] += "; color unsupported"
                    except Exception as color_error:
                        if not attrs:
                            raise
                        # A rejected optional color command must not prevent dimming.
                        await self.hass.services.async_call("light", "turn_on", {"brightness_pct":value}, target={"entity_id":m}, blocking=True, context=context)
                        row["status"] = "Brightness sent; color failed: " + str(color_error)
                        _LOGGER.warning("Color command failed for %s: %s", m, color_error)
                    if track:
                        self.parked.discard(m)
                sent.append(m)
                for gid, child_level in chain:
                    entity = self.entities.get(gid)
                    if entity:
                        entity.level = child_level
            except Exception as exc:
                row["status"] = "Error: " + str(exc)
                errors.append(f"{m}: {exc}")
                _LOGGER.warning("Calibrated dimming failed for %s: %s", m, exc)
        self.notify()
        if errors:
            raise HomeAssistantError("Some light commands failed: " + "; ".join(errors))
        return len(sent)

    async def power_off(self, members, group_id, level, context=None):
        """Explicit Off addresses every eligible leaf, regardless of remembered subset."""
        rows = []
        errors = []
        try:
            for member in members:
                state = self.hass.states.get(member)
                row = {"entity_id":member, "state":state.state if state else "missing",
                       "target":0, "onoff":is_onoff(state), "status":""}
                rows.append(row)
                if not self.eligible(member):
                    row["status"] = "Skipped: unavailable or unsupported"
                    # Explicit Off cancels suppression even for unavailable members.
                    self.parked.discard(member)
                    continue
                try:
                    await self.hass.services.async_call("light", "turn_off", {}, target={"entity_id":member}, blocking=True, context=context)
                    row["status"] = "Off command sent"
                except Exception as exc:
                    row["status"] = "Error: " + str(exc)
                    errors.append(f"{member}: {exc}")
                    _LOGGER.warning("Group off failed for %s: %s", member, exc)
                finally:
                    self.parked.discard(member)
        finally:
            self.last_dimming[group_id] = {"master":level, "active_only":False, "operation":"Off (all members)", "lights":rows}
            self.notify()
        if errors:
            raise HomeAssistantError("Some off commands failed: " + "; ".join(errors))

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
        if restore:
            try:
                await async_reproduce_state(self.hass, s["snapshot"], context=context)
            finally:
                self.parked.difference_update(s["members"])
                self.parked.update(s.get("parked", []))
                self.session = None
                for gid, level in s.get("levels", {}).items():
                    entity = self.entities.get(gid)
                    if entity:
                        entity.level = level
                        if entity.hass and entity.entity_id:
                            entity.async_write_ha_state()

        else:
            self.session = None
            self.parked.difference_update(s["members"])
        self.notify()

    async def close(self):
        async with self.lock:
            await self.end_session(True)

    async def dispatch(self, op, payload, user, context):
        async with self.lock:
            if op == "list":
                return {"groups":self.list_groups(), "live_busy":self.session is not None, "version":"0.3.4"}
            if op == "diagnostics":
                gid = payload.get("id")
                if gid not in self.groups:
                    raise ValueError("Group no longer exists")
                group = self.groups[gid]
                entity = self.entities.get(gid)
                level = entity.level if entity else 50
                plan = resolve(group, self.groups, level)
                active_only = group.get("active_only", True)
                current = []
                for member, (value, _) in plan.items():
                    state = self.hass.states.get(member)
                    current.append({"entity_id":member, "state":state.state if state else "missing", "target":output_for_state(state, value), "onoff":is_onoff(state),
                                    "eligible":self.eligible(member), "parked":member in self.parked,
                                    "included":self.eligible(member) and (not active_only or member in self.active_members([member]))})
                return {"master":level, "active_only":active_only, "current":current, "last":self.last_dimming.get(gid)}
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
                s = self.session = {"token":uuid4().hex, "user":user, "members":list(plan), "direct":group["members"], "snapshot":states, "levels":levels, "root":gid, "parked":list(self.parked.intersection(plan))}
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
                if member not in s["direct"] or type(value) is not int or not 0 <= value <= 100 or not self.eligible(member):
                    raise ValueError("Invalid member or brightness")
                gid = child_id(member)
                if gid is None:
                    color = validate_color(payload.get("color"))
                    state = self.hass.states.get(member)
                    value = output_for_state(state, value)
                    if value == 0:
                        await self.hass.services.async_call("light", "turn_off", {"entity_id":member}, blocking=True, context=context)
                    elif is_onoff(state):
                        await self.hass.services.async_call("light", "turn_on", {}, target={"entity_id":member}, blocking=True, context=context)
                    else:
                        data = color_args(state, color)
                        if color and not data:
                            raise ValueError(f"{member} does not report support for this color mode")
                        await self.hass.services.async_call("light", "turn_on", {"entity_id":member, "brightness_pct":value, **data}, blocking=True, context=context)
                else:
                    child = self.groups[gid]
                    leaf_plan = resolve(child, self.groups, value, (gid,))
                    colors = colors_for_plan(child, self.groups, value, leaf_plan)
                    plan = {m: (b, [(gid, value), *chain]) for m, (b, chain) in leaf_plan.items()}
                    await self.send_plan(plan, active_only=False, context=context, colors=colors)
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
                colors = {}
                missing = []
                for m in s["direct"]:
                    gid = child_id(m)
                    if gid is not None:
                        entity = self.entities.get(gid)
                        if entity and all(self.eligible(x) for x in self.member_leaves(m)):
                            values[m] = entity.level if self.on_members(self.member_leaves(m)) or entity.level == 0 else 0
                        else:
                            missing.append(m)
                        continue
                    st = self.hass.states.get(m)
                    if st and st.state == "off":
                        values[m] = 0
                        continue
                    if st and st.state == "on" and is_onoff(st):
                        values[m] = 100
                        continue
                    b = st.attributes.get("brightness") if st and st.state == "on" else None
                    if not isinstance(b, (int,float)) or b <= 0:
                        missing.append(m)
                    else:
                        values[m] = percent(b*100/255)
                        color = capture_color(st)
                        if color is not None:
                            colors[m] = color
                return {"values":values,"colors":colors,"missing":missing}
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
