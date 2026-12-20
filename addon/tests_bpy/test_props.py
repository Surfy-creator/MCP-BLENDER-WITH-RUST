# SPDX-License-Identifier: GPL-3.0-or-later
"""prop: type checks and the guard (no way around py or path confinement)."""

import bpy
from helpers import SceneTest, batch


def prop(on, path, value):
    return batch(["prop", {"on": on, "path": path, "value": value}])


class PropTest(SceneTest):
    def refused(self, on, path, value="x"):
        with self.assertRaises(Exception, msg=path) as cm:
            prop(on, path, value)
        return str(cm.exception)

    def test_sets_typed_values(self):
        self.assertEqual(prop("Cube", "location", [1, 2, 3]), "0 prop: location=1,2,3")
        self.assertEqual(tuple(bpy.data.objects["Cube"].location), (1.0, 2.0, 3.0))
        prop("Light", "data.energy", 500)
        self.assertEqual(bpy.data.objects["Light"].data.energy, 500)
        prop("@render", "resolution_x", 640)
        self.assertEqual(bpy.context.scene.render.resolution_x, 640)
        prop("@render", "engine", "BLENDER_WORKBENCH")
        prop("Cube", "hide_render", True)
        self.assertTrue(bpy.data.objects["Cube"].hide_render)

    def test_type_and_range_errors(self):
        for path, value in [("location", [1, 2]), ("location", "x"), ("hide_render", 1),
                            ("data.energy", True)]:
            on = "Light" if path.startswith("data") else "Cube"
            self.refused(on, path, value)
        self.refused("@render", "resolution_x", 1.5)
        self.refused("@render", "resolution_x", -4)
        self.refused("@render", "engine", "NOPE")

    def test_files_drivers_scripts_and_pointers_are_refused(self):
        bpy.data.texts.new("t")
        img = bpy.data.images.new("img", 4, 4)
        mat = bpy.data.materials.new("m")
        mat.use_nodes = True
        node = mat.node_tree.nodes.new("ShaderNodeTexImage")
        node.image = img
        bpy.data.objects["Cube"].data.materials.append(mat)
        fc = bpy.data.objects["Cube"].driver_add("location", 0)
        fc.driver.type = "SCRIPTED"
        expression = fc.driver.expression
        cases = [
            ("@render", "filepath"),
            ("Cube", "data.materials[0].node_tree.nodes[\"Image Texture\"].image.filepath"),
            ("Cube", "data.materials[0].node_tree.nodes[\"Image Texture\"].image.filepath_raw"),
            ("Cube", "animation_data.drivers[0].driver.expression"),
            ("Cube", "data.materials[0].node_tree.nodes[\"Image Texture\"].image.source"),
            ("Cube", "parent"),
            ("Cube", "data"),
            ("Cube", "modifiers"),
            ("Cube", "name_full"),
        ]
        for on, path in cases:
            self.refused(on, path)
        self.assertEqual(img.filepath, "")
        self.assertEqual(fc.driver.expression, expression)

    def test_bad_paths(self):
        for path in ["", "x" * 300, "location.", "nothing.at_all", "location[0]"]:
            self.refused("Cube", path, 1)
        self.refused("NoSuchObject", "location", [0, 0, 0])
