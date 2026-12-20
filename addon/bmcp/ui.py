# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender UI: the preferences (the only place the py mode changes), the ask dialog, and a
sidebar panel that always shows the listener and the py mode."""

import sys

import bpy

from . import pyexec

SHOWN_ROWS = 18
TEXT_WIDTH = 560  # px at 1x scale for the code rows of the 640 px dialog, margins left out


def display(line):
    """A code line as shown: tabs as spaces; invisible characters (zero-width, bidi overrides,
    controls) and anything past Latin-1 (look-alikes such as Cyrillic o, U+043E) spelled out as \\uXXXX,
    so nothing can hide or pass for something else."""
    return "".join(c if c.isprintable() and ord(c) <= 0xFF else f"\\u{ord(c):04x}"
                   for c in line.replace("\t", "    "))


def wrap(line, limit, measure):
    """Pieces of `line` that each measure at most `limit`: Blender clips a wider label in the
    middle, which would hide code from the user."""
    pieces, piece = [], ""
    for c in line:
        if piece and measure(piece + c) > limit:
            pieces.append(piece)
            piece = ""
        piece += c
    return [*pieces, piece]


def _measure(context):
    import blf

    blf.size(0, context.preferences.ui_styles[0].widget.points)
    return lambda s: blf.dimensions(0, s)[0]


class Preferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    py_mode: bpy.props.EnumProperty(
        name="Python (py)",
        items=[("OFF", "Off", "Refuse every py call (default)"),
               ("ASK", "Ask", "Show each call's code and run it only when you tick and click Run"),
               ("ON", "On", "Run every py call with your rights, no questions")],
        default="OFF",
    )

    def draw(self, context):
        self.layout.prop(self, "py_mode", expand=True)
        if self.py_mode == "ON":
            self.layout.label(text="Any client with the session key runs code as you.", icon="ERROR")
        self.layout.label(text=f"Every call is logged in {pyexec.log_path()} "
                               f"(mirrored in the text block {pyexec.LOG_TEXT}).")


class BMCP_OT_py_confirm(bpy.types.Operator):
    """Run the Python code a bmcp client sent?"""

    bl_idname = "bmcp.py_confirm"
    bl_label = "bmcp: run this Python?"
    bl_options = {"INTERNAL"}  # noqa: RUF012 - Blender reads a set

    read: bpy.props.BoolProperty(name="I have read all of it", default=False)

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=640, confirm_text="Run")

    def draw(self, context):
        code = pyexec.pending_code() or ""
        lines = code.replace("\r\n", "\n").replace("\r", "\n").split("\n")  # as Python reads it
        col = self.layout.column(align=True)
        col.label(text=f"{len(lines)} lines, {len(code.encode())} bytes. It runs with your rights.",
                  icon="ERROR")
        measure, rows, partial = _measure(context), [], False
        for n, ln in enumerate(lines, 1):
            if len(rows) >= SHOWN_ROWS:
                partial = True
                break
            shown = display(ln)
            pieces = wrap(shown[: SHOWN_ROWS * 200], TEXT_WIDTH * 0.85, measure)
            partial |= len(pieces) > 1 or shown != ln
            rows += [f"{n:>3} {p}" if i == 0 else f"     \u21aa {p}" for i, p in enumerate(pieces)]
        partial |= len(rows) > SHOWN_ROWS
        for row in rows[:SHOWN_ROWS]:
            col.label(text=row)
        if partial:
            col.label(text=f"Not all shown as typed: full code in Text Editor > {pyexec.PENDING_TEXT}",
                      icon="TEXT")
        self.layout.prop(self, "read")

    def execute(self, context):
        if not self.read:  # Enter alone, or Run without reading: a refusal, never a run
            pyexec.answer(False, why="refused: Run without ticking 'I have read all of it'")
            self.report({"WARNING"}, "bmcp py: not run (tick 'I have read all of it' first)")
            return {"CANCELLED"}
        self.report({"INFO"}, f"bmcp py: {pyexec.answer(True)}")
        return {"FINISHED"}

    def cancel(self, context):  # Cancel, Esc, or a click outside the dialog
        pyexec.answer(False)


class BMCP_PT_panel(bpy.types.Panel):
    bl_label = "bmcp"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "bmcp"

    def draw(self, context):
        server = getattr(sys.modules[__package__], "_server", None)
        col = self.layout.column(align=True)
        if server is None:
            col.label(text="Not listening", icon="CANCEL")
        else:
            col.label(text=f"127.0.0.1:{server.port} · {server.client_count()} clients",
                      icon="LINKED")
        mode = pyexec.mode()
        row = col.row()
        row.alert = mode == "on"
        row.label(text=f"Python: {mode}", icon="SCRIPT" if mode != "off" else "LOCKED")
        last = pyexec.last_log_line()
        if last:
            col.label(text=last[11:71])  # time, mode, decision, size


CLASSES = (Preferences, BMCP_OT_py_confirm, BMCP_PT_panel)


HANDLERS = (("load_pre", pyexec.on_load), ("load_post", pyexec.on_load_post),
            ("save_pre", pyexec.on_save_pre), ("save_post", pyexec.on_save_post))


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    for kind, fn in HANDLERS:
        getattr(bpy.app.handlers, kind).append(fn)


def unregister():
    for kind, fn in HANDLERS:
        if fn in getattr(bpy.app.handlers, kind):
            getattr(bpy.app.handlers, kind).remove(fn)
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
