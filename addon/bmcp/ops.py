# SPDX-License-Identifier: GPL-3.0-or-later
"""Operations run on Blender's main thread.

Tool ops (`TOOL_OPS`) answer one MCP tool each. Edit ops (`EDITS`) run inside an `ops` batch;
their docstring's first line is what `help` shows, the rest is what `help <op>` adds.

An edit op is `def name(args)` (trailing `_` dropped from the name: `del_` → `del`): it validates
its args with `want()`, finds objects with `obj()`, and returns a short one-line result or None.
Errors are raised with an actionable message; the batch turns them into one line."""

import bpy

from .server import BatchError, short_error

TOOL_OPS = {}
EDITS = {}


def tool(fn):
    TOOL_OPS[fn.__name__] = fn
    return fn


def edit(fn):
    EDITS[fn.__name__.rstrip("_")] = fn
    return fn


def run(op, args, server):
    fn = TOOL_OPS.get(op)
    if fn is None:
        raise KeyError(f"unknown op {op!r}")
    return fn(args, server)


@tool
def ping(args, server):
    return {"blender": bpy.app.version_string, "executed": server.executed}


@tool
def help(args, server):
    name = args.get("op")
    if name is not None and not isinstance(name, str):
        raise ValueError("op must be an op name; help with no args lists them")
    if not name:
        return "\n".join(f"{n}: {_doc(fn)[0]}" for n, fn in EDITS.items()) or "no ops"
    fn = EDITS.get(name) or TOOL_OPS.get(name)
    if fn is None or fn.__doc__ is None:
        raise KeyError(f"unknown op {str(name)[:40]!r}; help lists ops")
    return "\n".join(_doc(fn))


def _doc(fn):
    lines = [ln.strip() for ln in (fn.__doc__ or "").strip().splitlines()]
    return [ln for ln in lines if ln] or ["(no doc)"]


@tool
def batch(args, server):
    """Runs edit ops in order as one undo step; stops at the first error. One line per op.
    A failure is one error line naming the op; the ops before it stay applied."""
    ops = args.get("ops")
    if not isinstance(ops, list) or not ops:
        raise ValueError("ops must be a non-empty list of [op, {args}]")
    out = []
    try:
        for i, item in enumerate(ops):
            name, op_args = _unpack(item, i)
            fn = EDITS.get(name)
            if fn is None:
                raise KeyError(f"unknown op {name[:40]!r}; help lists ops")
            out.append(f"{i} {name}: {fn(op_args) or 'ok'}")
    except Exception as e:  # re-raised as one line naming the failed op
        done = len(out)
        cause = short_error(e).encode()[:120].decode(errors="ignore")
        raise BatchError(f"op {done}: {cause}; {done} done, rest not run") from e
    finally:
        if out:
            bpy.context.view_layer.update()  # world matrices and bounds current for reads
            undo_step(f"bmcp: {len(out)} ops")
    return "\n".join(out)


def undo_step(message):
    """One undo step for the batch. After a file load from a timer the context has no window:
    give it the window's; if Blender still refuses, the load has just reset the history anyway."""
    with bpy.context.temp_override(**gui_override()):
        if bpy.ops.ed.undo_push.poll():
            bpy.ops.ed.undo_push(message=message)


def _unpack(item, i):
    if isinstance(item, list) and len(item) in (1, 2) and isinstance(item[0], str):
        args = item[1] if len(item) == 2 else {}
        if isinstance(args, dict):
            return item[0], args
    raise TypeError(f"op {i} must be [name, {{args}}]")


# -- helpers for edit ops ------------------------------------------------------------------
REQUIRED = object()
_KINDS = {
    "str": str,
    "int": int,
    "num": (int, float),
    "bool": bool,
    "list": list,
    "dict": dict,
}


def want(args, key, kind, default=REQUIRED):
    """`args[key]` checked against `kind` ('str', 'int', 'num', 'bool', 'list', 'dict', 'vec3')."""
    if key not in args or args[key] is None:
        if default is REQUIRED:
            raise ValueError(f"missing arg {key!r}")
        return default
    v = args[key]
    if kind == "vec3":
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return (float(v),) * 3
        if isinstance(v, list) and len(v) == 3 and all(_is_num(x) for x in v):
            return tuple(float(x) for x in v)
        raise ValueError(f"{key} must be [x,y,z] or a number")
    ok = _is_num(v) if kind == "num" else isinstance(v, _KINDS[kind])
    if not ok or (kind == "int" and isinstance(v, bool)):
        raise ValueError(f"{key} must be {kind}")
    if kind == "str":
        no_controls(key, v)
    return v


def no_controls(key, v):
    """Names and paths never hold control characters: a newline in a name would become a line of
    its own in files Blender writes (an exported .mtl) and later reads back."""
    if any(c < " " or c == "\x7f" for c in v):
        raise ValueError(f"{key} must not contain control characters")


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def obj(name):
    o = bpy.data.objects.get(name) if isinstance(name, str) else None
    if o is None:
        raise KeyError(f"no object {str(name)[:60]!r}; scene lists objects")
    return o


def gui_override():
    """Context for operators that need a window/3D view: empty headless or when none is open."""
    if bpy.app.background:  # a window may exist but nothing draws
        return {}
    wm = bpy.context.window_manager
    for window in wm.windows if wm else ():
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                region = next((r for r in area.regions if r.type == "WINDOW"), None)
                return {"window": window, "screen": window.screen, "area": area, "region": region}
    return {}


# Op modules register themselves on import.
from . import edits, files, props, pyexec, scene  # noqa: F401
