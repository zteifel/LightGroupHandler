"""Pure hierarchy traversal. Child references use persistent group IDs."""
from .curves import interpolate, percent

PREFIX = "group:"


def child_id(member):
    return member[len(PREFIX):] if member.startswith(PREFIX) else None


def resolve(group, groups, level=50, ancestors=()):
    """Return {physical entity: (brightness, [(child ID, master level), ...])}.

    Reject cycles, dangling references and ambiguous duplicate physical lights.
    Each group may map the incoming level to a different level for each child.
    """
    result = {}
    for member in group["members"]:
        value = 0 if level <= 0 else percent(interpolate(group["points"], group["curves"][member], level))
        gid = child_id(member)
        if gid is None:
            nested = {member: (value, [])}
        else:
            if gid in ancestors:
                raise ValueError("Circular calibrated group reference")
            if gid not in groups:
                raise ValueError("Child group no longer exists: " + gid)
            nested = {
                leaf: (brightness, [(gid, value), *chain])
                for leaf, (brightness, chain) in resolve(
                    groups[gid], groups, value, (*ancestors, gid)
                ).items()
            }
        for leaf, item in nested.items():
            if leaf in result:
                raise ValueError("Light appears more than once in this hierarchy: " + leaf)
            result[leaf] = item
    return result


def validate_hierarchy(groups):
    for gid, group in groups.items():
        resolve(group, groups, ancestors=(gid,))
