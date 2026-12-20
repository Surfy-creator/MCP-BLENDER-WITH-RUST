# SPDX-License-Identifier: GPL-3.0-or-later
"""Edit ops: create, transform, organise, shade and reshape objects inside an `ops` batch.

Mesh data is changed through bmesh and the data API; the few operators (modifier apply, UV)
run on one object under `_run`, with the user's mode, active object and selection restored."""

import math
from contextlib import contextmanager
from difflib import get_close_matches

import bmesh
import bpy
import numpy as np
from mathutils import Matrix

from .fmt import num
from .ops import edit, gui_override, obj, want
from .props import check_settable

MAX_VERTS = 200_000
MAX_FACES = 400_000
MAX_SEGMENTS = 256
LIGHTS = ("POINT", "SUN", "SPOT", "AREA")
MOD_LIMITS = {"levels": 6, "render_levels": 6, "count": 1000, "iterations": 100}
MOD_TYPES = frozenset(bpy.types.Modifier.bl_rna.properties["type"].enum_items.keys())
RNA_KINDS = {"BOOLEAN": "bool", "INT": "int", "FLOAT": "num", "STRING": "str"}


# -- add ------------------------------------------------------------------------------------
@edit
def add(args):
    """Add a primitive, empty, camera or light.
    type: cube plane grid circle cylinder cone uv_sphere ico_sphere monkey torus empty camera light
    name; loc, rot (deg), scale: vec3; size: largest dimension (2)
    segments (32; grid cuts 10; ico subdivisions 2); rings (16; torus tube 12)
    light: kind POINT|SUN|SPOT|AREA, energy W, color; camera: lens mm (50)"""
    kind = want(args, "type", "str")
    name = want(args, "name", "str", kind.title().replace("_", ""))
    xf = _xf_args(args)
    display = _positive(args, "size", 2.0) / 2 if kind == "empty" else None
    o = _link(bpy.data.objects.new(name, _new_data(kind, args, name)))
    if display is not None:
        o.empty_display_size = display
    _set_xf(o, xf, delta=False)
    return o.name


def _new_data(kind, args, name):
    if kind in PRIMITIVES:
        return _primitive(kind, args, name)
    if kind == "light":
        return _light(args, name)
    if kind == "camera":
        return _camera(args, name)
    if kind == "empty":
        return None
    raise ValueError(f"unknown type {kind[:30]!r}; help add lists types")


def _primitive(kind, args, name):
    size = _positive(args, "size", 2.0)
    segments = _segments(args, kind)
    rings = _count(args, "rings", 16 if kind == "uv_sphere" else 12, 3, MAX_SEGMENTS)
    bm = bmesh.new()
    try:
        bm.loops.layers.uv.new("UVMap")
        PRIMITIVES[kind](bm, segments, rings)
        _fit(bm, size)
        me = bpy.data.meshes.new(name)
        bm.to_mesh(me)
    finally:
        bm.free()
    return me


def _segments(args, kind):
    if kind == "ico_sphere":
        return _count(args, "segments", 2, 1, 6)
    if kind == "grid":
        return _count(args, "segments", 10, 1, MAX_SEGMENTS)
    return _count(args, "segments", 32, 3, MAX_SEGMENTS)


def _fit(bm, size):
    """Scales `bm` uniformly so its largest dimension is `size`."""
    spans = [max(v.co[i] for v in bm.verts) - min(v.co[i] for v in bm.verts) for i in range(3)]
    k = size / max(spans)
    bmesh.ops.scale(bm, vec=(k, k, k), verts=bm.verts[:])


def _cone(bm, segments, top):
    bmesh.ops.create_cone(
        bm, cap_ends=True, segments=segments, radius1=1, radius2=top, depth=2, calc_uvs=True
    )


def _torus(bm, segments, rings, major=1.0, minor=0.25):
    uv = bm.loops.layers.uv.active
    grid = [[bm.verts.new(_torus_point(i / segments, j / rings, major, minor))
             for j in range(rings)] for i in range(segments)]
    for i in range(segments):
        for j in range(rings):
            corners = ((i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1))
            face = bm.faces.new([grid[a % segments][b % rings] for a, b in corners])
            for loop, (a, b) in zip(face.loops, corners):
                loop[uv].uv = (a / segments, b / rings)


def _torus_point(u, v, major, minor):
    u, v = u * math.tau, v * math.tau
    r = major + minor * math.cos(v)
    return (r * math.cos(u), r * math.sin(u), minor * math.sin(v))


# Each builder makes Blender's default-size primitive; `_fit` then applies `size`.
PRIMITIVES = {
    "cube": lambda bm, n, r: bmesh.ops.create_cube(bm, size=2, calc_uvs=True),
    "plane": lambda bm, n, r: bmesh.ops.create_grid(
        bm, x_segments=1, y_segments=1, size=1, calc_uvs=True),
    "grid": lambda bm, n, r: bmesh.ops.create_grid(
        bm, x_segments=n, y_segments=n, size=1, calc_uvs=True),
    "circle": lambda bm, n, r: bmesh.ops.create_circle(
        bm, cap_ends=False, segments=n, radius=1, calc_uvs=True),
    "cylinder": lambda bm, n, r: _cone(bm, n, 1),
    "cone": lambda bm, n, r: _cone(bm, n, 0),
    "uv_sphere": lambda bm, n, r: bmesh.ops.create_uvsphere(
        bm, u_segments=n, v_segments=r, radius=1, calc_uvs=True),
    "ico_sphere": lambda bm, n, r: bmesh.ops.create_icosphere(
        bm, subdivisions=n, radius=1, calc_uvs=True),
    "monkey": lambda bm, n, r: bmesh.ops.create_monkey(bm, calc_uvs=True),
    "torus": _torus,
}


def _light(args, name):
    kind = want(args, "kind", "str", "POINT").upper()
    if kind not in LIGHTS:
        raise ValueError("kind must be POINT|SUN|SPOT|AREA")
    energy = want(args, "energy", "num", None)
    color = want(args, "color", "vec3", None)
    if energy is not None and energy < 0:
        raise ValueError("energy must be >= 0")
    light = bpy.data.lights.new(name, kind)
    if energy is not None:
        light.energy = energy
    if color is not None:
        light.color = color
    return light


def _camera(args, name):
    lens = _positive(args, "lens", None)
    cam = bpy.data.cameras.new(name)
    if lens is not None:
        cam.lens = lens
    return cam


# -- mesh from arrays -------------------------------------------------------------------------
@edit
def mesh(args):
    """Mesh object from vertex/face arrays.
    name: str — object name (Mesh)
    verts: list — [[x,y,z],…] (max 200000)
    faces: list — [[i,j,k,…],…] vertex indices ([])
    edges: list — [[i,j],…] loose edges ([])"""
    name = want(args, "name", "str", "Mesh")
    verts = _verts(want(args, "verts", "list"))
    faces = _index_lists(want(args, "faces", "list", []), "faces", len(verts), 3)
    edges = _index_lists(want(args, "edges", "list", []), "edges", len(verts), 2, 2)
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, edges, faces)
    fixed = me.validate()
    o = _link(bpy.data.objects.new(name, me))
    return f"{o.name} {_counts(o)}" + (" (invalid geometry fixed)" if fixed else "")


def _verts(items):
    if len(items) > MAX_VERTS:
        raise ValueError(f"verts: at most {MAX_VERTS}")
    for k, v in enumerate(items):
        if not (isinstance(v, list) and len(v) == 3 and all(_finite(x) for x in v)):
            raise ValueError(f"verts[{k}] must be [x,y,z] numbers")
    return items


def _index_lists(items, key, n, lo, hi=None):
    if len(items) > MAX_FACES:
        raise ValueError(f"{key}: at most {MAX_FACES}")
    hi = hi or max(n, lo)
    for k, item in enumerate(items):
        ok = isinstance(item, list) and lo <= len(item) <= hi
        if not ok or not all(type(i) is int and 0 <= i < n for i in item):
            raise ValueError(f"{key}[{k}] must be {lo}+ vertex indices in 0..{n - 1}")
    return items


def _finite(x):
    return type(x) in (int, float) and math.isfinite(x)


# -- object lifecycle ---------------------------------------------------------------------------
@edit
def del_(args):
    """Delete objects.
    name: str|list — object name(s)"""
    targets = _objects(args, "name")
    with _object_mode():
        for o in targets:
            bpy.data.objects.remove(o, do_unlink=True)
    return f"{len(targets)} deleted"


@edit
def dup(args):
    """Duplicate an object into its collections.
    name: str — source object
    as: str — copy's name (source.001)
    linked: bool — share the data instead of copying it (false)"""
    src = obj(want(args, "name", "str"))
    new_name = want(args, "as", "str", None)
    linked = want(args, "linked", "bool", False)
    with _object_mode():
        o = src.copy()
        if src.data is not None and not linked:
            o.data = src.data.copy()
    if new_name:
        o.name = new_name
    for c in src.users_collection:
        c.objects.link(o)
    return o.name


@edit
def rename(args):
    """Rename an object.
    name: str — object
    to: str — new name (Blender adds .001 if taken)"""
    o = obj(want(args, "name", "str"))
    o.name = want(args, "to", "str")
    return o.name


# -- transforms and hierarchy -------------------------------------------------------------------
@edit
def xf(args):
    """Set or offset an object's transform.
    name; loc, rot (deg), scale: vec3 or number; delta: add loc/rot, multiply scale"""
    o = obj(want(args, "name", "str"))
    values = _xf_args(args)
    if all(v is None for v in values):
        raise ValueError("give loc, rot or scale")
    _set_xf(o, values, want(args, "delta", "bool", False))


def _xf_args(args):
    return tuple(want(args, k, "vec3", None) for k in ("loc", "rot", "scale"))


def _set_xf(o, values, delta):
    loc, rot, scale = values
    if loc is not None:
        o.location = [a + b for a, b in zip(o.location, loc)] if delta else loc
    if rot is not None:
        if o.rotation_mode in ("QUATERNION", "AXIS_ANGLE"):
            o.rotation_mode = "XYZ"  # Blender converts the current rotation
        rot = [math.radians(a) for a in rot]
        o.rotation_euler = [a + b for a, b in zip(o.rotation_euler, rot)] if delta else rot
    if scale is not None:
        o.scale = [a * b for a, b in zip(o.scale, scale)] if delta else scale


@edit
def parent(args):
    """Set or clear an object's parent.
    name: str — child
    to: str|null — parent object; null clears
    keep: bool — keep the world transform (true)"""
    o = obj(want(args, "name", "str"))
    if "to" not in args:
        raise ValueError("missing arg 'to' (null clears the parent)")
    p = None if args["to"] is None else obj(want(args, "to", "str"))
    keep = want(args, "keep", "bool", True)
    _check_loop(o, p)
    bpy.context.view_layer.update()  # world matrices of earlier ops in the batch
    world = o.matrix_world.copy()
    o.parent = p
    keep_world = keep and p is not None
    o.matrix_parent_inverse = p.matrix_world.inverted_safe() if keep_world else Matrix()
    if keep:
        o.matrix_basis = world


def _check_loop(o, p):
    q = p
    while q is not None:
        if q == o:
            raise ValueError(f"{p.name!r} is {o.name!r} or its child; parenting would loop")
        q = q.parent


@edit
def coll(args):
    """Put an object in a collection.
    name: str — object
    to: str — collection; created under the scene collection if missing
    move: bool — unlink it from its other collections (true)"""
    o = obj(want(args, "name", "str"))
    move = want(args, "move", "bool", True)  # checked before a collection gets created
    target = _collection(want(args, "to", "str"))
    if o.name not in target.objects:
        target.objects.link(o)
    if move:
        for c in o.users_collection:
            if c != target:
                c.objects.unlink(o)


def _collection(name):
    scene = bpy.context.scene
    if name == scene.collection.name:
        return scene.collection
    c = bpy.data.collections.get(name) or bpy.data.collections.new(name)
    if c not in scene.collection.children_recursive:
        scene.collection.children.link(c)
    return c


@edit
def sel(args):
    """Select objects and set the active one.
    names: str|list — objects to select ([])
    active: str — active object; a new one leaves Edit Mode (unchanged)
    only: bool — deselect the others first (true)"""
    targets = _objects(args, "names", [])
    active = obj(want(args, "active", "str")) if args.get("active") is not None else None
    layer = bpy.context.view_layer
    for o in [*targets, active]:
        if o is not None and layer.objects.get(o.name) is None:
            raise ValueError(f"{o.name!r} is not in the view layer")
    _select(layer, targets, want(args, "only", "bool", True))
    if active is not None and active != layer.objects.active:
        if layer.objects.active is not None:
            _set_mode(layer.objects.active, "OBJECT")
        layer.objects.active = active


# -- material and modifiers ---------------------------------------------------------------------
@edit
def mat(args):
    """Create or update a Principled material and assign it.
    name; color [r,g,b(,a)] 0-1; metal, rough 0-1
    on: object or list to assign it to; slot (0; one past the last appends)"""
    name = want(args, "name", "str")
    color = _color(want(args, "color", "list", None))
    metal, rough = _unit(args, "metal"), _unit(args, "rough")
    targets = _objects(args, "on", [])
    slot = want(args, "slot", "int", 0)
    for o in targets:
        _check_slot(o, slot)
    m = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    _shade(m, color, metal, rough)
    for o in targets:
        if slot < len(o.material_slots):
            o.material_slots[slot].material = m
        else:
            o.data.materials.append(m)
    return m.name


def _color(c):
    if c is None:
        return None
    if len(c) not in (3, 4) or not all(_finite(x) and 0 <= x <= 1 for x in c):
        raise ValueError("color must be [r,g,b] or [r,g,b,a] in 0-1")
    return (*c, 1.0) if len(c) == 3 else tuple(c)


def _unit(args, key):
    v = want(args, key, "num", None)
    if v is not None and not 0 <= v <= 1:
        raise ValueError(f"{key} must be in 0-1")
    return v


def _check_slot(o, slot):
    if getattr(o.data, "materials", None) is None:
        raise ValueError(f"{o.name!r} ({o.type}) takes no material")
    if not 0 <= slot <= len(o.material_slots):
        raise ValueError(f"slot must be in 0..{len(o.material_slots)} on {o.name!r}")


def _shade(m, color, metal, rough):
    bsdf = _principled(m.node_tree)
    if color is not None:
        bsdf.inputs["Base Color"].default_value = color
        bsdf.inputs["Alpha"].default_value = color[3]
        m.diffuse_color = color  # solid view and Workbench
    if metal is not None:
        bsdf.inputs["Metallic"].default_value = metal
        m.metallic = metal
    if rough is not None:
        bsdf.inputs["Roughness"].default_value = rough
        m.roughness = rough


def _principled(tree):
    bsdf = next((n for n in tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is not None:
        return bsdf
    bsdf = tree.nodes.new("ShaderNodeBsdfPrincipled")
    out = next((n for n in tree.nodes if n.type == "OUTPUT_MATERIAL"), None)
    out = out or tree.nodes.new("ShaderNodeOutputMaterial")
    tree.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    return bsdf


@edit
def mod(args):
    """Add, set or apply a modifier.
    on: str — object
    type: str — Blender modifier type: BEVEL, SUBSURF, MIRROR, ARRAY, SOLIDIFY, BOOLEAN…
    name: str — existing modifier to change, or the new one's name (type)
    set: dict — {prop: value} on the modifier; object props take an object name
    apply: bool — apply it to the mesh (false)"""
    o = obj(want(args, "on", "str"))
    name, kind = want(args, "name", "str", None), want(args, "type", "str", None)
    values = want(args, "set", "dict", {})
    for k, top in MOD_LIMITS.items():  # one call must not freeze Blender
        if isinstance(values.get(k), int) and values[k] > top:
            raise ValueError(f"{k} is at most {top}")
    apply = want(args, "apply", "bool", False)
    if apply:
        _check_own_mesh(o)
    m = o.modifiers.get(name) if name else None
    if m is not None and kind and m.type != kind.upper():
        raise ValueError(f"modifier {name!r} is {m.type}, not {kind[:30]}")
    created = m is None
    if created:
        m = _new_modifier(o, kind, name)
    old = {k: _copy(getattr(m, k)) for k in values if hasattr(m, k)}
    try:
        _set_props(m, values)
        return _apply_modifier(o, m) if apply else m.name
    except Exception:  # a failed op leaves the modifier as it was
        if created:
            o.modifiers.remove(m)
        else:
            for k, v in old.items():
                setattr(m, k, v)
        raise


def _copy(v):
    return v[:] if hasattr(v, "__len__") and not isinstance(v, str) else v


def _new_modifier(o, kind, name):
    if not kind:
        raise ValueError(f"no modifier {name!r} on {o.name!r}; give type to add one")
    kind = kind.upper()
    if kind not in MOD_TYPES:
        raise ValueError(f"unknown modifier type {kind[:30]!r}; e.g. BEVEL SUBSURF ARRAY")
    m = o.modifiers.new(name or kind.title(), kind)
    if m is None:
        raise ValueError(f"{o.name!r} ({o.type}) cannot take a {kind} modifier")
    return m


def _set_props(target, values):
    """Guards and type-checks every value against `target`'s RNA, then sets them all."""
    props = target.bl_rna.properties
    checked = [(k, _rna_value(props, k, v)) for k, v in values.items()]
    for k, _ in checked:  # files, scripts, non-object pointers: same rules as prop
        check_settable(target, props[k], object_pointers=True)
    for k, v in checked:
        setattr(target, k, v)


def _rna_value(props, key, v):
    p = props.get(key)
    if p is None or p.is_readonly or key == "rna_type":
        near = get_close_matches(key, props.keys(), n=1)
        hint = f"; did you mean {near[0]!r}?" if near else ""
        raise KeyError(f"no settable prop {key[:30]!r}{hint}")
    if p.type == "POINTER":
        return _pointer_value(p, key, v)
    if p.type == "ENUM":
        return _enum_value(p, key, v)
    if p.type not in RNA_KINDS:
        raise ValueError(f"{key} ({p.type}) cannot be set here")
    n = getattr(p, "array_length", 0)
    if not n:
        return want({key: v}, key, RNA_KINDS[p.type])
    if not (isinstance(v, list) and len(v) == n):
        raise ValueError(f"{key} must be a list of {n} {RNA_KINDS[p.type]}")
    return [want({key: x}, key, RNA_KINDS[p.type]) for x in v]


def _pointer_value(p, key, v):
    kind = p.fixed_type.identifier
    if kind != "Object":
        raise ValueError(f"{key} points to a {kind}; only object props are settable")
    return None if v is None else obj(v)


def _enum_value(p, key, v):
    ids = p.enum_items.keys()
    if p.is_enum_flag and isinstance(v, list) and all(x in ids for x in v):
        return set(v)
    if not p.is_enum_flag and isinstance(v, str) and (v in ids or not ids):
        return v
    raise ValueError(f"{key} must be {'a list of ' if p.is_enum_flag else ''}{'|'.join(ids)}"[:110])


def _apply_modifier(o, m):
    name = m.name
    with _object_mode():
        _run(bpy.ops.object.modifier_apply, o, modifier=name)
    return f"{name} applied, {_counts(o)}"


# -- mesh ops -------------------------------------------------------------------------------
@edit
def tri(args):
    """Triangulate a mesh.
    on: str — mesh object"""
    o = _mesh_obj(args)
    with _bmesh(o) as bm:
        bmesh.ops.triangulate(bm, faces=bm.faces[:])
    return _counts(o)


@edit
def hull(args):
    """Replace a mesh by its convex hull (triangles).
    on: str — mesh object"""
    o = _mesh_obj(args)
    with _bmesh(o) as bm:
        result = bmesh.ops.convex_hull(bm, input=bm.verts[:])
        faces = {g for g in result["geom"] if isinstance(g, bmesh.types.BMFace)}
        if not faces:
            raise ValueError(f"{o.name!r} has no hull: needs 3+ non-collinear verts")
        _keep_only(bm, faces)
    return _counts(o)


def _keep_only(bm, faces):
    bmesh.ops.delete(bm, geom=[f for f in bm.faces if f not in faces], context="FACES_ONLY")
    bmesh.ops.delete(bm, geom=[e for e in bm.edges if not e.link_faces], context="EDGES")
    bmesh.ops.delete(bm, geom=[v for v in bm.verts if not v.link_faces], context="VERTS")


@edit
def normals(args):
    """Recalculate face normals outward.
    on: str — mesh object
    inside: bool — point them inward (false)"""
    o = _mesh_obj(args)
    inside = want(args, "inside", "bool", False)
    with _bmesh(o) as bm:
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        if inside:
            bmesh.ops.reverse_faces(bm, faces=bm.faces[:])


@edit
def apply(args):
    """Bake loc/rot/scale into the mesh; children stay in place.
    on: str — mesh object whose mesh is not shared
    loc, rot, scale: bool — parts to apply (false, true, true)"""
    o = _mesh_obj(args)
    parts = [want(args, k, "bool", d) for k, d in (("loc", False), ("rot", True), ("scale", True))]
    _check_own_mesh(o)
    old = o.matrix_basis.copy()
    loc, rot, scale = old.decompose()
    new = Matrix.LocRotScale(*(None if p else v for p, v in zip(parts, (loc, rot, scale))))
    if abs(new.determinant()) < 1e-12:
        raise ValueError(f"{o.name!r} has a zero scale; apply scale too")
    baked = new.inverted() @ old
    with _object_mode():
        o.data.transform(baked, shape_keys=True)
        if baked.determinant() < 0:
            with _bmesh(o) as bm:
                bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
    o.matrix_basis = new
    for child in o.children:
        child.matrix_parent_inverse = baked @ child.matrix_parent_inverse


UV_PROJECTIONS = {
    "smart": ("smart_project", "island_margin"),
    "cube": ("cube_project", None),
    "unwrap": ("unwrap", "margin"),
}


@edit
def uv(args):
    """UV-unwrap a whole mesh; returns the UV area used (0-1 square = 1).
    on: str — visible mesh object; UVMap created if missing
    method: str — smart|cube|unwrap (smart)
    pack: bool — pack islands into 0-1 (false)
    margin: num — island margin (0.01)
    avg: bool — average island scale (false)"""
    o = _mesh_obj(args)
    method = want(args, "method", "str", "smart")
    if method not in UV_PROJECTIONS:
        raise ValueError("method must be smart|cube|unwrap")
    margin = want(args, "margin", "num", 0.01)
    if not 0 <= margin <= 1:
        raise ValueError("margin must be in 0-1")
    avg, pack = want(args, "avg", "bool", False), want(args, "pack", "bool", False)
    steps = _uv_steps(method, margin, avg, pack)
    with _object_mode():
        me = o.data
        created = me.uv_layers.active is None
        layer = me.uv_layers.active or me.uv_layers.new(name="UVMap", do_init=False)
        uv_name = layer.name  # layer references die with the mode switches below
        saved = np.empty(2 * len(layer.uv))
        layer.uv.foreach_get("vector", saved)
        layer.uv.foreach_set("vector", np.zeros(len(saved)))  # a failed solve stays 0
        try:
            with _isolated(o, "EDIT"):
                for op, kw in steps:
                    _run(op, o, **kw)
            area = _uv_area(me)
            if area <= 0:
                raise ValueError(f"{method} gave no UV area; a closed mesh needs seams: use smart")
        except Exception:  # the user's UVs come back
            if created:
                me.uv_layers.remove(me.uv_layers[uv_name])
            else:
                me.uv_layers[uv_name].uv.foreach_set("vector", saved)
            raise
    return f"area {num(area)}"


def _uv_area(me):
    """Summed area of the faces in the active UV layer."""
    if not me.polygons:
        return 0.0
    uv = np.empty(2 * len(me.loops))
    me.uv_layers.active.uv.foreach_get("vector", uv)
    start, count = (np.empty(len(me.polygons), dtype=np.int32) for _ in range(2))
    me.polygons.foreach_get("loop_start", start)
    me.polygons.foreach_get("loop_total", count)
    x, y = uv[0::2], uv[1::2]
    nxt = np.arange(1, len(x) + 1)
    nxt[start + count - 1] = start
    return float(np.abs(np.add.reduceat(x * y[nxt] - x[nxt] * y, start)).sum() / 2)


def _uv_steps(method, margin, avg, pack):
    name, margin_key = UV_PROJECTIONS[method]
    steps = [(bpy.ops.mesh.select_all, {"action": "SELECT"}),
             (getattr(bpy.ops.uv, name), {margin_key: margin} if margin_key else {}),
             (bpy.ops.uv.select_all, {"action": "SELECT"})]
    if avg:
        steps.append((bpy.ops.uv.average_islands_scale, {}))
    if pack:
        steps.append((bpy.ops.uv.pack_islands, {"margin": margin}))
    return steps


# -- shared helpers -------------------------------------------------------------------------
def _positive(args, key, default):
    v = want(args, key, "num", default)
    if v is not None and not (math.isfinite(v) and v > 0):
        raise ValueError(f"{key} must be > 0")
    return v


def _count(args, key, default, lo, hi):
    v = want(args, key, "int", default)
    if not lo <= v <= hi:
        raise ValueError(f"{key} must be in {lo}..{hi}")
    return v


def _objects(args, key, default=None):
    """Objects named by `args[key]`, a name or a list of names; all resolved before any change."""
    v = args.get(key)
    if v is None:
        if default is None:
            raise ValueError(f"missing arg {key!r}")
        return default
    names = [v] if isinstance(v, str) else v
    if not isinstance(names, list):
        raise TypeError(f"{key} must be a name or a list of names")
    return list(dict.fromkeys(obj(n) for n in names))


def _mesh_obj(args):
    o = obj(want(args, "on", "str"))
    if o.type != "MESH":
        raise ValueError(f"{o.name!r} is {o.type}, not a mesh")
    return o


def _check_own_mesh(o):
    if o.type != "MESH":
        raise ValueError(f"{o.name!r} is {o.type}, not a mesh")
    if o.data.users > 1:
        raise ValueError(f"{o.name!r} shares its mesh; dup it with linked false first")


def _counts(o):
    return f"{len(o.data.vertices)}v {len(o.data.polygons)}f"


@contextmanager
def _bmesh(o):
    """`o`'s mesh as a BMesh, written back when the block succeeds."""
    with _object_mode():
        bm = bmesh.new()
        try:
            bm.from_mesh(o.data)
            yield bm
            bm.to_mesh(o.data)
            o.data.update()
        finally:
            bm.free()


@contextmanager
def _object_mode():
    """Object mode for the block (edit-mode changes written to the data), then the mode back."""
    active = bpy.context.view_layer.objects.active
    mode = active.mode if active is not None else "OBJECT"
    if mode == "OBJECT":
        yield
        return
    _set_mode(active, "OBJECT")
    try:
        yield
    finally:
        if _alive(active):
            _set_mode(active, mode)


@contextmanager
def _isolated(o, mode):
    """`o` alone selected and active, in `mode`; selection and active object restored after."""
    layer = bpy.context.view_layer
    if layer.objects.get(o.name) is None or not o.visible_get():
        raise ValueError(f"{o.name!r} must be visible in the view layer")
    active = layer.objects.active
    selected = [x for x in layer.objects if x.select_get()]
    try:
        _select(layer, [o], only=True)
        layer.objects.active = o
        _set_mode(o, mode)
        yield
    finally:
        _set_mode(o, "OBJECT")
        _select(layer, [x for x in selected if _alive(x)], only=True)
        layer.objects.active = active if _alive(active) else None


def _select(layer, targets, only):
    if only:
        for x in layer.objects:
            x.select_set(False)
    for x in targets:
        x.select_set(True)


def _link(o):
    """Links a new object to the active collection."""
    (bpy.context.collection or bpy.context.scene.collection).objects.link(o)
    return o


def _set_mode(o, mode):
    if o.mode != mode:
        _run(bpy.ops.object.mode_set, o, mode=mode)


def _run(op, o, **kw):
    """Runs operator `op` on `o` alone, with a 3D view when the GUI has one."""
    ctx = {"active_object": o, "object": o, "selected_objects": [o],
           "selected_editable_objects": [o], **gui_override()}
    with bpy.context.temp_override(**ctx):
        done = op(**kw)
    if "FINISHED" not in done:
        raise RuntimeError(f"{op.idname_py()} cancelled on {o.name!r}")


def _alive(o):
    """False once the object behind `o` was removed."""
    try:
        return o is not None and o.name is not None
    except ReferenceError:
        return False
