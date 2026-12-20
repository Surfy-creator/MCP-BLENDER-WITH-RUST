# SPDX-License-Identifier: GPL-3.0-or-later
"""prop: type checks and the guard (no way around py or path confinement)."""

import bpy
from bmcp.server import BatchError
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
        bpy.data.objects["Cube"].data.materials[0] = mat  # slot 0: the paths below resolve
        fc = bpy.data.objects["Cube"].driver_add("location", 0)
        fc.driver.type = "SCRIPTED"
        expression = fc.driver.expression
        cases = [
            ("@render", "filepath"),
            ("Cube", "data.materials[0].node_tree.nodes[\"Image Texture\"].image.filepath"),
            ("Cube", "data.materials[0].node_tree.nodes[\"Image Texture\"].image.filepath_raw"),
            ("Cube", "animation_data.drivers[0].driver.expression"),
            ("Cube", "parent"),
            ("Cube", "data"),
            ("Cube", "modifiers"),
            ("Cube", "name_full"),
        ]
        for on, path in cases:
            # Refused by the guard, not because the path failed to resolve.
            self.assertNotIn("cannot resolve", self.refused(on, path), path)
        self.assertEqual(img.filepath, "")
        self.assertEqual(fc.driver.expression, expression)
        # Not over-blocked: harmless properties under an image node, a "dir"-like float.
        prop("Cube", "data.materials[0].node_tree.nodes[\"Image Texture\"].interpolation", "Closest")
        prop("@scene", "cycles.sample_clamp_direct", 2.0)

    def test_mod_set_has_the_same_guard(self):
        for kind, key, value in [("MESH_CACHE", "filepath", "C:/x.pc2"), ("OCEAN", "filepath", "C:/x"),
                                 ("NODES", "node_group", "x")]:
            with self.assertRaises(BatchError, msg=kind):
                batch(["mod", {"on": "Cube", "type": kind, "set": {key: value}}])
        self.assertEqual(len(bpy.data.objects["Cube"].modifiers), 0)

    def test_text_through_pointers_names_and_osl_are_refused(self):
        text = bpy.data.texts.new("s")
        text.write("print(1)")
        mat = bpy.data.objects["Cube"].data.materials[0]
        mat.use_nodes = True
        node = mat.node_tree.nodes.new("ShaderNodeScript")
        node.mode, node.script = "INTERNAL", text
        self.refused("Cube", 'active_material.node_tree.nodes["Script"].script.lines[0].body', "x")
        self.assertEqual(text.lines[0].body, "print(1)")
        self.refused("Cube", "name", "x")
        self.refused("Cube", "active_material.name", "x")
        if hasattr(bpy.context.scene, "cycles"):
            self.refused("@scene", "cycles.shading_system", True)

    def test_modifier_limits_hold_for_prop_and_mod(self):
        batch(["mod", {"on": "Cube", "type": "SUBSURF", "name": "Sub"}])
        self.assertIn("at most 6", self.refused("Cube", 'modifiers["Sub"].levels', 11))
        prop("Cube", 'modifiers["Sub"].levels', 3)
        with self.assertRaises(BatchError) as cm:
            batch(["mod", {"on": "Cube", "type": "REMESH", "set": {"octree_depth": 24}}])
        self.assertIn("at most 10", str(cm.exception))
        batch(["mod", {"on": "Cube", "type": "REMESH", "name": "R"}])
        self.assertIn("at least", self.refused("Cube", 'modifiers["R"].voxel_size', 0.0001))
        prop("Cube", 'modifiers["R"].voxel_size', 0.05)
        bpy.data.objects["Cube"].scale = (0.001,) * 3  # the remesh works in local space
        prop("Cube", 'modifiers["R"].voxel_size', 0.05)
        batch(["mod", {"on": "Cube", "type": "OCEAN", "name": "O"}])
        self.assertIn("at most 16", self.refused("Cube", 'modifiers["O"].resolution', 1024))
        self.assertIn("at most", self.refused("@scene", "eevee.taa_render_samples", 16_777_216))
        if hasattr(bpy.context.scene, "cycles"):
            self.assertIn("at most", self.refused("@scene", "cycles.samples", 16_777_216))
        self.assertIn("OSL", self.refused("@scene", "cycles.shading_system", True)
                      if hasattr(bpy.context.scene, "cycles") else "OSL")

    def test_bad_paths(self):
        for path in ["", "x" * 300, "location.", "nothing.at_all", "location[0]"]:
            self.refused("Cube", path, 1)
        self.refused("NoSuchObject", "location", [0, 0, 0])
