"""Capability helpers shared by editor operations and runtime dimming."""

def is_onoff(state):
    return bool(state and set(state.attributes.get("supported_color_modes") or []) == {"onoff"})


def is_supported_light(state):
    if not state or state.state in ("unknown", "unavailable"):
        return False
    attrs = state.attributes
    # Native groups expose a list of light members. A single wrapped switch is
    # not a light group; only the light entity itself is controlled.
    members = attrs.get("entity_id")
    if isinstance(members, (list, tuple, set)):
        return False
    if isinstance(members, str) and not members.startswith("switch."):
        return False
    modes = set(attrs.get("supported_color_modes") or [])
    return bool(modes - {"unknown"})


def output_for_state(state, value):
    """Binary lights change state at the midpoint of interpolated 0/100 outputs."""
    return (100 if value >= 50 else 0) if is_onoff(state) else value
