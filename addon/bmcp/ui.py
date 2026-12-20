# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender UI: the preferences (the only place the py mode changes), the ask dialog, and a
sidebar panel that always shows the listener and the py mode."""

import sys

import bpy

from . import pyexec

SHOWN_LINES, WIDTH = 14, 100


class Preferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    py_mode: bpy.props.EnumProperty(
        name="Python (py)",
        items=[("OFF", "Off", "Refuse every py call (default)"),
               ("ASK", "Ask", "Show each call's code and run it only when you click Run"),
               ("ON", "On", "Run every py call with your rights, no questions")],
        default="OFF",
    )

    def draw(self, context):
        self.layout.prop(self, "py_mode", expand=True)
        if self.py_mode == "ON":
            self.layout.label(text="Any client with the session key runs code as you.", icon="ERROR")
        self.layout.label(text=f"Every call is logged in the text block {pyexec.LOG_TEXT}.")


class BMCP_OT_py_confirm(bpy.types.Operator):
    """Run the Python code a bmcp client sent?"""

    bl_idname = "bmcp.py_confirm"
    bl_label = "bmcp: run this Python?"
    bl_options = {"INTERNAL"}  # noqa: RUF012 - Blender reads a set

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=640, confirm_text="Run")

    def draw(self, context):
        code = pyexec.pending_code() or ""
        lines = code.splitlines()
        col = self.layout.column(align=True)
        col.label(text=f"{len(lines)} lines, {len(code.encode())} bytes. It runs with your rights.",
                  icon="ERROR")
        for ln in lines[:SHOWN_LINES]:
            col.label(text=ln[:WIDTH] + (f" …(+{len(ln) - WIDTH} chars)" if len(ln) > WIDTH else "")
                      if ln else " ")
        if len(lines) > SHOWN_LINES:
            col.label(text=f"… {len(lines) - SHOWN_LINES} more lines: Text Editor > "
                           f"{pyexec.PENDING_TEXT}")

    def execute(self, context):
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
        log = bpy.data.texts.get(pyexec.LOG_TEXT)
        last = next((ln.body for ln in reversed(log.lines) if ln.body), "") if log else ""
        if last:
            col.label(text=last[11:71])  # time, mode, decision, size


CLASSES = (Preferences, BMCP_OT_py_confirm, BMCP_PT_panel)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
