# SPDX-License-Identifier: GPL-3.0-or-later
"""The `py` tool: Python in Blender, off unless the user turns it on in Blender's UI.

Modes: off (default) refuses; ask shows the code in a dialog and runs it only when the user ticks
"I have read it" and clicks Run (GUI only); on runs it. The mode is read from the add-on
preferences, which no request can reach; headless, from BMCP_PY (on|off) given on bmcp's own
command line. Every call, refused or not, is logged before anything runs: time, mode, decision,
size, SHA-256, first line — appended to `<bmcp home>/py-log.txt` (the record), mirrored in the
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

LOG_TEXT, PENDING_TEXT, LOG_FILE = "bmcp-py-log", "bmcp-py-pending", "py-log.txt"
LOG_LINES, LOG_BYTES, LOG_KEEP = 500, 1 << 20, 3  # mirror lines, file size, old files kept
MAX_CODE, MAX_OUT, MAX_RESULT = 1 << 20, 4000, 16000
COOLDOWN = 10.0  # seconds after the user refuses during which new ask calls are refused
OFF = "py is off: turn it on in Blender > Preferences > Add-ons > bmcp (never over the socket)"
_pending = {}  # the one call waiting for the user's answer in ask mode
_refused_at = [0.0]
_last = [""]  # last line written to the record: what the panel shows, whatever a .blend carries
_mirrored = [False]  # a mirror existed when the save began
SAVE_HANDLERS = (("save_pre", "on_save_pre"), ("save_post", "on_save_post"))


class PyError(BatchError):
    """The code's own error, already one line: line number first, then type and message."""


@tool
def py(args, server):
    """Run Python in Blender (only if enabled in Blender's UI); assign data to `result`.
    code: str — Python; bpy, C (context) and D (data) are imported"""
    code = args.get("code")
    current = mode()
    if not isinstance(code, str) or not code.strip() or len(code) > MAX_CODE:
        audit(current, "refused (bad code)", code if isinstance(code, str) else repr(code)[:200])
        raise ValueError("code must be a non-empty string of at most 1 MiB")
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
    except BaseException as e:  # noqa: BLE001 — user code: any error (SystemExit too) is the answer
        printed = out.getvalue().strip()
        seen = f" | stdout …{printed[-60:]!r}" if printed else ""  # what it printed before failing
        raise PyError(f"{_where(e)}{type(e).__name__}: {str(e)[:100]}{seen}") from None
    finally:
        undo_step("bmcp: py")
    return _answer(ns.get("result"), out.getvalue())


def _where(e):
    line = getattr(e, "lineno", None) if isinstance(e, SyntaxError) else None
    for frame in traceback.extract_tb(e.__traceback__):
        if frame.filename == "<bmcp py>":
            line = frame.lineno
    return f"line {line}: " if line else ""  # first, so a long message cannot cut it off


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


# -- audit log ---------------------------------------------------------------------------------
def log_path():
    return os.path.join(os.path.dirname(sys.modules[__package__].session_dir()), LOG_FILE)


def audit(current, decision, code):
    """One log line, written before the code runs (or is refused). The file is the record: append
    only, kept outside any .blend; the text block only mirrors its tail, and is never saved."""
    first = next((ln.strip() for ln in code.splitlines() if ln.strip()), "")
    digest = hashlib.sha256(code.encode()).hexdigest()[:16]
    line = (f"{time.strftime('%Y-%m-%d %H:%M:%S')} {current} {decision} {len(code.encode())}B "
            f"sha256:{digest} {first[:60]!r}")
    print(f"bmcp py: {line}", file=sys.stderr, flush=True)
    path = log_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path) and os.path.getsize(path) > LOG_BYTES:
        for n in range(LOG_KEEP - 1, 0, -1):  # py-log.txt.1 → .2 → .3: refusals cannot flush runs
            if os.path.exists(f"{path}.{n}"):
                os.replace(f"{path}.{n}", f"{path}.{n + 1}")
        os.replace(path, path + ".1")
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    _last[0] = line
    _mirror(path)


def _mirror(path):
    with open(path, encoding="utf-8") as f:
        tail = f.readlines()[-LOG_LINES:]
    _text(LOG_TEXT).from_string("".join(tail))


def _text(name):
    """A fresh text block that can never run as a module (one from an opened .blend could)."""
    old = bpy.data.texts.get(name)
    if old is not None:
        bpy.data.texts.remove(old)
    text = bpy.data.texts.new(name)
    text.use_module = False
    return text


def last_log_line():
    return _last[0]


# -- ask: the user decides in a dialog -----------------------------------------------------
def _ask(call, code):
    why = None
    if _pending:
        why = "another py call is waiting for the user in Blender"
    elif time.monotonic() - _refused_at[0] < COOLDOWN:
        why = f"the user refused a py call less than {COOLDOWN:.0f} s ago; ask them first"
    if why:
        audit("ask", "refused (busy)", code)
        if call.resume():
            call.finish(err=why)
        return
    audit("ask", "asked", code)
    _text(PENDING_TEXT).from_string(code)
    _pending.update(call=call, code=code)
    try:
        with bpy.context.temp_override(**gui_override()):
            shown = bpy.ops.bmcp.py_confirm("INVOKE_DEFAULT")
        if "RUNNING_MODAL" not in shown:
            raise RuntimeError("Blender did not show the py dialog")
    except Exception:
        _drop_pending()  # the next ask call must not find a dead one waiting
        raise


def pending_code():
    return _pending.get("code")


def _drop_pending():
    _pending.clear()
    text = bpy.data.texts.get(PENDING_TEXT)
    if text is not None:
        bpy.data.texts.remove(text)


def answer(accepted, why="refused by the user"):
    """The dialog's Run (True) or not (False, with the reason logged). A call whose client gave up
    never runs."""
    call, code = _pending.get("call"), _pending.get("code", "")
    _drop_pending()
    if call is None:
        return "nothing waiting"
    if not call.resume():
        audit("ask", "too late (client gave up)", code)
        return "too late: bmcp stopped waiting; nothing ran"
    try:
        audit("ask", "run" if accepted else why, code)
    except OSError as e:  # no record, no run; and the client must hear it
        call.finish(err=f"not run: the py log could not be written ({e.strerror})")
        return "not run: log not writable"
    if not accepted:
        if why.startswith("refused"):  # Cancel, Enter, Run unticked: not a file load
            _refused_at[0] = time.monotonic()
        call.finish(err=f"not run: {why}")
        return why
    try:
        call.finish(ok=run(code))
    except PyError as e:
        call.finish(err=short_error(e))
    return "ran"


@bpy.app.handlers.persistent
def on_save_pre(*_args):
    """The mirror is taken out of every saved file: the log must not travel in shared .blends."""
    text = bpy.data.texts.get(LOG_TEXT)
    _mirrored[0] = text is not None
    if text is not None:
        bpy.data.texts.remove(text)


@bpy.app.handlers.persistent
def on_save_post(*_args):
    if _mirrored[0] and os.path.exists(log_path()):
        _mirror(log_path())


@bpy.app.handlers.persistent
def on_load_post(*_args):
    """A .blend saved before bmcp kept the mirror out of files may carry an old `bmcp-py-log`:
    it shows the record instead."""
    path = log_path()
    if LOG_TEXT in bpy.data.texts and os.path.exists(path):
        _mirror(path)


@bpy.app.handlers.persistent
def on_load(*_args):
    """A file load closes the dialog: not the user's refusal, and the code must not run."""
    if _pending:
        answer(False, why="cancelled: a file was opened")


def keep_log_out_of_saves(on=True):
    """GUI and headless alike: no saved .blend carries the log mirror."""
    for kind, name in SAVE_HANDLERS:
        handlers, fn = getattr(bpy.app.handlers, kind), globals()[name]
        if fn in handlers:
            handlers.remove(fn)
        if on:
            handlers.append(fn)
