# SPDX-License-Identifier: GPL-3.0-or-later
"""File ops (save, open, import, export, render) and the `look` tool.

Every path goes through paths.confine() against roots fixed on Blender's side. A file that bmcp
loads (open, import) can point further out (glTF uri, .mtl maps, images and libraries of a .blend):
right after the load those references are removed, so their content never reaches a picture
(the CVE-2026-10661 class). Files the user opened in Blender are left alone. File Output nodes may
only write inside the roots."""

import base64
import os
from contextlib import contextmanager

import bpy

from . import paths
from .ops import edit, gui_override, obj, tool, want

BLEND = {".blend"}
IMPORTERS = {
    ".glb": lambda p: bpy.ops.import_scene.gltf(filepath=p),
    ".gltf": lambda p: bpy.ops.import_scene.gltf(filepath=p),
    ".fbx": lambda p: bpy.ops.import_scene.fbx(filepath=p),
    ".obj": lambda p: bpy.ops.wm.obj_import(filepath=p),
    ".stl": lambda p: bpy.ops.wm.stl_import(filepath=p),
}
EXPORTERS = {
    ".glb": lambda p: bpy.ops.export_scene.gltf(filepath=p, export_format="GLB", use_selection=True),
    ".gltf": lambda p: bpy.ops.export_scene.gltf(
        filepath=p, export_format="GLTF_SEPARATE", use_selection=True
    ),
    ".fbx": lambda p: bpy.ops.export_scene.fbx(filepath=p, use_selection=True),
    ".obj": lambda p: bpy.ops.wm.obj_export(filepath=p, export_selected_objects=True),
    ".stl": lambda p: bpy.ops.wm.stl_export(filepath=p, export_selected_objects=True),
}
IMAGES = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG"}
_EXTERNAL = ("images", "sounds", "movieclips", "volumes", "cache_files", "fonts", "libraries")


def roots():
    """The allowed folders: the open .blend's folder, the work folder, bmcp's temp folder."""
    out = [paths.ensure_dir(paths.work_dir()), paths.ensure_dir(paths.temp_dir())]
    if bpy.data.filepath:
        out.append(os.path.dirname(bpy.data.filepath))
    return out


def confine(raw, **kw):
    return paths.confine(raw, roots(), paths.work_dir(), **kw)


def _short(p):
    return os.path.basename(p)


# -- external references -------------------------------------------------------------------
def external_blocks():
    return {attr: set(getattr(bpy.data, attr)) for attr in _EXTERNAL}


def scrub_external(before=None):
    """Removes the datablocks created since `before` (all, after opening a file) whose file sits
    outside the roots; after an open, sequencer strips too. Returns how many were removed."""
    allowed = roots()
    removed = 0
    for attr in _EXTERNAL:
        coll = getattr(bpy.data, attr)
        old = before[attr] if before else set()
        for block in [b for b in coll if b not in old]:
            # An importer may pack what it read: packed data still came from that file.
            if _outside(block, allowed, packed_ok=before is None):
                coll.remove(block)
                removed += 1
    if before:
        return removed
    return removed + _scrub_strips(allowed) + _scrub_file_users(allowed)


def _scrub_file_users(allowed):
    """Nodes (IES, OSL script…) and modifiers (mesh cache, ocean…) holding an outside file."""
    removed = 0
    for o in bpy.data.objects:
        for m in [m for m in o.modifiers if _holds_outside_file(m, allowed)]:
            o.modifiers.remove(m)
            removed += 1
    owners = [*bpy.data.materials, *bpy.data.worlds, *bpy.data.lights, *bpy.data.node_groups]
    for owner in owners:
        tree = owner if isinstance(owner, bpy.types.NodeTree) else owner.node_tree
        for node in [n for n in (tree.nodes if tree else ()) if _holds_outside_file(n, allowed)]:
            tree.nodes.remove(node)
            removed += 1
    return removed


def _holds_outside_file(item, allowed):
    for p in item.bl_rna.properties:
        if p.type == "STRING" and p.subtype in {"FILE_PATH", "DIR_PATH"}:
            raw = getattr(item, p.identifier, "")
            if raw and not _within(bpy.path.abspath(raw), allowed):
                return True
    return False


def _outside(block, allowed, packed_ok):
    if getattr(block, "library", None):
        return False  # linked data goes with its library, checked as a block of its own
    if packed_ok and getattr(block, "packed_file", None) is not None:
        return False  # packed in the opened .blend, which sits inside the roots
    raw = getattr(block, "filepath", "")
    if not raw or raw == "<builtin>":
        return False
    return not _within(bpy.path.abspath(raw), allowed)


def _within(path, allowed):
    try:
        paths.confine(path, allowed, paths.work_dir())
        return True
    except paths.PathError:
        return False


def _scrub_strips(allowed):
    removed = 0
    for scene in bpy.data.scenes:
        ed = scene.sequence_editor
        if ed is None:
            continue
        strips = getattr(ed, "strips_all", None) or getattr(ed, "sequences_all", [])
        container = getattr(ed, "strips", None) or getattr(ed, "sequences", None)
        for strip in list(strips):
            files = _strip_files(strip)
            if files and not all(_within(f, allowed) for f in files) and container is not None:
                container.remove(strip)
                removed += 1
    return removed


def _strip_files(strip):
    if getattr(strip, "filepath", ""):
        return [bpy.path.abspath(strip.filepath)]
    directory = getattr(strip, "directory", "")
    if directory:
        names = [e.filename for e in getattr(strip, "elements", [])] or [""]
        return [os.path.join(bpy.path.abspath(directory), n) for n in names]
    return []


def _check_file_outputs():
    trees = [g for g in bpy.data.node_groups]
    trees += [s.compositing_node_group for s in bpy.data.scenes
              if getattr(s, "compositing_node_group", None)]
    allowed = roots()
    for tree in trees:
        for node in tree.nodes:
            if node.bl_idname != "CompositorNodeOutputFile":
                continue
            target = getattr(node, "directory", None) or getattr(node, "base_path", "")
            if not _within(bpy.path.abspath(target or "//"), allowed):
                raise PermissionError(f"File Output node {node.name[:40]!r} writes outside the "
                                      "allowed folders; move it or remove it")


def _scrubbed(text, n):
    return f"{text}; {n} outside files unlinked" if n else text


# -- ops -----------------------------------------------------------------------------------
@edit
def save(args):
    """Save the .blend.
    path: str — .blend under the allowed folders (relative = work folder)
    copy: bool — save a copy, keep the current file open (false)"""
    p = confine(want(args, "path", "str"), exts=BLEND)
    with bpy.context.temp_override(**gui_override()):
        bpy.ops.wm.save_as_mainfile(filepath=p, copy=want(args, "copy", "bool", False),
                                    check_existing=False)
    return p


@edit
def open_(args):
    """Open a .blend (scripts in it never run); put it last in a batch.
    path: str — existing .blend under the allowed folders"""
    p = confine(want(args, "path", "str"), must_exist=True, exts=BLEND)
    with bpy.context.temp_override(**gui_override()):
        bpy.ops.wm.open_mainfile(filepath=p, load_ui=False, use_scripts=False)
    return _scrubbed(f"{_short(p)}: {len(bpy.context.scene.objects)} objects", scrub_external())


@edit
def import_(args):
    """Import glTF/GLB, FBX, OBJ or STL into the scene.
    path: str — existing file under the allowed folders"""
    p = confine(want(args, "path", "str"), must_exist=True, exts=set(IMPORTERS))
    before, blocks = set(bpy.data.objects), external_blocks()
    with bpy.context.temp_override(**gui_override()):
        IMPORTERS[os.path.splitext(p)[1].lower()](p)
    new = sorted(o.name for o in set(bpy.data.objects) - before)
    names = ",".join(new[:8]) + (f",… +{len(new) - 8}" if len(new) > 8 else "")
    return _scrubbed(f"{len(new)} objects: {names}", scrub_external(blocks))


@edit
def export(args):
    """Export objects to glTF/GLB, FBX, OBJ or STL.
    path: str — file under the allowed folders (.glb .gltf .fbx .obj .stl)
    names: list — objects to export (all visible objects)"""
    p = confine(want(args, "path", "str"), exts=set(EXPORTERS))
    names = want(args, "names", "list", None)
    chosen = [obj(n) for n in names] if names else list(bpy.context.visible_objects)
    with _selection(chosen), bpy.context.temp_override(**gui_override()):
        EXPORTERS[os.path.splitext(p)[1].lower()](p)
    return f"{_short(p)}: {len(chosen)} objects"


@edit
def render(args):
    """Render a still to a file.
    path: .png/.jpg in the allowed folders; res [w,h]; engine; samples; camera (scene's)"""
    p = confine(want(args, "path", "str"), exts=set(IMAGES))
    _check_file_outputs()
    scene = bpy.context.scene
    settings = _render_settings(scene, args, p)
    with _restored(scene, settings):
        if scene.camera is None:
            raise ValueError("no camera: add one or pass camera")
        bpy.ops.render.render(write_still=True)
    return f"{_short(p)} {settings['render.resolution_x']}x{settings['render.resolution_y']}"


def _render_settings(scene, args, path):
    r = scene.render
    w, h = want(args, "res", "list", [r.resolution_x, r.resolution_y])
    if not all(isinstance(v, int) and 16 <= v <= 8192 for v in (w, h)):
        raise ValueError("res must be [w, h], 16..8192")
    s = {
        "render.filepath": path,
        "render.use_file_extension": False,
        "render.image_settings.file_format": IMAGES[os.path.splitext(path)[1].lower()],
        "render.resolution_x": w,
        "render.resolution_y": h,
        "render.resolution_percentage": 100,
    }
    if "engine" in args:
        s["render.engine"] = want(args, "engine", "str")
    if "samples" in args:
        samples = want(args, "samples", "int")
        if not 1 <= samples <= 4096:
            raise ValueError("samples must be 1..4096")
        s["eevee.taa_render_samples"] = samples
        if hasattr(scene, "cycles"):
            s["cycles.samples"] = samples
    if "camera" in args:
        cam = obj(want(args, "camera", "str"))
        if cam.type != "CAMERA":
            raise ValueError(f"{cam.name[:40]} is not a camera")
        s["camera"] = cam
    return s


@contextmanager
def _restored(scene, settings):
    """Applies `settings` (dotted paths on the scene) and puts every old value back after."""
    old = {}
    try:
        for key, value in settings.items():
            owner, attr = _owner(scene, key)
            old[key] = getattr(owner, attr)
            setattr(owner, attr, value)
        yield
    finally:
        for key, value in old.items():
            owner, attr = _owner(scene, key)
            setattr(owner, attr, value)


def _owner(scene, key):
    head, _, attr = key.rpartition(".")
    return (scene.path_resolve(head) if head else scene), attr


@contextmanager
def _selection(objects):
    view = bpy.context.view_layer
    before, active = [o for o in view.objects if o.select_get()], view.objects.active
    try:
        for o in view.objects:
            o.select_set(o in objects)
        yield
    finally:
        for o in view.objects:
            o.select_set(o in before)
        view.objects.active = active


# -- look ----------------------------------------------------------------------------------
_looks = [0]


@tool
def look(args, server):
    """Picture of the scene: the 3D view in the GUI, a Workbench render headless.
    camera: str — render from this camera (headless: the scene camera)
    max: int — longest side in px, 64..2048 (512)
    inline: bool — also return the JPEG itself (false: path only)"""
    size = want(args, "max", "int", 512)
    if not 64 <= size <= 2048:
        raise ValueError("max must be 64..2048")
    _looks[0] = _looks[0] % 20 + 1  # a ring of 20 files, never more
    path = os.path.join(paths.ensure_dir(paths.temp_dir()), f"look-{_looks[0]}.jpg")
    scene = bpy.context.scene
    w, h = _fit(scene.render.resolution_x, scene.render.resolution_y, size)
    settings = {
        "render.filepath": path,
        "render.use_file_extension": False,
        "render.image_settings.file_format": "JPEG",
        "render.image_settings.quality": 80,
        "render.resolution_x": w,
        "render.resolution_y": h,
        "render.resolution_percentage": 100,
        "render.use_compositing": False,
        "render.use_sequencer": False,
    }
    if "camera" in args:
        cam = obj(want(args, "camera", "str"))
        if cam.type != "CAMERA":
            raise ValueError(f"{cam.name[:40]} is not a camera")
        settings["camera"] = cam
    view = gui_override()
    with _restored(scene, settings):
        if view and "camera" not in args:
            _viewport(view, path)
        else:
            _workbench(scene, path)
    text = f"{path} {w}x{h}"
    if not want(args, "inline", "bool", False):
        return text
    with open(path, "rb") as f:
        return {"text": text, "image": base64.b64encode(f.read()).decode(), "mime": "image/jpeg"}


def _fit(w, h, size):
    scale = size / max(w, h)
    return max(16, round(w * scale)), max(16, round(h * scale))


def _viewport(view, path):
    with bpy.context.temp_override(**view):
        bpy.ops.render.opengl(write_still=False, view_context=True)
    bpy.data.images["Render Result"].save_render(filepath=path)


def _workbench(scene, path):
    if scene.camera is None:
        raise ValueError("no camera: add one or pass camera")
    with _restored(scene, {"render.engine": "BLENDER_WORKBENCH"}):
        bpy.ops.render.render(write_still=True)
