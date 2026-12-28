import pathlib
import sys
import types
import unittest

root = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "calibrated_light_groups"
pkg = types.ModuleType("clg_test")
pkg.__path__ = [str(root)]
sys.modules.setdefault("clg_test", pkg)
from clg_test.capabilities import is_onoff, is_supported_light, output_for_state

def state(modes, value="on", **attrs):
    return types.SimpleNamespace(state=value, attributes={"supported_color_modes":modes, **attrs})

class CapabilityTests(unittest.TestCase):
    def test_switch_as_light(self):
        s = state(["onoff"], entity_id="switch.lamp")
        self.assertTrue(is_supported_light(s))
        self.assertTrue(is_onoff(s))
        self.assertEqual(output_for_state(s,49),0)
        self.assertEqual(output_for_state(s,50),100)

    def test_dimmable_unchanged(self):
        s = state(["brightness"])
        self.assertTrue(is_supported_light(s))
        self.assertFalse(is_onoff(s))
        self.assertEqual(output_for_state(s,49),49)

    def test_group_not_leaf(self):
        self.assertFalse(is_supported_light(state(["onoff"], entity_id=["light.a","light.b"])))

    def test_off_and_unavailable(self):
        self.assertTrue(is_supported_light(state(["onoff"], "off")))
        self.assertFalse(is_supported_light(state(["onoff"], "unavailable")))
        self.assertFalse(is_supported_light(state(["unknown"])))
