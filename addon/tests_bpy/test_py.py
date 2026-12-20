# SPDX-License-Identifier: GPL-3.0-or-later
"""py: off by default, the mode never reachable from a request, every call logged first."""

import os

import bpy
from bmcp import pyexec
from bmcp.server import BatchError
from helpers import SceneTest, batch, call


class PyTest(SceneTest):
    def setUp(self):
        super().setUp()
        old = os.environ.pop("BMCP_PY", None)
        self.addCleanup(lambda: os.environ.__setitem__("BMCP_PY", old) if old
                        else os.environ.pop("BMCP_PY", None))

    def log(self):
        text = bpy.data.texts.get(pyexec.LOG_TEXT)
        return [ln.body for ln in text.lines if ln.body] if text else []

    def py(self, code):
        return call("py", code=code)

    def test_off_by_default_and_logged(self):
        with self.assertRaises(PermissionError) as cm:
            self.py("bpy.data.objects.remove(bpy.data.objects['Cube'])")
        self.assertIn("Preferences", str(cm.exception))
        self.assertLessEqual(len(str(cm.exception).encode()), 200)
        self.assertIn("Cube", bpy.data.objects)
        self.assertRegex(self.log()[-1], r" off refused \d+B sha256:[0-9a-f]{16} ")

    def test_headless_has_no_ask_and_only_on_means_on(self):
        for value in ("ask", "ON", "1", "yes"):
            os.environ["BMCP_PY"] = value
            self.assertEqual(pyexec.mode(), "off", value)

    def test_mode_is_not_reachable_from_requests(self):
        for path in ("preferences.addons", "window_manager.windows"):
            with self.assertRaises(BatchError):
                batch(["prop", {"on": "@scene", "path": path + ".x", "value": 1}])

    def test_on_returns_result_stdout_and_errors_with_line(self):
        os.environ["BMCP_PY"] = "on"
        self.assertEqual(self.py("result = {'n': len(D.objects)}"), {"n": 3})
        self.assertEqual(self.py("print('hi')"), "hi\n")
        self.assertEqual(self.py("print('a'); result = [1]"), {"result": [1], "stdout": "a\n"})
        self.assertEqual(self.py("x = 1"), "ok")
        self.assertEqual(self.py("result = C.scene"), repr(bpy.context.scene))
        with self.assertRaises(RuntimeError) as cm:
            self.py("a = 1\nraise ValueError('boom')")
        self.assertEqual(str(cm.exception), "ValueError: boom (line 2)")
        with self.assertRaises(RuntimeError) as cm:
            self.py("def (")
        self.assertIn("SyntaxError", str(cm.exception))
        with self.assertRaises(RuntimeError) as cm:
            self.py("import sys; sys.exit(3)")
        self.assertIn("SystemExit", str(cm.exception))  # Blender keeps running
        self.assertTrue(self.py("print('x' * 10000)").endswith("6001 more chars"))

    def test_log_written_before_the_code_runs_and_capped(self):
        os.environ["BMCP_PY"] = "on"
        seen = self.py(f"result = bpy.data.texts['{pyexec.LOG_TEXT}'].lines[-2].body")
        self.assertIn(" on run ", seen)  # the call's own line was there while it ran
        for i in range(pyexec.LOG_LINES + 5):
            pyexec.audit("on", "run", f"x = {i}")
        self.assertEqual(len(self.log()), pyexec.LOG_LINES)
        self.assertIn("x = 504", self.log()[-1])

    def test_bad_args(self):
        os.environ["BMCP_PY"] = "on"
        for code in (None, "", "   ", 3):
            with self.assertRaises(ValueError):
                call("py", code=code)
