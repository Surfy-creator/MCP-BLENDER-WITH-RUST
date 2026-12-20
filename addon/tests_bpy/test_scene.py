# SPDX-License-Identifier: GPL-3.0-or-later
import math
import re

import bpy
from bmcp import scene
from bmcp.server import short_error
from helpers import SceneTest, call
from mathutils import Euler

ALL = "type,loc,rot,scale,dims,bounds,verts,tris,mats,mods,parent,coll,hide"


def rev_of(text):
    return int(re.match(r"rev (\d+) · ", text).group(1))


def row(text, name):
    """{column: cell} of the row of `name` in a scene table."""
    lines = text.splitlines()
    header = lines[1].split("\t")
    cells = next(ln.split("\t") for ln in lines[2:] if ln.split("\t")[0] == name)
    return dict(zip(header, cells))


def names(text):
    return [ln.split("\t")[0] for ln in text.splitlines()[2:]]


class SummaryTest(SceneTest):
    def test_default_summary_within_t3(self):
        out = call("scene")
        lines = out.splitlines()
        self.assertRegex(lines[0], r"^rev \d+ · unsaved · 3 objects$")
        self.assertEqual(
            lines[1:],
            [
                "name\ttype\tloc",
                "Camera\tCAMERA\t7.359,-6.926,4.958",
                "Cube\tMESH\t0,0,0",
                "Light\tLIGHT\t4.076,1.005,5.904",
            ],
        )
        size = len(out.encode())
        print(f"\nT3 scene summary: {size} bytes")
        self.assertLessEqual(size, 300)

    def test_every_field_of_the_cube(self):
        cube = row(call("scene", fields=ALL), "Cube")
        expected = {
            "type": "MESH", "loc": "0,0,0", "rot": "0,0,0", "scale": "1,1,1",
            "dims": "2,2,2", "bounds": "-1,-1,-1;1,1,1", "verts": "8", "tris": "12",
            "mats": "Material", "mods": "-", "parent": "-", "coll": "Collection", "hide": "-",
        }
        self.assertEqual(cube, {"name": "Cube", **expected})

    def test_fields_of_a_camera(self):
        cam = row(call("scene", fields="rot,dims,bounds,verts,tris,mats"), "Camera")
        expected = {"rot": "63.559,0,46.692", "dims": "-", "bounds": "-", "verts": "-",
                    "tris": "-", "mats": "-"}
        self.assertEqual(cam, {"name": "Camera", **expected})

    def test_name_is_first_and_fields_are_not_repeated(self):
        out = call("scene", fields="DIMS, name,dims")
        self.assertEqual(out.splitlines()[1], "name\tdims")

    def test_mods_parent_hide(self):
        cube, light = bpy.data.objects["Cube"], bpy.data.objects["Light"]
        cube.modifiers.new("Bev", "BEVEL")
        cube.modifiers.new("Arr", "ARRAY")
        light.parent = cube
        cube.hide_set(True)
        out = call("scene", fields="mods,parent,hide")
        self.assertEqual(row(out, "Cube")["mods"], "Bev|Arr")
        self.assertEqual(row(out, "Cube")["hide"], "h")
        self.assertEqual(row(out, "Light")["parent"], "Cube")

    def test_rot_and_bounds_follow_the_transform(self):
        cube = bpy.data.objects["Cube"]
        cube.rotation_mode = "QUATERNION"
        cube.rotation_quaternion = Euler((0, 0, math.pi / 2)).to_quaternion()
        cube.scale = (-1, 1, 1)  # mirrored: rot still read from the quaternion
        cube.location = (1, 2, 3)  # no view_layer.update(): scene does it
        cells = row(call("scene", fields="rot,bounds"), "Cube")
        self.assertEqual(cells["rot"], "0,0,90")
        self.assertEqual(cells["bounds"], "0,1,2;2,3,4")

    def test_rot_of_other_rotation_modes(self):
        cube = bpy.data.objects["Cube"]
        cube.rotation_mode = "AXIS_ANGLE"
        cube.rotation_axis_angle = (math.pi / 2, 1, 0, 0)
        self.assertEqual(row(call("scene", fields="rot"), "Cube")["rot"], "90,0,0")
        cube.rotation_mode = "ZYX"
        cube.rotation_euler = (0, 0, math.pi / 4)
        self.assertEqual(row(call("scene", fields="rot"), "Cube")["rot"], "0,0,45")

    def test_filter_by_type_and_glob(self):
        out = call("scene", filter="mesh")
        self.assertIn("· 1 objects", out.splitlines()[0])
        self.assertEqual(names(out), ["Cube"])
        self.assertEqual(names(call("scene", filter="C*")), ["Camera", "Cube"])
        self.assertEqual(len(call("scene", filter="c*").splitlines()), 1)  # case-sensitive

    def test_limit_adds_a_truncation_line(self):
        lines = call("scene", limit=1).splitlines()
        self.assertEqual(lines[2], "Camera\tCAMERA\t7.359,-6.926,4.958")
        self.assertEqual(lines[3:], ["… 2 more; narrow with filter or raise limit"])

    def test_unknown_field_is_one_actionable_line(self):
        with self.assertRaises(ValueError) as cm:
            call("scene", fields="loc,colour")
        msg = short_error(cm.exception)
        self.assertIn("'colour'", msg)
        self.assertIn("fields are name,type,loc,rot,scale,dims,bounds", msg)
        with self.assertRaises(ValueError) as cm:
            call("scene", fields="é" * 60)
        self.assertIn(",hide;", short_error(cm.exception))  # the list survives the 200-byte cut

    def test_help_names_every_field(self):
        text = call("help", op="scene")
        for field in scene.FIELDS:
            self.assertIn(field, text)


class SinceTest(SceneTest):
    def test_unchanged_scene_is_one_header_line(self):
        rev = rev_of(call("scene"))
        out = call("scene", since=rev)
        self.assertEqual(out.splitlines(), [f"rev {rev + 1} · unsaved · 3 objects"])

    def test_moved_object_appears(self):
        rev = rev_of(call("scene"))
        bpy.data.objects["Cube"].location.x = 3
        out = call("scene", since=rev)
        self.assertEqual(out.splitlines()[1:], ["name\ttype\tloc", "Cube\tMESH\t3,0,0"])

    def test_new_and_removed_objects(self):
        rev = rev_of(call("scene"))
        probe = bpy.data.objects.new("Probe", None)
        bpy.context.scene.collection.objects.link(probe)
        bpy.data.objects.remove(bpy.data.objects["Light"])
        out = call("scene", since=rev)
        self.assertEqual(out.splitlines()[1:], ["name\ttype\tloc", "Probe\tEMPTY\t0,0,0",
                                                "removed: Light"])
        self.assertEqual(call("scene", since=rev, filter="MESH").splitlines()[1:], [])

    def test_unknown_rev(self):
        with self.assertRaises(ValueError) as cm:
            call("scene", since=999999)
        self.assertEqual(str(cm.exception), "rev 999999 unknown; read scene without since")

    def test_old_rev_is_evicted(self):
        first = rev_of(call("scene"))
        for _ in range(scene.KEEP):
            call("scene")
        call("scene", since=first + 1)
        with self.assertRaises(ValueError):
            call("scene", since=first)

    def test_rev_unknown_after_file_load(self):
        rev = rev_of(call("scene"))
        bpy.ops.wm.read_factory_settings(use_empty=False)
        self.assertGreater(rev_of(call("scene")), rev)
        with self.assertRaises(ValueError):
            call("scene", since=rev)
