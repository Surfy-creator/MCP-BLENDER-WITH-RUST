# SPDX-License-Identifier: GPL-3.0-or-later
"""scene op: one row per object, and revisions so a later read returns only what changed."""

import fnmatch
import math

import bpy
from mathutils import Quaternion, Vector

from . import fmt
from .ops import tool, want

DEFAULT = ("name", "type", "loc")
KEEP = 8  # snapshots kept for `since`
_FLAT = str.maketrans("\t\r\n", "   ")  # a name must not break the table


@tool
def scene(args, server):
    """Scene objects: header `rev N · file · count`, then one row per object, sorted by name.
    fields: comma list; default name,type,loc. name type loc rot(deg XYZ) scale dims
    bounds(world AABB min;max) verts tris mats mods parent coll(first) hide(h = hidden)
    filter: object type (MESH, LIGHT, ...) or name glob; limit: rows (default 50)
    since: rev of an earlier read; only added/changed rows, then a `removed:` line"""
    fields = _fields(want(args, "fields", "str", ""))
    match = _matcher(want(args, "filter", "str", ""))
    limit = want(args, "limit", "int", fmt.LIMIT)
    since = want(args, "since", "int", None)
    owner = bpy.context.scene.session_uid  # new on every file load, never reused
    base = None if since is None else HISTORY.base(owner, since)
    bpy.context.view_layer.update()  # matrix_world, dimensions and bounds current
    rows ={o.name: _row(o) for o in bpy.context.scene.objects}
    snap = {n: (r["type"], hash(tuple(r[f] for f in FIELDS[1:]))) for n, r in rows.items()}
    rev = HISTORY.add(owner, snap)
    names = sorted(n for n, r in rows.items() if match(n, r["type"]))
    lines = [f"rev {rev} · {_blend_name()} · {len(names)} objects"]
    removed = []
    if base is not None:
        names, removed = _delta(base, snap, names, match)
    if names:
        lines.append(fmt.table(fields, [[rows[n][f] for f in fields] for n in names], limit))
    if removed:
        lines.append(_removed_line(removed, limit))
    return "\n".join(lines)


def _delta(base, snap, names, match):
    """(names added or changed since `base`, names in `base` gone now), both filtered."""
    changed = [n for n in names if base.get(n) != snap[n]]
    removed = sorted(n for n, (kind, _) in base.items() if n not in snap and match(n, kind))
    return changed, removed


def _removed_line(names, limit):
    limit = max(0, limit)
    more = f" … {len(names) - limit} more" if len(names) > limit else ""
    return "removed: " + ",".join(_flat(n) for n in names[:limit]) + more


class _History:
    """The last KEEP snapshots of one scene; another scene (a file load) forgets them."""

    def __init__(self):
        self.owner = None
        self.snaps = {}
        self.rev = 0  # never reset, so an old rev cannot alias a new one

    def base(self, owner, since):
        snap = self.snaps.get(since) if owner == self.owner else None
        if snap is None:
            raise ValueError(f"rev {since} unknown; read scene without since")
        return snap

    def add(self, owner, snap):
        if owner != self.owner:
            self.owner, self.snaps = owner, {}
        self.rev += 1
        self.snaps[self.rev] = snap
        self.snaps.pop(self.rev - KEEP, None)
        return self.rev


HISTORY = _History()


def _fields(raw):
    asked = [f.strip().lower() for f in raw.split(",") if f.strip()]
    bad = [f for f in asked if f not in FIELDS]
    if bad:
        raise ValueError(f"fields are {','.join(FIELDS)}; unknown {bad[0][:40]!r}")
    if not asked:
        return DEFAULT
    return ("name", *dict.fromkeys(f for f in asked if f != "name"))


def _matcher(pattern):
    """(name, type) -> bool: a type name matches the type, anything else is a name glob."""
    if not pattern:
        return lambda name, kind: True
    wanted = pattern.upper()
    if wanted in _object_types():
        return lambda name, kind: kind == wanted
    return lambda name, kind: fnmatch.fnmatchcase(name, pattern)


def _object_types():
    return {e.identifier for e in bpy.types.Object.bl_rna.properties["type"].enum_items}


def _blend_name():
    return _flat(bpy.path.basename(bpy.data.filepath)) or "unsaved"


def _row(o):
    """Every field of `o` as display text; the snapshot hashes them all."""
    return {f: str(cell(o)) for f, cell in _CELLS.items()}


def _flat(text):
    return str(text).translate(_FLAT)


def _names(items):
    return "|".join(_flat(n) for n in items) or "-"


def _rot(o):
    return fmt.vec(math.degrees(a) for a in _euler_xyz(o))


def _euler_xyz(o):
    """Rotation as XYZ Euler from the rotation properties (exact under negative scale)."""
    mode = o.rotation_mode
    if mode == "XYZ":
        return o.rotation_euler
    if mode == "QUATERNION":
        return o.rotation_quaternion.to_euler("XYZ")
    if mode == "AXIS_ANGLE":
        angle, *axis = o.rotation_axis_angle
        return Quaternion(axis, angle).to_euler("XYZ")
    return o.rotation_euler.to_matrix().to_euler("XYZ")  # the Euler carries its order


def _dims(o):
    return fmt.vec(o.dimensions) if any(o.dimensions) else "-"


def _bounds(o):
    if not any(o.dimensions):
        return "-"  # no geometry (camera, light, empty): loc says where it is
    axes = list(zip(*(o.matrix_world @ Vector(c) for c in o.bound_box)))
    return f"{fmt.vec(min(a) for a in axes)};{fmt.vec(max(a) for a in axes)}"


def _mesh_count(o, count):
    return count(o.data) if o.type == "MESH" else "-"


def _tris(me):
    return len(me.loops) - 2 * len(me.polygons)  # = sum of (corners - 2) over faces


_CELLS = {
    "name": lambda o: _flat(o.name),
    "type": lambda o: o.type,
    "loc": lambda o: fmt.vec(o.location),
    "rot": _rot,
    "scale": lambda o: fmt.vec(o.scale),
    "dims": _dims,
    "bounds": _bounds,
    "verts": lambda o: _mesh_count(o, lambda me: len(me.vertices)),
    "tris": lambda o: _mesh_count(o, _tris),
    "mats": lambda o: _names(s.material.name for s in o.material_slots if s.material),
    "mods": lambda o: _names(m.name for m in o.modifiers),
    "parent": lambda o: _flat(o.parent.name) if o.parent else "-",
    "coll": lambda o: _names(c.name for c in o.users_collection[:1]),
    "hide": lambda o: "-" if o.visible_get() else "h",
}
FIELDS = tuple(_CELLS)
