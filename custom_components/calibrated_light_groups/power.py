"""Power target selection, independent of slider filtering."""

def on_targets(available, remembered, active, restore_previous=False):
    """Explicit on defaults to every available physical member.

    The optional restore mode restores the last active subset when the group
    is off. When already partially on, retain its currently active members.
    """
    if not restore_previous:
        return list(available)
    active_set = set(active)
    remembered_set = set(remembered)
    selected = [m for m in available if m in (active_set or remembered_set)]
    return selected or list(available)
