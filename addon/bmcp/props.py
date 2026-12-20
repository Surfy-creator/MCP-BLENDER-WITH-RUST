# SPDX-License-Identifier: GPL-3.0-or-later
"""prop op: set one RNA property by path, type-checked and guarded.

The guard keeps `prop` from becoming a way around `py` or around path confinement: no pointer or
collection writes, nothing under drivers or text blocks, no file/dir/expression/script-like
property, no file-path subtype."""

import re

import bpy

from . import fmt
from .ops import edit, obj

_ATTR = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_DENIED_NAMES = re.compile(r"path|dir|file|expression|script|module|bytecode|python|text", re.IGNORECASE)
_DENIED_OWNERS = {"Driver", "DriverVariable", "DriverTarget", "Text", "TextLine", "FCurve", "Library"}
# OSL script nodes can read any file. (ID names are refused too: exporters write files by them.)
_DENIED_PROPS = {"shading_system"}
_DENIED_HEAD = re.compile(r"driver|animation_data|library", re.IGNORECASE)
_DENIED_SUBTYPES = {"FILE_PATH", "DIR_PATH", "FILE_NAME", "BYTE_STRING"}
MAX_STRING = 1024
# Settings one call could freeze or crash Blender with (prop and mod alike): (owner type, name).
LIMITS = {
    ("Modifier", "levels"): 6, ("Modifier", "render_levels"): 6, ("Modifier", "count"): 1000,
    ("Modifier", "iterations"): 100, ("Modifier", "octree_depth"): 10, ("Modifier", "steps"): 1024,
    ("Modifier", "render_steps"): 1024, ("OceanModifier", "resolution"): 16,
    ("OceanModifier", "viewport_resolution"): 16, ("ParticleSettings", "count"): 100_000,
    ("ParticleSettings", "rendered_child_count"): 100, ("ParticleSettings", "child_percent"): 100,
    ("FluidDomainSettings", "resolution_max"): 256, ("CyclesRenderSettings", "samples"): 4096,
    ("SceneEEVEE", "taa_render_samples"): 4096,
}
VOXELS = 256  # voxel sizes: at most this many voxels along the object's longest side


@edit
def prop(args):
    """Set one property by RNA path.
    on: object name, or @scene @world @render
    path: str — e.g. data.size, location, modifiers["Bevel"].width, eevee.taa_render_samples
    value: bool, number, string, enum name, or a list for vectors/colors/flags
    refused: pointers, collections, file paths, drivers, scripts, text blocks"""
    on, path = args.get("on"), args.get("path")
    if not isinstance(path, str) or not 0 < len(path) <= 200:
        raise ValueError("path must be a string of at most 200 chars")
    head, _, attr = path.rpartition(".")
    if not _ATTR.match(attr):
        raise ValueError("path must end with .property_name")
    if _DENIED_HEAD.search(head):
        raise PermissionError("drivers, animation data and libraries are not settable")
    target = _resolve(_root(on), head)
    rna = target.bl_rna.properties.get(attr)
    if rna is None:
        raise KeyError(f"{type(target).__name__} has no property {attr!r}")
    check_settable(target, rna)
    if "value" not in args:
        raise ValueError("missing arg 'value'")
    value = _checked(rna, args["value"])
    check_limit(target, attr, value)
    try:
        setattr(target, attr, value)
    except TypeError as e:  # Blender's own validation (dynamic enums, ranges)
        raise ValueError(str(e).splitlines()[0][:120]) from None
    return f"{attr}={_show(getattr(target, attr))}"


def _root(on):
    scene = bpy.context.scene
    if on == "@scene":
        return scene
    if on == "@render":
        return scene.render
    if on == "@world":
        if scene.world is None:
            raise ValueError("scene has no world")
        return scene.world
    return obj(on)


def _resolve(root, head):
    if not head:
        return root
    try:
        target = root.path_resolve(head)
    except ValueError:
        raise ValueError(f"cannot resolve {head[:80]!r}") from None
    if not hasattr(target, "bl_rna"):
        raise ValueError(f"{head[:80]!r} is a value, not a struct")
    return target


def check_limit(owner, attr, value):
    """ValueError when a heavy setting goes past LIMITS (shared with mod), or a string holds
    control characters (names end up in files Blender writes and reads back)."""
    if isinstance(value, str) and any(c < " " or c == "\x7f" for c in value):
        raise ValueError(f"{attr} must not contain control characters")
    kinds, rna = set(), owner.bl_rna
    while rna is not None:  # OceanModifier → Modifier → …
        kinds.add(rna.identifier)
        rna = rna.base
    for (kind, name), top in LIMITS.items():
        if name == attr and kind in kinds and value > top:
            raise ValueError(f"{attr} is at most {top}")
    if attr == "voxel_size" and isinstance(owner, bpy.types.Modifier):
        corners = owner.id_data.bound_box  # local space, where the remesh works
        size = max(max(c[i] for c in corners) - min(c[i] for c in corners) for i in range(3))
        low = (size or 1.0) / VOXELS
        if value < low:
            raise ValueError(f"voxel_size is at least {fmt.num(low)} for this object")


def check_settable(owner, rna, *, object_pointers=False):
    """PermissionError unless `rna` on `owner` is safe to set from a request (shared with mod)."""
    if owner.bl_rna.identifier in _DENIED_OWNERS or type(owner).__name__ in _DENIED_OWNERS:
        raise PermissionError(f"{owner.bl_rna.identifier} properties are not settable")
    # Reached through a pointer (script.lines[0].body): the owning datablock decides.
    data = getattr(owner, "id_data", None)
    if type(data).__name__ in _DENIED_OWNERS:
        raise PermissionError("text blocks and libraries are not settable")
    # Preferences (py mode), window manager, screens: not scene data, never from a request.
    if not isinstance(data, bpy.types.ID) or isinstance(data, (bpy.types.WindowManager, bpy.types.Screen)):
        raise PermissionError(f"{owner.bl_rna.identifier} is not scene data")
    if rna.identifier in _DENIED_PROPS:
        raise PermissionError(f"{rna.identifier} is refused (OSL scripts can read any file)")
    if rna.identifier == "name" and isinstance(owner, bpy.types.ID):
        raise PermissionError("datablock names are refused here (rename objects with rename)")
    if rna.type == "COLLECTION" or (rna.type == "POINTER" and not (
            object_pointers and rna.fixed_type.identifier == "Object")):
        raise PermissionError(f"{rna.identifier}: pointer and collection properties are not settable")
    if rna.is_readonly:
        raise PermissionError(f"{rna.identifier} is read-only")
    if rna.subtype in _DENIED_SUBTYPES or (
            rna.type == "STRING" and _DENIED_NAMES.search(rna.identifier)):
        raise PermissionError(f"{rna.identifier} is refused (files, scripts and text)")


def _checked(rna, v):
    """`v` converted to what `rna` accepts, or ValueError."""
    if rna.type == "ENUM":
        return _enum(rna, v)
    length = getattr(rna, "array_length", 0)
    if length:
        if not isinstance(v, list) or len(v) != length:
            raise ValueError(f"{rna.identifier} needs a list of {length}")
        return [_scalar(rna, x) for x in v]
    return _scalar(rna, v)


def _scalar(rna, v):
    kind = rna.type
    if kind == "BOOLEAN" and isinstance(v, bool):
        return v
    if kind in {"INT", "FLOAT"} and isinstance(v, (int, float)) and not isinstance(v, bool):
        if kind == "INT" and not float(v).is_integer():
            raise ValueError(f"{rna.identifier} needs an integer")
        if not rna.hard_min <= v <= rna.hard_max:
            raise ValueError(f"{rna.identifier} must be in [{fmt.num(rna.hard_min)}, "
                             f"{fmt.num(rna.hard_max)}]")
        return int(v) if kind == "INT" else float(v)
    if kind == "STRING" and isinstance(v, str):
        limit = rna.length_max or MAX_STRING
        if len(v) > min(limit, MAX_STRING):
            raise ValueError(f"{rna.identifier} is limited to {min(limit, MAX_STRING)} chars")
        return v
    raise ValueError(f"{rna.identifier} needs a {kind.lower()}")


def _enum(rna, v):
    """Names only; Blender checks them on assignment (some enums are dynamic, e.g. engines)."""
    if rna.is_enum_flag and isinstance(v, list) and all(isinstance(x, str) for x in v):
        return set(v)
    if not rna.is_enum_flag and isinstance(v, str):
        return v
    raise ValueError(f"{rna.identifier} takes {'a list of names' if rna.is_enum_flag else 'a name'}")


def _show(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return fmt.num(v)
    if isinstance(v, str):
        return v[:40]
    try:
        return fmt.vec(v)
    except (TypeError, ValueError):
        return str(v)[:40]
