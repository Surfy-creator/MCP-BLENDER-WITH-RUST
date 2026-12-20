# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared by the bpy tests: a fresh factory scene per test and direct calls to the ops."""

import unittest

import bpy
from bmcp import ops


class _Server:
    executed = 0


SERVER = _Server()


def call(tool_op, **args):
    """A tool op as the bridge would run it (`batch`, `scene`, `help`, ...)."""
    return ops.run(tool_op, args, SERVER)


def batch(*items):
    return call("batch", ops=[list(i) for i in items])


class SceneTest(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=False)
