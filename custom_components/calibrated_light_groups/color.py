"""Optional color calibration: hue/saturation or white temperature."""
import math

COLOR_MODES = {"hs", "xy", "rgb", "rgbw", "rgbww"}


def numeric(v, lo, hi):
    return type(v) in (float, int) and math.isfinite(v) and lo <= v <= hi


def validate_color(value):
    if value is None:
        return None
    if isinstance(value, dict):
        if value.get("mode") == "hs" and numeric(value.get("h"), 0, 360) and numeric(value.get("s"), 0, 100):
            return {"mode": "hs", "h": round(value["h"] % 360, 2), "s": round(value["s"], 2)}
        if value.get("mode") == "temp" and numeric(value.get("kelvin"), 1000, 20000):
            return {"mode": "temp", "kelvin": round(value["kelvin"])}
    raise ValueError("Invalid color calibration")


def color_at(points, colors, level):
    if level <= points[0]:
        return colors[0]
    if level >= points[-1]:
        return colors[-1]
    for i in range(1, len(points)):
        if level == points[i]:
            return colors[i]
        if level < points[i]:
            a, b = colors[i-1:i+1]
            t = (level-points[i-1])/(points[i]-points[i-1])
            if not a or not b or a["mode"] != b["mode"]:
                return a if t < .5 else b
            if a["mode"] == "temp":
                return {"mode": "temp", "kelvin": round(a["kelvin"]+(b["kelvin"]-a["kelvin"])*t)}
            h1, h2 = a["h"], b["h"]
            # Achromatic points have no meaningful hue.
            if a["s"] == 0:
                h1 = h2
            if b["s"] == 0:
                h2 = h1
            delta = (h2-h1+180)%360-180
            return {"mode": "hs", "h": round((h1+delta*t)%360, 2), "s": round(a["s"]+(b["s"]-a["s"])*t, 2)}
    return None


def color_args(state, color):
    if not state or not color:
        return {}
    attrs = state.attributes
    modes = set(attrs.get("supported_color_modes") or [])
    if color["mode"] == "temp" and "color_temp" in modes:
        lo = attrs.get("min_color_temp_kelvin") or 2000
        hi = attrs.get("max_color_temp_kelvin") or 6500
        return {"color_temp_kelvin": max(lo, min(hi, color["kelvin"]))}
    if color["mode"] == "hs" and modes & COLOR_MODES:
        return {"hs_color": (color["h"], color["s"])}
    return {}


def capture_color(state):
    if not state or state.state != "on":
        return None
    a = state.attributes
    mode = a.get("color_mode")
    if mode == "color_temp" and numeric(a.get("color_temp_kelvin"), 1000, 20000):
        return {"mode": "temp", "kelvin": round(a["color_temp_kelvin"])}
    hs = a.get("hs_color")
    if mode in COLOR_MODES and isinstance(hs, (tuple, list)) and len(hs) == 2:
        try:
            return validate_color({"mode":"hs", "h":hs[0], "s":hs[1]})
        except ValueError:
            pass
    return None


def colors_for_plan(group, groups, level, plan):
    result = {}
    for member, (_, chain) in plan.items():
        owner, x = (groups[chain[-1][0]], chain[-1][1]) if chain else (group, level)
        colors = owner.get("colors", {}).get(member)
        if colors:
            result[member] = color_at(owner["points"], colors, x)
    return result
