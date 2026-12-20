# SPDX-License-Identifier: GPL-3.0-or-later
"""Runs the add-on tests that need bpy, inside Blender:
blender -b --factory-startup --python-exit-code 1 --python addon/tests_bpy/run.py [-- pattern]
(tests/blender.rs runs it in the gate). Each test module gets a factory scene per test."""

import os
import sys
import unittest

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(here))  # the add-on's parent folder

argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
pattern = argv[0] if argv else "test_*.py"
suite = unittest.defaultTestLoader.discover(here, pattern=pattern, top_level_dir=here)
result = unittest.TextTestRunner(verbosity=1).run(suite)
sys.exit(0 if result.wasSuccessful() else 1)
