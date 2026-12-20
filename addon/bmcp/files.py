# SPDX-License-Identifier: GPL-3.0-or-later
"""File ops (save, open, import, export, render, tex) and the `look` tool.

Every path goes through paths.confine() against roots fixed on Blender's side. A file that bmcp
loads (open, import) can point further out (glTF uri, .mtl maps, images and libraries of a .blend):
right after the load those references are removed, so their content never reaches a picture
(the CVE-2026-10661 class). Files the user opened in Blender are left alone. File Output nodes may
only write inside the roots."""

import base64
import json
import os
import re
import shutil
import struct
import tempfile
import time
from contextlib import contextmanager, nullcontext

import bpy

from . import paths
from .edits import principled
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
TEXTURES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".exr", ".webp"}
TEX_INPUTS = {"color": "Base Color", "rough": "Roughness", "normal": "Normal"}
_EXTERNAL = ("images", "sounds", "movieclips", "volumes", "cache_files", "fonts", "libraries")


def roots():
    """The allowed folders: the open .blend's folder, the work folder, bmcp's temp folder."""
    out = [paths.ensure_dir(paths.work_dir()), paths.ensure_dir(paths.temp_dir())]
    if bpy.data.filepath:
        out.append(os.path.dirname(bpy.data.filepath))
    return out


def confine(raw, **kw):
    return paths.confine(raw, roots(), paths.work_dir(), **kw)


def _no_template(raw):
    """Blender expands {camera}-style templates in render output paths: none from a request."""
    if isinstance(raw, str) and ("{" in raw or "}" in raw):
        raise paths.PathError("'{' and '}' are not allowed in render paths")
    return raw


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
    """Modifiers and nodes that read or write an outside file (mesh cache, fluid/cloth caches,
    IES, OSL, geometry-nodes Import nodes…) are removed; OSL is switched off. Returns the count."""
    removed = 0
    for o in bpy.data.objects:
        for m in [m for m in o.modifiers if _reaches_outside(m, allowed)]:
            o.modifiers.remove(m)
            removed += 1
    owners = [*bpy.data.materials, *bpy.data.worlds, *bpy.data.lights, *bpy.data.node_groups]
    for owner in owners:
        tree = owner if isinstance(owner, bpy.types.NodeTree) else owner.node_tree
        for node in [n for n in (tree.nodes if tree else ()) if _node_reaches_outside(n, allowed)]:
            tree.nodes.remove(node)
            removed += 1
    for scene in bpy.data.scenes:
        rbw = scene.rigidbody_world
        if rbw and _reaches_outside(rbw.point_cache, allowed):
            rbw.point_cache.use_external = False
            removed += 1
        if getattr(getattr(scene, "cycles", None), "shading_system", False):
            scene.cycles.shading_system = False  # OSL scripts can read any file
            removed += 1
    return removed


_PATH_SUBTYPES = {"FILE_PATH", "DIR_PATH"}


def _reaches_outside(struct, allowed, depth=4, seen=None):
    """A file or folder setting outside the roots in `struct` or the structs it holds."""
    seen = set() if seen is None else seen
    if struct is None or depth < 0 or struct.as_pointer() in seen:
        return False
    seen.add(struct.as_pointer())
    for p in struct.bl_rna.properties:
        if p.identifier == "rna_type":
            continue
        if p.type == "STRING" and p.subtype in _PATH_SUBTYPES:
            raw = getattr(struct, p.identifier, "")
            if raw and not _within(bpy.path.abspath(raw), allowed):
                return True
        elif p.type in {"POINTER", "COLLECTION"} and not _is_id(p.fixed_type):
            value = getattr(struct, p.identifier, None)
            items = [value] if p.type == "POINTER" else list(value or ())[:256]
            if any(_reaches_outside(v, allowed, depth - 1, seen) for v in items):
                return True
    return False


def _is_id(rna):
    """Datablocks are scrubbed on their own; the walk stays inside one owner."""
    while rna is not None:
        if rna.identifier == "ID":
            return True
        rna = rna.base
    return False


def _node_reaches_outside(node, allowed):
    """Own settings, or a file-path input set outside the roots or fed by a link (unknown path)."""
    if _reaches_outside(node, allowed, depth=1):
        return True
    for sock in node.inputs:
        rna = sock.bl_rna.properties.get("default_value")
        if rna is None or rna.type != "STRING" or rna.subtype not in _PATH_SUBTYPES:
            continue
        if sock.is_linked or (sock.default_value and not _within(
                bpy.path.abspath(sock.default_value), allowed)):
            return True
    return False


def _outside(block, allowed, packed_ok):
    if packed_ok and getattr(block, "packed_file", None) is not None:
        return False  # packed in the opened .blend, which sits inside the roots
    raw = getattr(block, "filepath", "")
    if not raw or raw == "<builtin>":
        return False
    # A linked block's "//" is its library's folder: a library inside the roots may point out.
    return not _within(bpy.path.abspath(raw, library=getattr(block, "library", None)), allowed)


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
        while bad := next((x for x in ed.strips_all if _strip_outside(x, allowed)), None):
            while bad.parent_meta():  # a strip inside a meta strip goes with the whole meta
                bad = bad.parent_meta()
            ed.strips.remove(bad)
            removed += 1
    return removed


def _strip_outside(strip, allowed):
    return not all(_within(f, allowed) for f in _strip_files(strip))


def _strip_files(strip):
    if getattr(strip, "filepath", ""):
        return [bpy.path.abspath(strip.filepath)]
    directory = getattr(strip, "directory", "")
    if directory:
        names = [e.filename for e in getattr(strip, "elements", [])] or [""]
        return [os.path.join(bpy.path.abspath(directory), n) for n in names]
    return []


def _check_file_outputs():
    allowed = roots()
    for tree in bpy.data.node_groups:  # the scenes' compositing trees are node groups too
        for node in tree.nodes:
            if node.bl_idname != "CompositorNodeOutputFile":
                continue
            # The file name may hold Blender templates ({blend_name}) but no folder of its own.
            folder, name = bpy.path.abspath(node.directory or "//"), node.file_name
            if "/" in name or "\\" in name or "{" in folder or not _within(folder, allowed):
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
    return _short(p)


@edit
def open_(args):
    """Open a .blend (scripts in it never run); put it last in a batch.
    path: str — existing .blend under the allowed folders"""
    p = confine(want(args, "path", "str"), must_exist=True, exts=BLEND)
    with bpy.context.temp_override(**gui_override()):
        bpy.ops.wm.open_mainfile(filepath=p, load_ui=False, use_scripts=False)
    try:
        n = scrub_external()
    except Exception as e:  # noqa: BLE001 - fail closed: an uncleaned file must not stay open
        with bpy.context.temp_override(**gui_override()):
            bpy.ops.wm.read_homefile(use_empty=True)
        raise RuntimeError(f"{_short(p)} closed again, cleanup failed: {e}") from None
    return _scrubbed(f"{_short(p)}: {len(bpy.context.scene.objects)} objects", n)


def _check_gltf_uris(p):
    """A glTF's buffers and images are read by the importer before anything can be scrubbed:
    each file they name must sit under the allowed folders. The path is worked out the way
    Blender's importer does it (io_scene_gltf2: load_uri, uri_to_path), so both see one file."""
    doc = _gltf_json(p)
    for item in [*(doc.get("buffers") or []), *(doc.get("images") or [])]:
        uri = item.get("uri") if isinstance(item, dict) else None
        if not isinstance(uri, str) or (uri.startswith("data:") and ";base64," in uri):
            continue  # embedded: the importer decodes it and opens no file
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]+:", uri):  # data: without base64, file:, http:...
            raise paths.PathError(f"glTF uri {uri[:40]!r}: only relative paths or base64 data")
        confine(os.path.join(os.path.dirname(p), _uri_to_path(uri)))


# Blender's OBJ reader (io/wavefront_obj/importer/obj_import_file_reader.cc, 5.3.1) opens every
# `mtllib` material file, and the .mtl named like the OBJ, while it imports, before anything can be
# scrubbed, and its path rules are not Python's (on Windows only "\\" separates folders). So it
# never sees the user's `mtllib` lines: it imports a copy that names only the material files bmcp
# found and checked itself, written in a form both read alike. Line cutting mirrors the reader:
# lines end on \n only; a backslash then bytes <= 0x20 up to a \n continues the line; any byte
# <= 0x20 is white space; `mtllib` takes the rest of the line trimmed of " \t\r\n".
_CONTINUATION = re.compile(rb"\\[\x00-\x09\x0b-\x20]*\Z")
_PATH_MAX = 1024  # Blender's FILE_MAX
# \\host\share, //host, \\.\device; on Windows also \??\UNC\host ("?" is never in a file name
# there). A drive letter mapped to a share is not detected.
_NETWORK = re.compile(rb"[\\/]{2}|\?" if os.name == "nt" else rb"//")
_NOISE = re.compile(rb"[\x00-\x20\"']")  # quotes and white space, dropped before that search
_WHITE = bytes(range(33))  # every byte Blender's reader counts as white space
_SEPARATORS = "\\/" if os.name == "nt" else "/"
# .mtl lines Blender loads an image from (map_*, refl, bump: obj_import_file_reader.cc), and more.
_TEXTURE_KEYS = (b"map_", b"bump", b"refl", b"disp", b"decal", b"norm")


def _obj_lines(data):
    parts = data.split(b"\n")
    line = b""
    for i, part in enumerate(parts):
        cont = _CONTINUATION.search(part) if i < len(parts) - 1 else None
        if cont:
            line += part[: cont.start()] + b" "
            continue
        yield line + part
        line = b""


def _mtllib_name(line):
    """The material library a logical line names, or None when it is not an `mtllib` line."""
    line = line.lstrip(_WHITE)
    if not (len(line) >= 7 and line[:6] == b"mtllib" and line[6] <= 0x20):
        return None
    name = line[7:].strip(b" \t\r\n")
    if len(name) > 2 and name[:1] == name[-1:] == b'"':
        name = name[1:-1]
    return name.split(b"\0", 1)[0]


def _material_file(folder, raw):
    """The checked real path of the material file `raw` names from `folder`, or None when there
    is no such file (the importer would skip it). Refuses one outside the allowed folders, one
    with more than one hard link, and one whose texture lines name a network or device path."""
    try:
        name = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        return None
    name = name.lstrip(_SEPARATORS)  # Blender joins "/x.mtl" to the OBJ's folder as "x.mtl"
    if not name or os.path.isabs(name) or os.path.splitdrive(name)[0]:
        return None  # Blender joins even a drive path to the OBJ's folder: nothing found
    path = os.path.normpath(os.path.join(folder, name))
    if not os.path.isfile(path):
        return None
    real = confine(path, must_exist=True)
    if os.stat(real).st_nlink > 1:
        raise ValueError(f"refused: {_short(real)} has several hard links")
    with open(real, "rb") as f:
        for line in f.read().split(b"\n"):
            line = line.lstrip(_WHITE)
            if line.startswith(_TEXTURE_KEYS) and _NETWORK.search(_NOISE.sub(b"", line)):
                raise ValueError(f"refused: {_short(real)} names a network or device path")
    return real


def _library_line(real, folder):
    """`mtllib <path of real from folder>`, in a form Blender's reader and Python resolve alike."""
    rel = os.path.relpath(real, folder)
    raw = rel.encode("utf-8")
    plain = all(c > 0x20 for c in (raw[0], raw[-1])) and b'"' not in raw and b"\0" not in raw
    if not plain or (os.name == "nt" and b"/" in raw):
        raise ValueError(f"refused: unusual material file name {_short(real)}")
    if len(os.path.join(folder, rel).encode()) >= _PATH_MAX:
        raise ValueError(f"refused: material file path too long {_short(real)}")
    return b"mtllib " + raw


def _copy_home(mtls, folder):
    """Where the copy goes: bmcp's temp folder, else the OBJ's own folder when the material files
    are on another drive (a relative path cannot cross drives)."""
    for home in (paths.ensure_dir(paths.temp_dir()), folder):
        drive = os.path.splitdrive(home)[0].lower()
        if all(os.path.splitdrive(m)[0].lower() == drive for m in mtls):
            return home
    raise ValueError("refused: material files on a drive other than the OBJ's and bmcp's temp")


def _sweep_copies(home):
    """Removes copies left by an import that was killed or whose copy was locked (an hour old)."""
    for entry in os.scandir(home):
        old = entry.stat(follow_symlinks=False).st_mtime < time.time() - 3600
        if entry.name.startswith(".bmcp-obj-") and entry.is_dir(follow_symlinks=False) and old:
            shutil.rmtree(entry.path, ignore_errors=True)


@contextmanager
def _vetted_obj(p):
    """A copy of the OBJ at `p` whose only material libraries are checked files (see above)."""
    with open(p, "rb") as f:
        data = f.read()
    folder = os.path.dirname(p)
    lines, names = [], []
    for line in _obj_lines(data):
        name = _mtllib_name(line)
        (lines if name is None else names).append(line if name is None else name)
    names.append(os.path.basename(os.path.splitext(p)[0] + ".mtl").encode())
    mtls = []
    for raw in names:
        real = _material_file(folder, raw)
        if real and real not in mtls:
            mtls.append(real)
    home = _copy_home(mtls, folder)
    _sweep_copies(home)
    tmp = tempfile.mkdtemp(prefix=".bmcp-obj-", dir=home)
    try:
        copy = os.path.join(tmp, os.path.basename(p))
        body = b"\n".join([_library_line(m, tmp) for m in mtls] + lines)
        if sorted(filter(None, map(_mtllib_name, _obj_lines(body)))) != sorted(
            _library_line(m, tmp)[7:] for m in mtls
        ):
            raise ValueError("refused: the OBJ's lines could not be rewritten safely")
        with open(copy, "wb") as f:
            f.write(body)
        yield copy
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _uri_to_path(uri):
    """Blender's io_scene_gltf2 uri_to_path: backslashes as slashes, percent-decoded, normpath."""
    raw = uri.replace("\\", "/").encode()
    raw = re.sub(rb"%([0-9A-Fa-f]{2})", lambda m: bytes([int(m[1], 16)]), raw)
    return os.path.normpath(raw.decode("utf-8", "replace"))


def _gltf_json(p):
    """The JSON of a .gltf, or the JSON chunk of a .glb (the binary chunk is not read)."""
    with open(p, "rb") as f:
        if p.lower().endswith(".glb"):
            head = f.read(20)
            if len(head) < 20 or head[:4] != b"glTF" or head[16:20] != b"JSON":
                raise ValueError("not a GLB file")
            raw = f.read(struct.unpack_from("<I", head, 12)[0])
        else:
            raw = f.read()
    try:
        doc = json.loads(raw)
    except ValueError as e:
        raise ValueError(f"glTF JSON: {e}") from None
    if not isinstance(doc, dict):
        raise TypeError("glTF JSON is not an object")
    return doc


@edit
def import_(args):
    """Import glTF/GLB, FBX, OBJ or STL into the scene.
    path: str — existing file under the allowed folders"""
    p = confine(want(args, "path", "str"), must_exist=True, exts=set(IMPORTERS))
    if p.lower().endswith((".gltf", ".glb")):
        _check_gltf_uris(p)
    before, blocks = set(bpy.data.objects), external_blocks()
    with (
        _vetted_obj(p) if p.lower().endswith(".obj") else nullcontext(p) as source,
        bpy.context.temp_override(**gui_override()),
    ):
        _blender_op(IMPORTERS[os.path.splitext(p)[1].lower()], source)
    new = sorted(o.name for o in set(bpy.data.objects) - before)
    names = ",".join(new[:8]) + (f",… +{len(new) - 8}" if len(new) > 8 else "")
    return _scrubbed(f"{len(new)} objects: {names}", scrub_external(blocks))


@edit
def tex(args):
    """Image texture into a material (made by mat): base color, roughness or normal map.
    mat: material name; path: .png/.jpg/.tif/.exr/.webp under the allowed folders
    to: color|rough|normal (color)"""
    m = bpy.data.materials.get(want(args, "mat", "str"))
    if m is None or m.node_tree is None:
        raise ValueError("no material with nodes by that name (create it with mat)")
    to = want(args, "to", "str", "color")
    if to not in TEX_INPUTS:
        raise ValueError("to must be color, rough or normal")
    p = confine(want(args, "path", "str"), must_exist=True, exts=TEXTURES)
    img = bpy.data.images.load(p, check_existing=True)
    if to != "color":
        img.colorspace_settings.name = "Non-Color"  # data, not colour
    tree, bsdf = m.node_tree, principled(m.node_tree)
    node = tree.nodes.new("ShaderNodeTexImage")
    node.image = img
    out = node.outputs["Color"]
    if to == "normal":
        normal_map = tree.nodes.new("ShaderNodeNormalMap")
        tree.links.new(out, normal_map.inputs["Color"])
        out = normal_map.outputs["Normal"]
    tree.links.new(out, bsdf.inputs[TEX_INPUTS[to]])
    return f"{img.name} -> {m.name}.{to}"


@edit
def export(args):
    """Export objects to glTF/GLB, FBX, OBJ or STL.
    path: str — file under the allowed folders (.glb .gltf .fbx .obj .stl)
    names: list — objects to export (all visible objects)"""
    p = confine(want(args, "path", "str"), exts=set(EXPORTERS))
    names = want(args, "names", "list", None)
    chosen = [obj(n) for n in names] if names else list(bpy.context.visible_objects)
    with _selection(chosen), _safe_image_names(), bpy.context.temp_override(**gui_override()):
        _blender_op(EXPORTERS[os.path.splitext(p)[1].lower()], p)
    return f"{_short(p)}: {len(chosen)} objects"


_UNSAFE = re.compile(r"[^\w\-. ]")


@contextmanager
def _safe_image_names():
    """Exporters write textures as <folder>/<image name>.<ext>: names become plain file names."""
    old = {}
    for img in bpy.data.images:
        safe = _UNSAFE.sub("_", img.name).strip(". ") or "image"
        if safe != img.name:
            old[img] = img.name
            img.name = safe
    try:
        yield
    finally:
        for img, name in old.items():
            img.name = name


def _blender_op(fn, *a):
    """Runs an importer/exporter; its errors come back as their last line, not a traceback."""
    try:
        fn(*a)
    except RuntimeError as e:
        lines = [x.strip() for x in str(e).splitlines() if x.strip()]
        raise RuntimeError(lines[-1] if lines else "failed") from None


@edit
def render(args):
    """Render a still to a file.
    path: .png/.jpg in the allowed folders; res [w,h]; engine; samples; camera (scene's)"""
    p = confine(_no_template(want(args, "path", "str")), exts=set(IMAGES))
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
    res = want(args, "res", "list", [r.resolution_x, r.resolution_y])
    if len(res) != 2 or not all(isinstance(v, int) and 16 <= v <= 8192 for v in res):
        raise ValueError("res must be [w, h], 16..8192")
    w, h = res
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
        s["camera"] = _camera(args)
    return s


def _camera(args):
    cam = obj(want(args, "camera", "str"))
    if cam.type != "CAMERA":
        raise ValueError(f"{cam.name[:40]} is not a camera")
    return cam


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
        settings["camera"] = _camera(args)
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
