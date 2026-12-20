# SPDX-License-Identifier: GPL-3.0-or-later
"""Operations run on Blender's main thread.

Tool ops (`TOOL_OPS`) answer one MCP tool each. Edit ops (`EDITS`) run inside an `ops` batch;
their docstring's first line is what `help` shows, the rest is what `help <op>` adds."""

import bpy

from .server import short_error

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
        raise BatchError(f"op {done}: {short_error(e)}; {done} done, rest not run") from e
    finally:
        if out:
            bpy.ops.ed.undo_push(message=f"bmcp: {len(out)} ops")
    return "\n".join(out)


class BatchError(Exception):
    pass


def _unpack(item, i):
    if isinstance(item, list) and len(item) in (1, 2) and isinstance(item[0], str):
        args = item[1] if len(item) == 2 else {}
        if isinstance(args, dict):
            return item[0], args
    raise TypeError(f"op {i} must be [name, {{args}}]")
