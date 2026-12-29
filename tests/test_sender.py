import asyncio
import pathlib
import sys
import types
import unittest

root = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "calibrated_light_groups"
pkg = types.ModuleType("clg_test")
pkg.__path__ = [str(root)]
sys.modules.setdefault("clg_test", pkg)
from clg_test.sender import Batch, Sender, REPLACED, PENDING


class Services:
    def __init__(self):
        self.calls = []
        self.gates = {}   # entity ID -> event that holds its calls back
        self.fail = None  # callable(entity ID, data) -> error text or None

    async def async_call(self, domain, service, data, target, blocking, context):
        entity_id = target["entity_id"]
        self.calls.append((entity_id, service, data))
        if entity_id in self.gates:
            await self.gates[entity_id].wait()
        if self.fail and (error := self.fail(entity_id, data)):
            raise RuntimeError(error)


class Hass:
    def __init__(self):
        self.services = Services()

    def async_create_task(self, coro, name=None, eager_start=False):
        return asyncio.get_running_loop().create_task(coro)


class SenderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hass = Hass()
        self.sender = Sender(self.hass)
        self.calls = self.hass.services.calls

    def hold(self, entity_id):
        gate = self.hass.services.gates[entity_id] = asyncio.Event()
        return gate

    async def test_slow_light_does_not_delay_another(self):
        self.hold("light.slow")
        slow = self.sender.submit("light.slow", "turn_on", {"brightness_pct": 40})
        fast = self.sender.submit("light.fast", "turn_on", {"brightness_pct": 40}, status="Brightness sent")
        self.assertEqual(await asyncio.wait_for(fast, 1), ("Brightness sent", None))
        self.assertFalse(slow.done())

    async def test_busy_light_gets_only_the_newest_command(self):
        gate = self.hold("light.slow")
        first = self.sender.submit("light.slow", "turn_on", {"brightness_pct": 10})
        await asyncio.sleep(0)
        second = self.sender.submit("light.slow", "turn_on", {"brightness_pct": 20})
        third = self.sender.submit("light.slow", "turn_off")
        self.assertEqual(second.result(), (REPLACED, None))
        self.assertIs(self.sender.intent("light.slow"), False)
        gate.set()
        await asyncio.wait_for(third, 1)
        self.assertEqual(first.result(), ("Sent", None))
        self.assertEqual(self.calls, [("light.slow", "turn_on", {"brightness_pct": 10}), ("light.slow", "turn_off", {})])
        await asyncio.sleep(0)
        self.assertIsNone(self.sender.intent("light.slow"))
        self.assertFalse(self.sender.busy("light.slow"))

    async def test_failure_is_reported_and_light_stays_usable(self):
        self.hass.services.fail = lambda entity_id, data: "no route" if data.get("brightness_pct") == 10 else None
        self.assertEqual(await self.sender.submit("light.a", "turn_on", {"brightness_pct": 10}), ("Error: no route", "no route"))
        self.assertEqual(await self.sender.submit("light.a", "turn_on", {"brightness_pct": 20}), ("Sent", None))

    async def test_brightness_is_retried_without_rejected_color(self):
        self.hass.services.fail = lambda entity_id, data: "bad color" if "color_temp_kelvin" in data else None
        status, error = await self.sender.submit(
            "light.a", "turn_on", {"brightness_pct": 10, "color_temp_kelvin": 2700}, fallback={"brightness_pct": 10})
        self.assertEqual((status, error), ("Brightness sent; color failed: bad color", None))
        self.assertEqual(self.calls[-1], ("light.a", "turn_on", {"brightness_pct": 10}))

    async def test_group_command_stops_waiting_for_a_slow_light(self):
        gate = self.hold("light.slow")
        rows = {m: {"status": ""} for m in ("light.slow", "light.fast")}
        batch = Batch()
        for m, row in rows.items():
            batch.add(m, row, self.sender.submit(m, "turn_on", {"brightness_pct": 40}, status="Brightness sent"))
        self.assertEqual(await asyncio.wait_for(batch.finish(limit=0.05), 1), 2)
        self.assertEqual({m: row["status"] for m, row in rows.items()}, {"light.slow": PENDING, "light.fast": "Brightness sent"})
        gate.set()
        await self.sender.drain(["light.slow"])
        await asyncio.sleep(0)
        self.assertEqual(rows["light.slow"]["status"], "Brightness sent")


if __name__ == "__main__":
    unittest.main()
