# SPDX-License-Identifier: GPL-3.0-or-later
"""S5: path confinement, without Blender."""

import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bmcp"))
import paths
from paths import PathError, confine


class ConfineTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = os.path.realpath(tmp.name)
        self.root = os.path.join(self.top, "root")
        self.outside = os.path.join(self.top, "outside")
        os.makedirs(os.path.join(self.root, "sub"))
        os.makedirs(self.outside)
        for d in (self.root, self.outside):
            with open(os.path.join(d, "a.glb"), "w") as f:
                f.write("x")

    def ok(self, raw, **kw):
        return confine(raw, [self.root], self.root, **kw)

    def bad(self, raw, **kw):
        with self.assertRaises(PathError, msg=raw):
            self.ok(raw, **kw)

    def test_inside_relative_and_absolute(self):
        self.assertEqual(self.ok("a.glb", must_exist=True), os.path.join(self.root, "a.glb"))
        self.assertEqual(self.ok(os.path.join(self.root, "sub", "b.png")),
                         os.path.join(self.root, "sub", "b.png"))

    def test_traversal_and_absolute_outside(self):
        self.bad("../outside/a.glb")
        self.bad("sub/../../outside/a.glb")
        self.bad(os.path.join(self.outside, "a.glb"))
        self.bad(self.top)

    def test_prefix_sibling_is_outside(self):
        sibling = self.root + "2"
        os.makedirs(sibling)
        self.bad(os.path.join(sibling, "x.png"))

    def test_unc_device_and_odd_forms(self):
        for raw in ["\\\\server\\share\\a.glb", "//server/share/a.glb", "\\\\?\\C:\\a.glb",
                    "\\\\.\\PhysicalDrive0", "", " ", "a\0b", "x" * 2000]:
            self.bad(raw)

    @unittest.skipUnless(os.name == "nt", "Windows path forms")
    def test_windows_forms(self):
        self.bad("C:a.glb")
        self.bad("/\\host\\share\\a.glb")
        self.bad("\\/host/share/a.glb")
        self.bad("a.glb:stream")
        self.bad("D:\\elsewhere\\a.glb" if not self.root.upper().startswith("D:") else "E:\\a")

    @unittest.skipUnless(os.name == "nt", "Windows path forms")
    def test_nt_namespace_forms_are_refused_before_any_lookup(self):
        # realpath() opens the path, which would contact a host: refused before it.
        with unittest.mock.patch("os.path.realpath", side_effect=AssertionError("looked up")):
            for raw in ["\\??\\UNC\\192.0.2.1\\s\\a.glb", "\\??\\C:\\a.glb", "/??/UNC/h/s/a.glb",
                        "a*.glb", "\\\\.\\UNC\\h\\s\\a.glb"]:
                self.bad(raw)

    def test_link_out_of_root_is_rejected(self):
        link = os.path.join(self.root, "link")
        if os.name == "nt":
            r = subprocess.run(["cmd", "/c", "mklink", "/J", link, self.outside],
                               capture_output=True, check=False)
            if r.returncode:
                self.skipTest("cannot create a junction")
        else:
            os.symlink(self.outside, link)
        self.bad("link/a.glb", must_exist=True)
        self.bad("link/new.png")

    def test_existence_folder_and_extension(self):
        self.bad("missing.glb", must_exist=True)
        self.bad("nofolder/x.png")
        self.bad("a.glb", must_exist=True, exts={".fbx"})
        self.assertTrue(self.ok("a.GLB", exts={".glb"}).lower().endswith("a.glb"))

    def test_roots_default_under_bmcp_home(self):
        old = os.environ.get("BMCP_HOME")
        os.environ["BMCP_HOME"] = self.top
        self.addCleanup(lambda: os.environ.__setitem__("BMCP_HOME", old) if old
                        else os.environ.pop("BMCP_HOME", None))
        os.environ.pop("BMCP_WORK", None)
        self.assertEqual(paths.temp_dir(), os.path.join(self.top, "tmp"))
        self.assertEqual(paths.work_dir(), os.path.join(self.top, "work"))


if __name__ == "__main__":
    unittest.main()
