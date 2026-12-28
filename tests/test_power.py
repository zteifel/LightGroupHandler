import pathlib
import sys
import types
import unittest

root = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "calibrated_light_groups"
pkg = types.ModuleType("clg_test")
pkg.__path__ = [str(root)]
sys.modules.setdefault("clg_test", pkg)
from clg_test.power import on_targets
from clg_test.curves import validate_group

class PowerTests(unittest.TestCase):
    def test_on_all_ignores_stale_subset(self):
        self.assertEqual(on_targets(["a","b","c"], ["a","c"], [], False), ["a","b","c"])

    def test_on_all_when_partly_on(self):
        self.assertEqual(on_targets(["a","b"], ["a"], ["a"]), ["a","b"])

    def test_restore_when_requested(self):
        self.assertEqual(on_targets(["a","b"], ["a"], [], True), ["a"])

    def test_restore_when_partly_on(self):
        self.assertEqual(on_targets(["a","b"], ["a"], ["b"], True), ["b"])

    def test_fallback_if_no_remembered_available(self):
        self.assertEqual(on_targets(["a","b"], ["c"], [], True), ["a","b"])

    def test_legacy_config_defaults(self):
        group = {"name":"Room","members":["light.a"],"points":[1,100],"curves":{"light.a":[0,100]}}
        self.assertTrue(validate_group(group)["active_only"])
        self.assertFalse(validate_group(group)["restore_previous"])
