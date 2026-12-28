"""Pure calibration functions. All values use integer percentages."""
import re
from .color import validate_color


def distribute(count):
    if type(count) is not int or not 2 <= count <= 12:
        raise ValueError("Choose between 2 and 12 calibration points")
    if count == 5:
        return [1, 10, 25, 50, 100]
    return [max(1, int(i * 100 / (count - 1) + .5)) for i in range(count)]


def interpolate(points, values, level):
    if level <= points[0]:
        return values[0]
    if level >= points[-1]:
        return values[-1]
    for i in range(1, len(points)):
        if level <= points[i]:
            ratio = (level - points[i-1]) / (points[i] - points[i-1])
            return values[i-1] + ratio * (values[i] - values[i-1])
    raise ValueError("Invalid calibration")


def percent(value):
    return 0 if value <= 0 else max(1, min(100, int(value + .5)))


def validate_group(raw):
    name = raw.get("name")
    members = raw.get("members")
    points = raw.get("points")
    curves = raw.get("curves")
    if not isinstance(name, str) or not name.strip() or len(name) > 100:
        raise ValueError("Enter a group name (1–100 characters)")
    if not isinstance(members, list) or not 1 <= len(members) <= 100:
        raise ValueError("Select 1–100 lights or calibrated groups")
    if any(not isinstance(m, str) or not re.fullmatch(r"(?:light\.[a-z0-9_]+|group:[a-f0-9]{32})", m) for m in members) or len(set(members)) != len(members):
        raise ValueError("Invalid or duplicated member")
    if not isinstance(points, list) or not 2 <= len(points) <= 12 or any(type(p) is not int or not 1 <= p <= 100 for p in points) or points != sorted(set(points)):
        raise ValueError("Use 2–12 unique, ascending points from 1 to 100")
    if not isinstance(curves, dict) or set(curves) != set(members):
        raise ValueError("Each light needs a curve")
    for values in curves.values():
        if not isinstance(values, list) or len(values) != len(points) or any(type(v) is not int or not 0 <= v <= 100 for v in values):
            raise ValueError("Every calibration brightness must be 0–100%")
    raw_colors = raw.get("colors", {})
    if not isinstance(raw_colors, dict):
        raise ValueError("Invalid color profiles")
    colors = {}
    for member, values in raw_colors.items():
        if member not in members or not member.startswith("light.") or not isinstance(values, list) or len(values) != len(points):
            raise ValueError("Color profiles must match physical lights and calibration points")
        colors[member] = [validate_color(v) for v in values]
    active_only = raw.get("active_only", True)
    if type(active_only) is not bool:
        raise ValueError("Invalid dimming mode")
    restore_previous = raw.get("restore_previous", False)
    if type(restore_previous) is not bool:
        raise ValueError("Invalid power restore mode")
    return {"name": name.strip(), "members": members.copy(), "points": points.copy(), "curves": {m: curves[m].copy() for m in members}, "colors": colors, "active_only": active_only, "restore_previous": restore_previous}
