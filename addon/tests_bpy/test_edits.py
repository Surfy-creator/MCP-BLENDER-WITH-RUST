# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from bmcp import fmt, ops
from helpers import SceneTest, batch, call
from mathutils import Vector

OPS = ["add", "mesh", "del", "dup", "rename", "xf", "parent", "coll", "sel", "mat", "mod",
       "tri", "hull", "normals", "apply", "uv"]
TYPES = ["cube", "plane", "grid", "circle", "cylinder", "cone", "uv_sphere", "ico_sphere",
         "monkey", "torus"]
TETRA = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]]


def world_verts(o):
    return [o.matrix_world @ v.co for v in o.data.vertices]


def uv_area(me):
    uvs = me.uv_layers.active.uv
    total = 0.0
    for p in me.polygons:
        pts = [uvs[i].vector for i in p.loop_indices]
        total += abs(sum(a.x * b.y - b.x * a.y for a, b in zip(pts, pts[1:] + pts[:1]))) / 2
    return total


def outward(o):
    """True when every face normal points away from the mesh centre."""
    me = o.data
    centre = sum((v.co for v in me.vertices), Vector()) / len(me.vertices)
    return all(p.normal.dot(p.center - centre) > 0 for p in me.polygons)


class EditsTest(SceneTest):
    def fails(self, *items, text=""):
        with self.assertRaises(Exception) as cm:
            batch(*items)
        self.assertIn(text, str(cm.exception))
        self.assertLessEqual(len(str(cm.exception).encode()), 200)
        return str(cm.exception)

    def objects(self):
        return sorted(o.name for o in bpy.data.objects)


class HelpTest(EditsTest):
    def test_ops_registered_with_compact_help(self):
        self.assertTrue(set(OPS) <= set(ops.EDITS))
        listing = call("help")
        sizes = {n: len(call("help", op=n).encode()) for n in OPS}
        print(f"\nhelp: {len(listing.encode())} B; largest op: {max(sizes.items(), key=lambda kv: kv[1])}")
        for n in OPS:
            self.assertIn(f"{n}: ", listing)
            self.assertLessEqual(len(call("help", op=n).splitlines()[0]), 80)


class AddTest(EditsTest):
    def test_every_primitive_fits_size(self):
        for kind in TYPES:
            name = batch(["add", {"type": kind, "size": 3}]).split(": ")[1]
            o = bpy.data.objects[name]
            self.assertEqual(o.type, "MESH", kind)
            self.assertAlmostEqual(max(o.dimensions), 3, places=4, msg=kind)
            self.assertTrue(o.data.uv_layers, kind)
            self.assertIn(o, bpy.context.collection.objects.values())

    def test_counts_and_transform(self):
        out = batch(
            ["add", {"type": "uv_sphere", "segments": 8, "rings": 4, "loc": [1, 2, 3],
                     "rot": [0, 0, 90], "scale": 2}],
            ["add", {"type": "torus", "name": "Ring", "segments": 6, "rings": 4}],
            ["add", {"type": "cube"}],
        )
        self.assertEqual(out.splitlines()[2], "2 add: Cube.001")
        sphere, ring = bpy.data.objects["UvSphere"], bpy.data.objects["Ring"]
        self.assertEqual(len(sphere.data.vertices), 8 * 3 + 2)
        self.assertEqual(tuple(sphere.location), (1, 2, 3))
        self.assertAlmostEqual(sphere.rotation_euler.z, 1.5708, places=4)
        self.assertEqual(tuple(sphere.scale), (2, 2, 2))
        self.assertEqual((len(ring.data.vertices), len(ring.data.polygons)), (24, 24))
        self.assertTrue(outward_torus(ring))

    def test_empty_camera_light(self):
        batch(
            ["add", {"type": "empty", "size": 4}],
            ["add", {"type": "camera", "name": "Cam", "lens": 85}],
            ["add", {"type": "light", "kind": "sun", "energy": 3, "color": [1, 0.5, 0]}],
        )
        self.assertEqual(bpy.data.objects["Empty"].empty_display_size, 2)
        self.assertEqual(bpy.data.objects["Cam"].data.lens, 85)
        light = bpy.data.objects["Light.001"].data
        self.assertEqual((light.type, light.energy), ("SUN", 3))
        self.assertEqual(tuple(light.color), (1, 0.5, 0))

    def test_bad_args_create_nothing(self):
        before = (self.objects(), len(bpy.data.meshes))
        self.fails(["add", {"type": "teapot"}], text="unknown type")
        self.fails(["add", {"type": "ico_sphere", "segments": 9}], text="segments must be in 1..6")
        self.fails(["add", {"type": "cube", "size": -1}], text="size must be > 0")
        self.fails(["add", {"type": "cube", "loc": [1, 2]}], text="loc must be")
        self.fails(["add", {"type": "light", "kind": "LASER"}], text="kind must be")
        self.assertEqual((self.objects(), len(bpy.data.meshes)), before)


def outward_torus(o):
    """Torus faces point away from the tube's centre line."""
    for p in o.data.polygons:
        c = p.center
        ring = Vector((c.x, c.y, 0)).normalized() * 0.8 * max(o.dimensions) / 2
        if p.normal.dot(c - ring) <= 0:
            return False
    return True


class MeshTest(EditsTest):
    def test_from_arrays(self):
        out = batch(["mesh", {"name": "Tet", "verts": TETRA,
                              "faces": [[0, 2, 1], [0, 1, 3], [1, 2, 3], [0, 3, 2]]}])
        self.assertEqual(out, "0 mesh: Tet 4v 4f")
        self.assertTrue(outward(bpy.data.objects["Tet"]))

    def test_loose_edges_only(self):
        batch(["mesh", {"verts": TETRA[:2], "edges": [[0, 1]]}])
        me = bpy.data.objects["Mesh"].data
        self.assertEqual((len(me.vertices), len(me.edges), len(me.polygons)), (2, 1, 0))

    def test_rejects_bad_input(self):
        before = self.objects()
        self.fails(["mesh", {"verts": TETRA, "faces": [[0, 1, 4]]}], text="faces[0] must be")
        self.fails(["mesh", {"verts": TETRA, "faces": [[0, 1]]}], text="faces[0]")
        self.fails(["mesh", {"verts": [[0, 0]]}], text="verts[0] must be")
        self.fails(["mesh", {"verts": [[0, 0, 0]] * 200_001}], text="at most 200000")
        self.fails(["mesh", {"verts": TETRA, "edges": [[0, True]]}], text="edges[0]")
        self.assertEqual(self.objects(), before)


class LifecycleTest(EditsTest):
    def test_del(self):
        self.assertEqual(batch(["del", {"name": ["Cube", "Light"]}]), "0 del: 2 deleted")
        self.assertEqual(self.objects(), ["Camera"])
        self.fails(["del", {"name": ["Camera", "Nope"]}], text="no object 'Nope'")
        self.assertEqual(self.objects(), ["Camera"])

    def test_dup_copies_or_links_data(self):
        out = batch(["dup", {"name": "Cube", "as": "Copy"}], ["dup", {"name": "Cube", "linked": True}])
        self.assertEqual(out, "0 dup: Copy\n1 dup: Cube.001")
        cube, copy, inst = (bpy.data.objects[n] for n in ("Cube", "Copy", "Cube.001"))
        self.assertIsNot(copy.data, cube.data)
        self.assertIs(inst.data, cube.data)
        self.assertEqual(copy.users_collection, cube.users_collection)

    def test_rename(self):
        self.assertEqual(batch(["rename", {"name": "Cube", "to": "Box"}]), "0 rename: Box")
        self.fails(["rename", {"name": "Box"}], text="missing arg 'to'")


class TransformTest(EditsTest):
    def test_set_then_delta(self):
        batch(["xf", {"name": "Cube", "loc": [1, 2, 3], "rot": [90, 0, 0], "scale": 2}],
              ["xf", {"name": "Cube", "loc": [1, 0, 0], "rot": [0, 0, 45], "scale": [1, 2, 1],
                      "delta": True}])
        cube = bpy.data.objects["Cube"]
        self.assertEqual(tuple(cube.location), (2, 2, 3))
        self.assertAlmostEqual(cube.rotation_euler.x, 1.5708, places=4)
        self.assertAlmostEqual(cube.rotation_euler.z, 0.7854, places=4)
        self.assertEqual(tuple(cube.scale), (2, 4, 2))

    def test_quaternion_object_gets_euler(self):
        bpy.data.objects["Cube"].rotation_mode = "QUATERNION"
        batch(["xf", {"name": "Cube", "rot": [0, 0, 30]}])
        cube = bpy.data.objects["Cube"]
        self.assertEqual(cube.rotation_mode, "XYZ")
        self.assertAlmostEqual(cube.rotation_euler.z, 0.5236, places=4)

    def test_bad_args(self):
        self.fails(["xf", {"name": "Cube"}], text="give loc, rot or scale")
        self.fails(["xf", {"name": "Cube", "rot": "x"}], text="rot must be")

    def test_parent_keeps_world_mid_batch(self):
        batch(["add", {"type": "empty", "name": "Root", "loc": [5, 0, 0], "scale": 2}],
              ["xf", {"name": "Cube", "loc": [1, 1, 1]}],
              ["parent", {"name": "Cube", "to": "Root"}])
        cube, root = bpy.data.objects["Cube"], bpy.data.objects["Root"]
        self.assertIs(cube.parent, root)
        bpy.context.view_layer.update()
        self.assertEqual(cube.matrix_world.translation.to_tuple(4), (1, 1, 1))
        self.assertEqual(cube.location.to_tuple(4), (1, 1, 1))  # values kept, like Ctrl+P
        batch(["xf", {"name": "Root", "loc": [6, 0, 0]}])
        bpy.context.view_layer.update()
        self.assertEqual(cube.matrix_world.translation.to_tuple(4), (2, 1, 1))  # 6 + 2 * (1 - 5) / 2
        batch(["parent", {"name": "Cube", "to": None}])
        self.assertIsNone(cube.parent)
        self.assertEqual(cube.location.to_tuple(4), (2, 1, 1))

    def test_parent_keeps_rotated_child_under_skewing_parent(self):
        batch(["add", {"type": "empty", "name": "Root", "rot": [0, 30, 10], "scale": [1, 3, 0.5]}],
              ["xf", {"name": "Cube", "loc": [1, 2, 3], "rot": [45, 0, 20]}])
        bpy.context.view_layer.update()
        cube = bpy.data.objects["Cube"]
        before = cube.matrix_world.copy()
        batch(["parent", {"name": "Cube", "to": "Root"}], ["parent", {"name": "Cube", "to": "Root"}])
        bpy.context.view_layer.update()
        self.assertLess(sum(abs(x) for r in cube.matrix_world - before for x in r), 1e-4)

    def test_parent_without_keep_and_loops(self):
        batch(["add", {"type": "empty", "name": "Root", "loc": [5, 0, 0]}],
              ["parent", {"name": "Cube", "to": "Root", "keep": False}])
        bpy.context.view_layer.update()
        self.assertEqual(bpy.data.objects["Cube"].matrix_world.translation.to_tuple(4), (5, 0, 0))
        self.fails(["parent", {"name": "Root", "to": "Cube"}], text="would loop")
        self.fails(["parent", {"name": "Cube"}], text="missing arg 'to'")
        self.assertIsNone(bpy.data.objects["Root"].parent)

    def test_coll_moves_or_links(self):
        batch(["coll", {"name": "Cube", "to": "Props"}],
              ["coll", {"name": "Light", "to": "Props", "move": False}])
        props = bpy.data.collections["Props"]
        self.assertIn(props, bpy.context.scene.collection.children_recursive)
        self.assertEqual([c.name for c in bpy.data.objects["Cube"].users_collection], ["Props"])
        self.assertEqual(len(bpy.data.objects["Light"].users_collection), 2)
        self.fails(["coll", {"name": "Cube"}], text="missing arg 'to'")

    def test_coll_bad_move_creates_nothing(self):
        before = len(bpy.data.collections)
        self.fails(["coll", {"name": "Cube", "to": "New", "move": "yes"}], text="move must be")
        self.assertEqual(len(bpy.data.collections), before)

    def test_dup_bad_args(self):
        before = self.objects()
        self.fails(["dup", {"name": "Nope"}], text="Nope")
        self.fails(["dup", {"name": "Cube", "as": 3}], text="as must be")
        self.assertEqual(self.objects(), before)

    def test_sel(self):
        batch(["sel", {"names": ["Cube", "Light"], "active": "Light"}])
        layer = bpy.context.view_layer
        self.assertEqual(sorted(o.name for o in layer.objects if o.select_get()), ["Cube", "Light"])
        self.assertEqual(layer.objects.active.name, "Light")
        batch(["sel", {"names": "Camera", "only": False}])
        self.assertEqual(len([o for o in layer.objects if o.select_get()]), 3)
        self.fails(["sel", {"names": 3}], text="names must be")


class MaterialTest(EditsTest):
    def test_create_assign_and_reuse(self):
        batch(["mat", {"name": "Red", "color": [1, 0, 0], "metal": 1, "rough": 0.2, "on": "Cube"}],
              ["add", {"type": "plane"}],
              ["mat", {"name": "Red", "rough": 0.5, "on": ["Plane"]}],
              ["mat", {"name": "Blue", "color": [0, 0, 1, 0.5], "on": "Cube", "slot": 1}])
        cube = bpy.data.objects["Cube"]
        red = bpy.data.materials["Red"]
        self.assertEqual([s.material.name for s in cube.material_slots], ["Red", "Blue"])
        self.assertIs(bpy.data.objects["Plane"].material_slots[0].material, red)
        bsdf = next(n for n in red.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        self.assertEqual(tuple(bsdf.inputs["Base Color"].default_value), (1, 0, 0, 1))
        self.assertEqual(bsdf.inputs["Metallic"].default_value, 1)
        self.assertAlmostEqual(bsdf.inputs["Roughness"].default_value, 0.5)
        self.assertAlmostEqual(red.diffuse_color[0], 1)
        self.assertEqual(len([m for m in bpy.data.materials if m.name.startswith("Red")]), 1)

    def test_replaces_slot_zero(self):
        batch(["mat", {"name": "A", "on": "Cube"}], ["mat", {"name": "B", "on": "Cube"}])
        self.assertEqual([s.material.name for s in bpy.data.objects["Cube"].material_slots], ["B"])

    def test_bad_args(self):
        self.fails(["mat", {"name": "X", "on": "Camera"}], text="takes no material")
        self.fails(["mat", {"name": "X", "color": [2, 0, 0]}], text="color must be")
        self.fails(["mat", {"name": "X", "on": "Cube", "slot": 5}], text="slot must be in 0..1")
        self.fails(["mat", {"name": "X", "rough": 3}], text="rough must be in 0-1")
        self.assertNotIn("X", bpy.data.materials)


class ModifierTest(EditsTest):
    def test_add_set_apply(self):
        out = batch(["mod", {"on": "Cube", "type": "bevel", "set": {"width": 0.1, "segments": 2}}],
                    ["mod", {"on": "Cube", "name": "Bevel", "set": {"affect": "EDGES"}}],
                    ["mod", {"on": "Cube", "name": "Bevel", "apply": True}])
        self.assertEqual(out.splitlines()[0], "0 mod: Bevel")
        cube = bpy.data.objects["Cube"]
        self.assertEqual(len(cube.modifiers), 0)
        self.assertGreater(len(cube.data.vertices), 8)
        self.assertIn(f"Bevel applied, {len(cube.data.vertices)}v", out)

    def test_object_pointers(self):
        batch(["add", {"type": "cube", "name": "Cutter", "size": 1}],
              ["mod", {"on": "Cube", "type": "BOOLEAN", "set": {"object": "Cutter"}}],
              ["mod", {"on": "Cube", "type": "MIRROR", "set": {"mirror_object": "Cutter",
                                                               "use_axis": [True, True, False]}}],
              ["mod", {"on": "Cube", "type": "ARRAY", "set": {"offset_object": "Cutter",
                                                              "relative_offset_displace": [2, 0, 0]}}])
        mods = bpy.data.objects["Cube"].modifiers
        cutter = bpy.data.objects["Cutter"]
        self.assertIs(mods["Boolean"].object, cutter)
        self.assertIs(mods["Mirror"].mirror_object, cutter)
        self.assertEqual(tuple(mods["Mirror"].use_axis), (True, True, False))
        self.assertEqual(tuple(mods["Array"].relative_offset_displace), (2, 0, 0))

    def test_apply_refuses_shared_mesh(self):
        self.fails(["dup", {"name": "Cube", "linked": True}],
                   ["mod", {"on": "Cube", "type": "BEVEL", "apply": True}], text="shares its mesh")
        self.assertEqual(len(bpy.data.objects["Cube"].modifiers), 0)

    def test_failed_apply_leaves_modifiers_as_they_were(self):
        cube = bpy.data.objects["Cube"]
        self.fails(["mod", {"on": "Cube", "type": "BOOLEAN", "apply": True}])
        self.assertEqual(len(cube.modifiers), 0)
        batch(["mod", {"on": "Cube", "type": "BOOLEAN", "set": {"solver": "EXACT"}}])
        self.fails(["mod", {"on": "Cube", "name": "Boolean", "set": {"solver": "FLOAT"}, "apply": True}])
        self.assertEqual(cube.modifiers["Boolean"].solver, "EXACT")
        self.fails(["mod", {"on": "Cube", "type": "SUBSURF", "set": {"levels": 11}}], text="at most 6")

    def test_bad_args_leave_no_modifier(self):
        cube = bpy.data.objects["Cube"]
        self.fails(["mod", {"on": "Cube", "type": "BEVEL", "set": {"widht": 1}}],
                   text="did you mean 'width'")
        self.fails(["mod", {"on": "Cube", "type": "BEVEL", "set": {"segments": 1.5}}],
                   text="segments must be int")
        self.fails(["mod", {"on": "Cube", "type": "BEVEL", "set": {"affect": "X"}}],
                   text="affect must be")
        self.fails(["mod", {"on": "Cube", "type": "SUBSURF", "set": {"levels": True}}],
                   text="levels must be int")
        self.fails(["mod", {"on": "Cube", "type": "NODES", "set": {"node_group": "G"}}],
                   text="only object props")
        self.fails(["mod", {"on": "Cube", "type": "MIRROR", "set": {"use_axis": [True]}}],
                   text="list of 3 bool")
        self.fails(["mod", {"on": "Cube", "type": "WOBBLE"}], text="unknown modifier type")
        self.fails(["mod", {"on": "Cube", "name": "Nope"}], text="give type")
        self.assertEqual(len(cube.modifiers), 0)


class MeshOpsTest(EditsTest):
    def test_tri(self):
        self.assertEqual(batch(["tri", {"on": "Cube"}]), "0 tri: 8v 12f")
        self.fails(["tri", {"on": "Camera"}], text="is CAMERA, not a mesh")

    def test_hull_drops_interior(self):
        batch(["mesh", {"name": "Pts", "verts": [*TETRA, [0.1, 0.1, 0.1]]}])
        self.assertEqual(batch(["hull", {"on": "Pts"}]), "0 hull: 4v 4f")
        self.assertTrue(outward(bpy.data.objects["Pts"]))
        self.assertEqual(batch(["add", {"type": "plane"}], ["hull", {"on": "Plane"}]),
                         "0 add: Plane\n1 hull: 4v 2f")  # a flat set gives a flat hull
        self.fails(["mesh", {"name": "Line", "verts": TETRA[:2]}], ["hull", {"on": "Line"}],
                   text="no hull")
        self.assertEqual(len(bpy.data.objects["Line"].data.vertices), 2)

    def test_normals(self):
        cube = bpy.data.objects["Cube"]
        cube.data.polygons[0].flip()
        self.assertFalse(outward(cube))
        batch(["normals", {"on": "Cube"}])
        self.assertTrue(outward(cube))
        batch(["normals", {"on": "Cube", "inside": True}])
        self.assertTrue(all(p.normal.dot(p.center) < 0 for p in cube.data.polygons))
        self.fails(["normals", {"on": "Light"}], text="not a mesh")
        self.fails(["normals", {"on": "Cube", "inside": "yes"}], text="inside must be")

    def test_apply_keeps_world_geometry_and_children(self):
        batch(["add", {"type": "empty", "name": "Kid", "loc": [3, 0, 0]}],
              ["parent", {"name": "Kid", "to": "Cube"}],
              ["xf", {"name": "Cube", "loc": [1, 2, 3], "rot": [30, 0, 45], "scale": [1, 2, -3]}])
        cube, kid = bpy.data.objects["Cube"], bpy.data.objects["Kid"]
        bpy.context.view_layer.update()
        before, kid_before = world_verts(cube), kid.matrix_world.copy()
        for parts in ({"scale": True, "rot": False}, {}, {"loc": True}):
            batch(["apply", {"on": "Cube", **parts}])
            bpy.context.view_layer.update()
            for a, b in zip(before, world_verts(cube)):
                self.assertLess((a - b).length, 1e-4)
            self.assertLess(sum(abs(x) for r in kid.matrix_world - kid_before for x in r), 1e-4)
        self.assertEqual(tuple(cube.scale), (1, 1, 1))
        self.assertEqual(tuple(cube.location), (0, 0, 0))
        self.assertTrue(outward(cube))

    def test_apply_refuses_shared_mesh(self):
        self.fails(["dup", {"name": "Cube", "linked": True}], ["apply", {"on": "Cube"}],
                   text="shares its mesh")


TETRA_FACES = [[0, 2, 1], [0, 1, 3], [1, 2, 3], [0, 3, 2]]
STRIP = {"verts": [[0, 0, 0], [1, 0, 0], [2, 0, 1], [0, 1, 0], [1, 1, 0], [2, 1, 1]],
         "faces": [[0, 1, 4, 3], [1, 2, 5, 4]]}


class UvTest(EditsTest):
    def test_methods_on_mesh_without_uvs(self):
        cases = {"smart": {"verts": TETRA, "faces": TETRA_FACES},
                 "cube": {"verts": TETRA, "faces": TETRA_FACES}, "unwrap": STRIP}
        for method, arrays in cases.items():
            out = batch(["mesh", {"name": method, **arrays}],
                        ["uv", {"on": method, "method": method, "pack": True, "avg": True}])
            me = bpy.data.objects[method].data
            self.assertEqual(len(me.uv_layers), 1, method)
            self.assertGreater(uv_area(me), 0.01, method)
            self.assertIn(f"1 uv: area {fmt.num(uv_area(me))}", out)
            coords = [c for d in me.uv_layers.active.uv for c in d.vector]
            self.assertTrue(all(-1e-4 <= c <= 1.0001 for c in coords), method)
        self.assertEqual(bpy.context.view_layer.objects.active.name, "Cube")

    def test_projection_replaces_old_uvs(self):
        old = uv_area(bpy.data.objects["Cube"].data)
        batch(["uv", {"on": "Cube", "method": "cube", "pack": True, "margin": 0.1}])
        self.assertNotAlmostEqual(uv_area(bpy.data.objects["Cube"].data), old, places=3)

    def test_failed_unwrap_is_an_error(self):
        self.fails(["mesh", {"name": "Tet", "verts": TETRA, "faces": TETRA_FACES}],
                   ["uv", {"on": "Tet", "method": "unwrap"}], text="needs seams")

    def test_failed_unwrap_keeps_the_users_uvs(self):
        me = bpy.data.objects["Cube"].data
        old = uv_area(me)
        self.fails(["uv", {"on": "Cube", "method": "unwrap"}], text="needs seams")
        self.assertAlmostEqual(uv_area(me), old, places=6)
        self.assertEqual(len(me.uv_layers), 1)

    def test_bad_args(self):
        self.fails(["uv", {"on": "Cube", "method": "sphere"}], text="method must be")
        self.fails(["uv", {"on": "Light"}], text="not a mesh")
        bpy.data.objects["Cube"].hide_set(True)
        self.fails(["uv", {"on": "Cube"}], text="must be visible")


class EditModeTest(EditsTest):
    """The user may be in Edit Mode in the GUI: ops write through it and restore it."""

    def enter_edit(self, name):
        o = bpy.data.objects[name]
        layer = bpy.context.view_layer
        for x in layer.objects:
            x.select_set(x == o)
        layer.objects.active = o
        with bpy.context.temp_override(active_object=o, object=o):
            bpy.ops.object.mode_set(mode="EDIT")

    def test_mesh_ops_restore_edit_mode(self):
        self.enter_edit("Cube")
        out = batch(["tri", {"on": "Cube"}],
                    ["add", {"type": "plane"}],
                    ["uv", {"on": "Plane", "method": "unwrap"}],
                    ["mod", {"on": "Cube", "type": "BEVEL", "apply": True}])
        cube = bpy.data.objects["Cube"]
        self.assertEqual(cube.mode, "EDIT")
        self.assertEqual(bpy.context.view_layer.objects.active, cube)
        with bpy.context.temp_override(active_object=cube, object=cube):
            bpy.ops.object.mode_set(mode="OBJECT")
        self.assertIn(f"{len(cube.data.vertices)}v", out.splitlines()[-1])
        self.assertGreater(len(cube.data.polygons), 12)
        self.assertEqual(bpy.data.objects["Plane"].mode, "OBJECT")

    def test_sel_new_active_leaves_edit_mode(self):
        self.enter_edit("Cube")
        batch(["sel", {"names": ["Light"], "active": "Light"}], ["tri", {"on": "Cube"}])
        self.assertEqual(bpy.data.objects["Cube"].mode, "OBJECT")
        self.assertEqual(len(bpy.data.objects["Cube"].data.polygons), 12)

    def test_operator_wrapper_names_the_op(self):
        self.assertEqual(bpy.ops.object.mode_set.idname_py(), "object.mode_set")

    def test_delete_object_in_edit_mode(self):
        self.enter_edit("Cube")
        batch(["del", {"name": "Cube"}])
        self.assertEqual(self.objects(), ["Camera", "Light"])
