# SPDX-License-Identifier: GPL-3.0-or-later
"""py: off by default, the mode never reachable from a request, every call logged first."""

import os
import shutil
import tempfile

import bpy
from bmcp import ops, props, pyexec, ui  # noqa: F401 — ops first: it loads the op modules in order
from bmcp.server import BatchError, Call
from helpers import SceneTest, batch, call


class PyTest(SceneTest):
    def setUp(self):
        super().setUp()
        old = os.environ.pop("BMCP_PY", None)
        self.addCleanup(lambda: os.environ.__setitem__("BMCP_PY", old) if old
                        else os.environ.pop("BMCP_PY", None))
        home, old_home = tempfile.mkdtemp(prefix="bmcp-py-"), os.environ.get("BMCP_HOME")
        os.environ["BMCP_HOME"] = home  # the audit file of these tests, never the user's
        self.addCleanup(shutil.rmtree, home, True)
        self.addCleanup(lambda: os.environ.__setitem__("BMCP_HOME", old_home) if old_home
                        else os.environ.pop("BMCP_HOME", None))
        pyexec._pending.clear()
        pyexec._refused_at[0] = 0.0

    def file_log(self):
        with open(pyexec.log_path(), encoding="utf-8") as f:
            return f.read().splitlines()

    def waiting(self, code="x = 1"):
        """A deferred ask call as the server holds it, without a dialog (none headless)."""
        call = Call("py", {"code": code})
        call.start()
        call.deferred = True
        pyexec._text(pyexec.PENDING_TEXT).from_string(code)
        pyexec._pending.update(call=call, code=code)
        return call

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
        # No prop root leads there...
        for path in ("preferences.addons", "window_manager.windows"):
            with self.assertRaises(BatchError) as cm:
                batch(["prop", {"on": "@scene", "path": path + ".x", "value": 1}])
            self.assertIn("cannot resolve", str(cm.exception))
        # ...and the guard refuses those owners even if one did (preferences hold the py mode).
        prefs, wm = bpy.context.preferences.view, bpy.data.window_managers[0]
        for owner, name in ((prefs, "ui_scale"), (wm, "preset_name")):
            with self.assertRaises(PermissionError) as cm:
                props.check_settable(owner, owner.bl_rna.properties[name])
            self.assertIn("not scene data", str(cm.exception))

    def test_on_returns_result_stdout_and_errors_with_line(self):
        os.environ["BMCP_PY"] = "on"
        self.assertEqual(self.py("result = {'n': len(D.objects)}"), {"n": 3})
        self.assertEqual(self.py("print('hi')"), "hi\n")
        self.assertEqual(self.py("print('a'); result = [1]"), {"result": [1], "stdout": "a\n"})
        self.assertEqual(self.py("x = 1"), "ok")
        self.assertEqual(self.py("result = C.scene"), repr(bpy.context.scene))
        with self.assertRaises(pyexec.PyError) as cm:
            self.py("a = 1\nraise ValueError('boom')")
        self.assertEqual(str(cm.exception), "line 2: ValueError: boom")
        with self.assertRaises(pyexec.PyError) as cm:
            self.py("def (")
        self.assertIn("SyntaxError", str(cm.exception))
        with self.assertRaises(pyexec.PyError) as cm:
            self.py("import sys; sys.exit(3)")
        self.assertIn("SystemExit", str(cm.exception))  # Blender keeps running
        self.assertTrue(self.py("print('x' * 10000)").endswith("6001 more chars"))
        big = self.py("result = ['x' * 100] * 1000")
        self.assertTrue(big.endswith("more chars"), big[-40:])
        self.assertLess(len(big), pyexec.MAX_RESULT + 40)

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

    def test_long_error_keeps_its_line_number(self):
        os.environ["BMCP_PY"] = "on"
        with self.assertRaises(pyexec.PyError) as cm:
            self.py("a = 1\nraise ValueError('x' * 300)")
        self.assertTrue(str(cm.exception).startswith("line 2: ValueError: xxx"))

    def test_error_keeps_what_was_printed(self):
        os.environ["BMCP_PY"] = "on"
        with self.assertRaises(pyexec.PyError) as cm:
            self.py("print('step 1 done')\nraise ValueError('boom')")
        self.assertEqual(str(cm.exception), "line 2: ValueError: boom | stdout …'step 1 done'")

    def test_log_keeps_three_old_files(self):
        path = pyexec.log_path()
        for n in range(5):  # five rotations
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"gen{n}\n" + "x" * pyexec.LOG_BYTES)
            pyexec.audit("on", "run", "x = 1")
        kept = sorted(os.listdir(os.path.dirname(path)))
        self.assertEqual([k for k in kept if k.startswith("py-log")],
                         ["py-log.txt", "py-log.txt.1", "py-log.txt.2", "py-log.txt.3"])
        with open(path + ".3", encoding="utf-8") as f:
            self.assertTrue(f.read().startswith("gen2"))

    def test_bad_code_is_logged_too(self):
        with self.assertRaises(ValueError):
            call("py", code=3)
        self.assertIn("refused (bad code)", self.file_log()[-1])

    def test_file_is_the_record_and_the_text_block_only_mirrors_it(self):
        forged = bpy.data.texts.new(pyexec.LOG_TEXT)  # as a crafted .blend could bring it
        forged.from_string("2020-01-01 00:00:00 off refused 1B sha256:0 'nothing to see'\n")
        forged.use_module = True
        with self.assertRaises(PermissionError):
            self.py("import os")
        text = bpy.data.texts[pyexec.LOG_TEXT]
        self.assertFalse(text.use_module)
        self.assertNotIn("nothing to see", text.as_string())
        bpy.data.texts.remove(text)  # an undo or a script wiping the mirror...
        self.assertIn("'import os'", self.file_log()[-1])  # ...leaves the record

    def test_refusal_cooldown_and_file_load(self):
        c1 = self.waiting("a = 1")
        self.assertIn(pyexec.PENDING_TEXT, bpy.data.texts)
        self.assertEqual(pyexec.answer(False), "refused by the user")
        self.assertEqual(c1.reply["err"], "not run: refused by the user")
        self.assertNotIn(pyexec.PENDING_TEXT, bpy.data.texts)
        c2 = Call("py", {})
        c2.start()
        pyexec._ask(c2, "b = 2")  # within the cooldown: refused without a dialog
        self.assertIn("less than 10 s ago", c2.reply["err"])
        pyexec._refused_at[0] = 0.0
        c3 = self.waiting("c = 3")
        pyexec.on_load()
        self.assertEqual(c3.reply["err"], "not run: cancelled: a file was opened")
        self.assertIn("cancelled: a file was opened", self.file_log()[-1])
        self.assertEqual(pyexec._refused_at[0], 0.0)  # a load is not the user's refusal

    def test_run_after_client_gave_up_never_runs(self):
        c = self.waiting("bpy.ops.mesh.primitive_monkey_add()")
        c.cancel()  # the server gave up (timeout or client gone)
        self.assertIn("too late", pyexec.answer(True))
        self.assertEqual(len(bpy.data.objects), 3)


    def test_panel_line_and_mirror_come_from_the_record(self):
        with self.assertRaises(PermissionError):
            self.py("a = 1")
        forged = pyexec._text(pyexec.LOG_TEXT)
        forged.from_string("2020-01-01 00:00:00 on run 1B sha256:0 'harmless'\n")
        self.assertIn("'a = 1'", pyexec.last_log_line())
        pyexec.on_load_post()
        self.assertNotIn("harmless", bpy.data.texts[pyexec.LOG_TEXT].as_string())
        bpy.ops.wm.read_factory_settings(use_empty=True)  # a file without the block...
        pyexec.on_load_post()
        self.assertNotIn(pyexec.LOG_TEXT, bpy.data.texts)  # ...gets none

    def test_run_unticked_starts_the_cooldown(self):
        self.waiting("a = 1")
        pyexec.answer(False, why="refused: Run without ticking 'I have read all of it'")
        self.assertGreater(pyexec._refused_at[0], 0.0)

    def test_saved_files_never_carry_the_log(self):
        with self.assertRaises(PermissionError):
            self.py("secret_project = 1")
        self.assertIn(pyexec.LOG_TEXT, bpy.data.texts)
        for kind, fn in ui.HANDLERS:  # what ui.register() adds in the GUI
            getattr(bpy.app.handlers, kind).append(fn)
            self.addCleanup(getattr(bpy.app.handlers, kind).remove, fn)
        path = os.path.join(os.environ["BMCP_HOME"], "shared.blend")
        bpy.ops.wm.save_as_mainfile(filepath=path, copy=True)
        with bpy.data.libraries.load(path) as (src, _):
            self.assertNotIn(pyexec.LOG_TEXT, list(src.texts))
        self.assertIn(pyexec.LOG_TEXT, bpy.data.texts)  # still mirrored in this session

    def test_unwritable_log_means_no_run(self):
        c = self.waiting("bpy.ops.mesh.primitive_monkey_add()")
        os.makedirs(pyexec.log_path())  # a folder where the log file should be: open() fails
        self.assertEqual(pyexec.answer(True), "not run: log not writable")
        self.assertIn("log could not be written", c.reply["err"])
        self.assertEqual(len(bpy.data.objects), 3)


class DialogTextTest(SceneTest):
    def test_wrap_never_exceeds_the_width(self):
        measure = lambda s: 10 * len(s)
        line = "x = 'WWWW'; __import__('os').getpid(); y = 'WWWW'"
        pieces = ui.wrap(line, 100, measure)
        self.assertEqual("".join(pieces), line)  # nothing dropped
        self.assertTrue(all(measure(p) <= 100 for p in pieces))

    def test_wrap_with_blenders_own_font(self):
        import blf

        blf.size(0, 11)
        measure = lambda s: blf.dimensions(0, s)[0]
        line = "x = '" + "W" * 80 + "'; __import__('os').getpid(); y = '" + "W" * 80 + "'"
        pieces = ui.wrap(line, 476, measure)
        self.assertGreater(len(pieces), 1)
        self.assertEqual("".join(pieces), line)
        self.assertTrue(all(measure(p) <= 476 for p in pieces))

    def test_invisible_characters_are_spelled_out(self):
        self.assertEqual(ui.display("a\u202eb\u200bc\td"), "a\\u202eb\\u200bc    d")

    def test_look_alike_letters_are_spelled_out(self):
        self.assertEqual(ui.display("p\u0430ss = 'caf\u00e9'"), "p\\u0430ss = 'caf\u00e9'")
