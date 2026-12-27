"""Run with python -m unittest discover -s tests."""
import importlib.util
import pathlib
import sys
import types
import unittest

root = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "calibrated_light_groups"
pkg = types.ModuleType("clg_test")
pkg.__path__ = [str(root)]
sys.modules["clg_test"] = pkg
from clg_test.hierarchy import resolve, validate_hierarchy

A, B = "a"*32, "b"*32

def group(members, values):
    return {"members":members, "points":[1,50,100], "curves":dict(zip(members, values))}

class HierarchyTests(unittest.TestCase):
    def test_composed_calibration(self):
        rooms = {A:group(["light.a"], [[1,10,100]])}
        floor = group(["group:"+A], [[1,50,100]])
        self.assertEqual(resolve(floor, rooms, 50), {"light.a":(10,[(A,50)])})
        floor["curves"]["group:"+A] = [1,25,100]
        self.assertEqual(resolve(floor, rooms, 50)["light.a"], (5,[(A,25)]))

    def test_multilevel(self):
        rooms = {A:group(["light.a"], [[1,20,100]]), B:group(["group:"+A], [[1,50,100]])}
        self.assertEqual(resolve(group(["group:"+B], [[1,50,100]]), rooms, 50)["light.a"], (20,[(B,50),(A,50)]))

    def test_overlap(self):
        rooms = {A:group(["light.a"], [[1,50,100]])}
        with self.assertRaisesRegex(ValueError, "more than once"):
            resolve(group(["group:"+A,"light.a"], [[1,50,100],[1,50,100]]), rooms)

    def test_cycle(self):
        rooms = {A:group(["group:"+B], [[1,50,100]]), B:group(["group:"+A], [[1,50,100]])}
        with self.assertRaisesRegex(ValueError, "Circular"):
            validate_hierarchy(rooms)

    def test_missing(self):
        with self.assertRaisesRegex(ValueError, "no longer exists"):
            resolve(group(["group:"+A], [[1,50,100]]), {})

    def test_child_edit_overlap_in_parent(self):
        rooms = {A:group(["light.a"], [[1,50,100]]), B:group(["group:"+A,"light.b"], [[1,50,100],[1,50,100]])}
        validate_hierarchy(rooms)
        rooms[A] = group(["light.b"], [[1,50,100]])
        with self.assertRaisesRegex(ValueError, "more than once"):
            validate_hierarchy(rooms)
