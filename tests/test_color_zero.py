import pathlib
import sys
import types
import unittest

root = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "calibrated_light_groups"
pkg = types.ModuleType("clg_test")
pkg.__path__ = [str(root)]
sys.modules.setdefault("clg_test", pkg)
from clg_test.curves import validate_group, percent
from clg_test.hierarchy import resolve
from clg_test.color import color_at, colors_for_plan, color_args

class ColorZeroTests(unittest.TestCase):
    def group(self):
        return {"name":"Room","members":["light.a"],"points":[1,100],"curves":{"light.a":[0,100]}}

    def test_zero_and_positive(self):
        g = validate_group(self.group())
        self.assertEqual(resolve(g, {}, 1)["light.a"][0], 0)
        self.assertEqual(resolve(g, {}, 100)["light.a"][0], 100)
        self.assertEqual(percent(.1), 1)

    def test_parent_zero_overrides_child_minimum(self):
        gid = "a"*32
        g = self.group()
        g["curves"]["light.a"] = [20,100]
        parent = {"members":["group:"+gid],"points":[1,100],"curves":{"group:"+gid:[0,100]}}
        self.assertEqual(resolve(parent, {gid:g}, 1)["light.a"], (0,[(gid,0)]))

    def test_kelvin(self):
        p = [1,99]
        c = [{"mode":"temp","kelvin":2200},{"mode":"temp","kelvin":4200}]
        self.assertEqual(color_at(p,c,50)["kelvin"],3200)

    def test_hue_wrap(self):
        c = [{"mode":"hs","h":350,"s":100},{"mode":"hs","h":10,"s":50}]
        self.assertEqual(color_at([1,99],c,50),{"mode":"hs","h":0.0,"s":75.0})

    def test_mixed_mode(self):
        c = [None,{"mode":"temp","kelvin":3000}]
        self.assertIsNone(color_at([1,99],c,25))
        self.assertEqual(color_at([1,99],c,75),c[1])

    def test_old_group(self):
        self.assertEqual(validate_group(self.group())["colors"],{})

    def test_child_color(self):
        g = self.group()
        g["colors"] = {"light.a":[{"mode":"temp","kelvin":2200},{"mode":"temp","kelvin":4200}]}
        gid = "b"*32
        parent = {"members":["group:"+gid],"points":[1,100],"curves":{"group:"+gid:[1,100]}}
        plan = resolve(parent,{gid:g},100)
        self.assertEqual(colors_for_plan(parent,{gid:g},100,plan)["light.a"]["kelvin"],4200)

    def test_device_limits(self):
        state = types.SimpleNamespace(attributes={"supported_color_modes":["color_temp"],"min_color_temp_kelvin":2700,"max_color_temp_kelvin":5000})
        self.assertEqual(color_args(state,{"mode":"temp","kelvin":2200}),{"color_temp_kelvin":2700})
        self.assertEqual(color_args(state,{"mode":"hs","h":0,"s":100}),{})

    def test_new_defaults_and_legacy_mode(self):
        from clg_test.curves import distribute
        self.assertEqual(distribute(5), [1,10,25,50,100])
        g = self.group()
        self.assertTrue(validate_group(g)["active_only"])
        g["active_only"] = False
        self.assertFalse(validate_group(g)["active_only"])
