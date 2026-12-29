"""Group commands against lights that answer slowly, inside Home Assistant.

Needs pytest-homeassistant-custom-component; run with python -m pytest.
"""
import asyncio
import unittest

try:
    import pytest
    from pytest_homeassistant_custom_component.common import MockConfigEntry
except ImportError:
    raise unittest.SkipTest("pytest-homeassistant-custom-component is not installed")

from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from custom_components.calibrated_light_groups import sender
from custom_components.calibrated_light_groups.const import DOMAIN
from custom_components.calibrated_light_groups.manager import Manager

ROOM_A, ROOM_B, FLOOR = "a" * 32, "b" * 32, "f" * 32


def group(name, members, **settings):
    return {"name": name, "members": members, "points": [1, 100], "curves": {m: [1, 100] for m in members},
            "colors": {}, "active_only": False, "restore_previous": False, **settings}


class Lamp(LightEntity):
    """A light whose commands can be held back, like a lamp with a bad link."""
    _attr_should_poll = False
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_color_mode = ColorMode.BRIGHTNESS

    def __init__(self, name, log):
        self._attr_name = name
        self._attr_unique_id = name
        self._attr_is_on = False
        self._attr_brightness = None
        self.log = log
        self.gate = None
        self.error = None

    async def _answer(self):
        if self.gate:
            await self.gate.wait()
        if self.error:
            raise HomeAssistantError(self.error)

    async def async_turn_on(self, **kwargs):
        self.log.append((self.entity_id, kwargs.get("brightness")))
        await self._answer()
        self._attr_is_on = True
        self._attr_brightness = kwargs.get("brightness", self._attr_brightness or 255)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs):
        self.log.append((self.entity_id, "off"))
        await self._answer()
        self._attr_is_on = False
        self.async_write_ha_state()


class Home:
    def __init__(self, hass, lamps, log):
        self.hass, self.lamps, self.log = hass, lamps, log

    def hold(self, name):
        gate = self.lamps[name].gate = asyncio.Event()
        return gate

    def call(self, service, entity_id, **data):
        return self.hass.async_create_task(self.hass.services.async_call(
            "light", service, {"entity_id": entity_id, **data}, blocking=True))

    async def run(self, service, entity_id, **data):
        return await asyncio.wait_for(self.call(service, entity_id, **data), 5)

    def sent(self, name):
        return [value for entity_id, value in self.log if entity_id == "light." + name]

    def state(self, entity_id):
        return self.hass.states.get(entity_id)


@pytest.fixture
async def home(hass, enable_custom_integrations, hass_storage, monkeypatch):
    monkeypatch.setattr(sender, "WAIT_LIMIT", 0.05)
    hass_storage[DOMAIN] = {"version": 1, "key": DOMAIN, "data": {"groups": {
        ROOM_A: group("Room A", ["light.a1", "light.a2"]),
        ROOM_B: group("Room B", ["light.b1", "light.b2"]),
        FLOOR: group("Floor", ["group:" + ROOM_A, "group:" + ROOM_B]),
    }}}
    assert await async_setup_component(hass, "light", {})
    log = []
    lamps = {name: Lamp(name, log) for name in ("a1", "a2", "b1", "b2")}
    await hass.data["light"].async_add_entities(list(lamps.values()))
    # Only the light platform: the sidebar panel needs the frontend package.
    hass.config.components.update({"http", "frontend", "panel_custom", DOMAIN})
    manager = hass.data[DOMAIN] = Manager(hass)
    await manager.load()
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.LOADED)
    await hass.config_entries.async_forward_entry_setups(entry, ["light"])
    await hass.async_block_till_done()
    assert hass.states.get("light.floor_calibrated")
    return Home(hass, lamps, log)


async def test_group_command_returns_while_a_slow_lamp_is_still_answering(home):
    gate = home.hold("a1")
    await home.run("turn_on", "light.floor_calibrated", brightness_pct=40)
    assert home.state("light.a2").attributes["brightness"] == 102
    assert home.state("light.b1").state == "on" and home.state("light.b2").state == "on"
    assert home.state("light.a1").state == "off"
    assert home.state("light.floor_calibrated").state == "on"
    gate.set()
    await home.hass.async_block_till_done()
    assert home.state("light.a1").attributes["brightness"] == 102


async def test_another_group_is_not_held_up_by_a_slow_lamp(home):
    home.hold("a1")
    await home.run("turn_on", "light.room_a_calibrated", brightness_pct=40)
    await home.run("turn_on", "light.room_b_calibrated", brightness_pct=60)
    assert home.state("light.b1").attributes["brightness"] == 153
    assert home.state("light.b2").attributes["brightness"] == 153


async def test_slow_lamp_skips_to_the_newest_level(home):
    gate = home.hold("a1")
    for level in (10, 20, 30, 40):
        await home.run("turn_on", "light.floor_calibrated", brightness_pct=level)
    assert home.sent("a2") == [26, 51, 76, 102]
    gate.set()
    await home.hass.async_block_till_done()
    assert home.sent("a1") == [26, 102]
    assert home.state("light.a1").attributes["brightness"] == 102


async def test_off_wins_over_a_level_still_waiting_for_a_slow_lamp(home):
    await home.run("turn_on", "light.floor_calibrated", brightness_pct=50)
    gate = home.hold("a1")
    await home.run("turn_on", "light.floor_calibrated", brightness_pct=60)
    await home.run("turn_on", "light.floor_calibrated", brightness_pct=70)
    await home.run("turn_off", "light.floor_calibrated")
    assert home.state("light.floor_calibrated").state == "off"
    gate.set()
    await home.hass.async_block_till_done()
    assert home.sent("a1") == [128, 153, "off"]
    assert all(home.state("light." + name).state == "off" for name in home.lamps)
    assert home.state("light.floor_calibrated").state == "off"


async def test_active_only_dimming_includes_a_lamp_still_being_switched_on(home):
    manager = home.hass.data[DOMAIN]
    manager.groups[ROOM_A]["active_only"] = True
    gate = home.hold("a1")
    await home.run("turn_on", "light.room_a_calibrated")
    await home.run("turn_on", "light.room_a_calibrated", brightness_pct=20)
    gate.set()
    await home.hass.async_block_till_done()
    assert home.state("light.a1").attributes["brightness"] == 51
    assert home.state("light.a2").attributes["brightness"] == 51


async def test_failing_lamp_is_reported_and_the_others_still_change(home):
    home.lamps["a1"].error = "no answer"
    with pytest.raises(HomeAssistantError, match="light.a1: no answer"):
        await home.run("turn_on", "light.room_a_calibrated", brightness_pct=40)
    assert home.state("light.a2").attributes["brightness"] == 102
    report = home.hass.data[DOMAIN].last_dimming[ROOM_A]
    assert {row["entity_id"]: row["status"] for row in report["lights"]} == {
        "light.a1": "Error: no answer", "light.a2": "Brightness sent"}


async def test_lamp_that_never_answers_is_given_up(home, monkeypatch):
    monkeypatch.setattr(sender, "CALL_LIMIT", 0.1)
    home.hold("a1")
    await home.run("turn_on", "light.room_a_calibrated", brightness_pct=40)
    await asyncio.sleep(0.2)
    home.lamps["a1"].gate = None
    await home.run("turn_on", "light.room_a_calibrated", brightness_pct=60)
    await home.hass.async_block_till_done()
    assert home.state("light.a1").attributes["brightness"] == 153


async def test_live_calibration_goes_through_the_same_queue_and_restores(home):
    manager = home.hass.data[DOMAIN]
    await home.run("turn_on", "light.room_a_calibrated", brightness_pct=40)
    draft = {**group("Room A", ["light.a1", "light.a2"]), "id": ROOM_A}
    token = (await manager.dispatch("start", {"group": draft}, "admin", None))["token"]
    with pytest.raises(HomeAssistantError, match="live calibration"):
        await home.run("turn_on", "light.room_a_calibrated", brightness_pct=80)
    await manager.dispatch("adjust", {"token": token, "member": "light.a1", "value": 10}, "admin", None)
    assert home.state("light.a1").attributes["brightness"] == 26
    await manager.dispatch("adjust", {"token": token, "member": "light.a2", "value": 0}, "admin", None)
    assert home.state("light.a2").state == "off"
    home.lamps["a2"].error = "no answer"
    with pytest.raises(HomeAssistantError, match="no answer"):
        await manager.dispatch("adjust", {"token": token, "member": "light.a2", "value": 30}, "admin", None)
    home.lamps["a2"].error = None
    assert (await manager.dispatch("preview", {"token": token, "group": draft, "level": 60}, "admin", None)) == {"count": 2}
    assert home.state("light.a2").attributes["brightness"] == 153
    # A command still on its way must not land after the restore.
    gate = home.hold("a1")
    await manager.dispatch("preview", {"token": token, "group": draft, "level": 90}, "admin", None)
    home.hass.loop.call_later(0.1, gate.set)
    await manager.dispatch("end", {"token": token, "restore": True}, "admin", None)
    await home.hass.async_block_till_done()
    assert home.state("light.a1").attributes["brightness"] == 102
    assert home.state("light.a2").attributes["brightness"] == 102
    assert home.sent("a1")[-2:] == [230, 102]


async def test_lamp_dimmed_to_zero_comes_back_when_the_level_is_raised(home):
    manager = home.hass.data[DOMAIN]
    manager.groups[ROOM_A].update(active_only=True, curves={"light.a1": [0, 100], "light.a2": [1, 100]}, points=[50, 100])
    await home.run("turn_on", "light.room_a_calibrated")
    gate = home.hold("a1")
    await home.run("turn_on", "light.room_a_calibrated", brightness_pct=80)
    await home.run("turn_on", "light.room_a_calibrated", brightness_pct=50)
    gate.set()
    await home.hass.async_block_till_done()
    assert home.state("light.a1").state == "off"
    assert home.state("light.room_a_calibrated").state == "on"
    await home.run("turn_on", "light.room_a_calibrated", brightness_pct=100)
    await home.hass.async_block_till_done()
    assert home.state("light.a1").attributes["brightness"] == 255


async def test_entity_leaves_home_assistants_own_group_attribute_alone(home, caplog):
    entity = home.hass.data[DOMAIN].entities[FLOOR]
    assert entity.group is None
    assert "`group` attribute" not in caplog.text
    attributes = home.state("light.floor_calibrated").attributes
    assert attributes["entity_id"] == ["light.a1", "light.a2", "light.b1", "light.b2"]
    assert attributes["group_members"] == ["group:" + ROOM_A, "group:" + ROOM_B]
