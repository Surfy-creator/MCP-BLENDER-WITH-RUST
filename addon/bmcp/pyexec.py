# SPDX-License-Identifier: GPL-3.0-or-later
"""The `py` tool: Python in Blender, off unless the user turns it on in Blender's UI.

Modes: off (default) refuses; ask shows the code in a dialog and runs it only on the user's
click (GUI only); on runs it. The mode is read from the add-on preferences, which no request can
reach; headless, from BMCP_PY (on|off) given on bmcp's own command line. Every call, refused or
not, is logged before anything runs: time, mode, decision, size, SHA-256, first line — in the
`bmcp-py-log` text block and on stderr. "On" means the code runs with the user's rights."""

import contextlib
import hashlib
import io
import json
import os
import sys
import time
import traceback

import bpy

from .ops import gui_override, tool, undo_step
from .server import BatchError, Deferred, short_error

LOG_TEXT, PENDING_TEXT = "bmcp-py-log", "bmcp-py-pending"
LOG_LINES, MAX_CODE, MAX_OUT, MAX_RESULT = 500, 1 << 20, 4000, 16000
OFF = "py is off: turn it on in Blender > Preferences > Add-ons > bmcp (never over the socket)"
_pending = {}  # the one call waiting for the user's answer in ask mode


class PyError(BatchError):
    """The code's own error, already one line: type, message, line number."""


@tool
def py(args, server):
    """Run Python in Blender (only if enabled in Blender's UI); assign data to `result`.
    code: str — Python; bpy, C (context) and D (data) are imported"""
    code = args.get("code")
    if not isinstance(code, str) or not code.strip() or len(code) > MAX_CODE:
        raise ValueError("code must be a non-empty string of at most 1 MiB")
    current = mode()
    if current == "off":
        audit(current, "refused", code)
        raise PermissionError(OFF)
    if current == "ask":
        return Deferred(lambda call: _ask(call, code))
    audit(current, "run", code)
    return run(code)


def mode():
    """off | ask | on. Headless there is no one to ask: BMCP_PY=on|off, anything else is off."""
    if bpy.app.background:
        return "on" if os.environ.get("BMCP_PY") == "on" else "off"
    addon = bpy.context.preferences.addons.get(__package__)
    prefs = getattr(addon, "preferences", None)
    return prefs.py_mode.lower() if prefs is not None else "off"


def run(code):
    """Runs `code`, one undo step; the answer is `result` (JSON when it can be) and/or stdout."""
    ns = {"__name__": "__bmcp_py__", "bpy": bpy, "C": bpy.context, "D": bpy.data}
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            exec(compile(code, "<bmcp py>", "exec"), ns)  # noqa: S102 — the point of py, gated above
    except (Exception, SystemExit) as e:  # noqa: BLE001 — user code: any error is the answer
        raise PyError(f"{type(e).__name__}: {e}{_where(e)}") from None
    finally:
        undo_step("bmcp: py")
    return _answer(ns.get("result"), out.getvalue())


def _where(e):
    line = getattr(e, "lineno", None) if isinstance(e, SyntaxError) else None
    for frame in traceback.extract_tb(e.__traceback__):
        if frame.filename == "<bmcp py>":
            line = frame.lineno
    return f" (line {line})" if line else ""


def _answer(result, stdout):
    if result is not None:
        try:
            size = len(json.dumps(result))
        except (TypeError, ValueError):
            result, size = repr(result)[:MAX_OUT], 0
        if size > MAX_RESULT:  # every answer is read by the model: keep it bounded
            result = json.dumps(result)[:MAX_RESULT] + f"… {size - MAX_RESULT} more chars"
    if len(stdout) > MAX_OUT:
        stdout = stdout[:MAX_OUT] + f"… {len(stdout) - MAX_OUT} more chars"
    if result is not None and stdout:
        return {"result": result, "stdout": stdout}
    if result is not None:
        return result
    return stdout or "ok"


def audit(current, decision, code):
    """One log line, written before the code runs (or is refused)."""
    first = next((ln.strip() for ln in code.splitlines() if ln.strip()), "")
    digest = hashlib.sha256(code.encode()).hexdigest()[:16]
    line = (f"{time.strftime('%Y-%m-%d %H:%M:%S')} {current} {decision} {len(code.encode())}B "
            f"sha256:{digest} {first[:60]!r}")
    print(f"bmcp py: {line}", file=sys.stderr, flush=True)
    text = bpy.data.texts.get(LOG_TEXT) or bpy.data.texts.new(LOG_TEXT)
    lines = [ln.body for ln in text.lines if ln.body][-(LOG_LINES - 1):] + [line]
    text.from_string("\n".join(lines) + "\n")


# -- ask: the user decides in a dialog -----------------------------------------------------
def _ask(call, code):
    if _pending:
        audit("ask", "refused (another call waiting)", code)
        call.resume() and call.finish(err="another py call is waiting for the user in Blender")
        return
    audit("ask", "asked", code)
    text = bpy.data.texts.get(PENDING_TEXT) or bpy.data.texts.new(PENDING_TEXT)
    text.from_string(code)
    _pending.update(call=call, code=code)
    try:
        with bpy.context.temp_override(**gui_override()):
            shown = bpy.ops.bmcp.py_confirm("INVOKE_DEFAULT")
        if "RUNNING_MODAL" not in shown:
            raise RuntimeError("Blender did not show the py dialog")
    except Exception:
        _pending.clear()  # the next ask call must not find a dead one waiting
        raise


def pending_code():
    return _pending.get("code")


def answer(accepted):
    """The dialog's Run (True) or Cancel/Esc (False). A call whose client gave up never runs."""
    call, code = _pending.pop("call", None), _pending.pop("code", "")
    if call is None:
        return "nothing waiting"
    if not call.resume():
        audit("ask", "too late (client gave up)", code)
        return "too late: bmcp stopped waiting; nothing ran"
    if not accepted:
        audit("ask", "refused by the user", code)
        call.finish(err="refused in Blender by the user")
        return "refused"
    audit("ask", "run", code)
    try:
        call.finish(ok=run(code))
    except PyError as e:
        call.finish(err=short_error(e))
    return "ran"
