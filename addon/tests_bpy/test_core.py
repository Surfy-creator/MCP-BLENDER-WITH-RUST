# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from bmcp import fmt
from helpers import SceneTest, batch, call


class CoreTest(SceneTest):
    def test_factory_scene_is_fresh(self):
        self.assertEqual(sorted(o.name for o in bpy.data.objects), ["Camera", "Cube", "Light"])

    def test_failed_batch_is_one_line(self):
        with self.assertRaises(Exception) as cm:
            batch(["nope", {}])
        self.assertIn("op 0", str(cm.exception))

    def test_help_rejects_non_string_op(self):
        with self.assertRaises(ValueError):
            call("help", op=["x"])

    def test_encoder(self):
        self.assertEqual(fmt.num(-0.0001), "0")
        self.assertEqual(fmt.vec((1.0, 2.5, -3.14159)), "1,2.5,-3.142")
        text = fmt.table(["a"], [[i] for i in range(5)], limit=2)
        self.assertEqual(text.splitlines()[-1], "… 3 more; narrow with filter or raise limit")
