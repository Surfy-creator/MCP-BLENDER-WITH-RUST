# SPDX-License-Identifier: GPL-3.0-or-later
"""File ops and look: confinement, round trips, outside references, File Output, restored settings."""

import base64
import json
import os
import tempfile
import time

import bpy
from bmcp import files
from bmcp.server import BatchError
from helpers import SceneTest, batch, call


class FilesTest(SceneTest):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        top = os.path.realpath(tmp.name)
        self.home, self.outside = os.path.join(top, "home"), os.path.join(top, "outside")
        os.makedirs(self.outside)
        for key, value in (("BMCP_HOME", self.home), ("BMCP_WORK", None)):
            old = os.environ.pop(key, None)
            self.addCleanup(lambda k=key, o=old: os.environ.__setitem__(k, o) if o
                            else os.environ.pop(k, None))
            if value:
                os.environ[key] = value
        self.work = os.path.join(self.home, "work")
        bpy.context.scene.render.engine = "BLENDER_WORKBENCH"

    def secret_png(self, name="secret.png"):
        img = bpy.data.images.new("tmp-secret", 4, 4)
        path = os.path.join(self.outside, name)
        img.save(filepath=path)
        bpy.data.images.remove(img)
        return path

    def refused(self, *items):
        with self.assertRaises(Exception) as cm:
            batch(*items)
        return str(cm.exception)

    def test_save_is_confined(self):
        out = batch(["save", {"path": "a.blend", "copy": True}])
        self.assertTrue(os.path.isfile(os.path.join(self.work, "a.blend")), out)
        self.assertIn("outside", self.refused(["save", {"path": "../x.blend", "copy": True}]))
        self.refused(["save", {"path": os.path.join(self.outside, "x.blend"), "copy": True}])
        self.refused(["save", {"path": "a.txt", "copy": True}])
        self.assertFalse(os.listdir(self.outside))

    def test_export_import_round_trip(self):
        for ext in (".glb", ".gltf", ".fbx", ".obj", ".stl"):
            batch(["export", {"path": "cube" + ext, "names": ["Cube"]}])
            self.assertTrue(os.path.isfile(os.path.join(self.work, "cube" + ext)), ext)
            before = len(bpy.data.objects)
            out = batch(["import", {"path": "cube" + ext}])
            self.assertGreater(len(bpy.data.objects), before, f"{ext}: {out}")
        self.refused(["export", {"path": "cube.dae"}])
        self.refused(["export", {"path": "cube.glb", "names": ["Nope"]}])
        self.refused(["export", {"path": os.path.join(self.outside, "c.glb")}])
        self.assertFalse(os.listdir(self.outside))
        self.refused(["import", {"path": "missing.glb"}])
        self.refused(["import", {"path": self.secret_png()}])

    def test_gltf_image_uri_outside_is_refused(self):
        secret = self.secret_png()
        batch(["export", {"path": "m.gltf", "names": ["Cube"]}])
        gltf_path = os.path.join(self.work, "m.gltf")
        with open(gltf_path) as f:
            doc = json.load(f)
        doc["images"] = [{"uri": secret.replace("\\", "/")}]
        doc["textures"] = [{"source": 0}]
        doc["materials"] = [{"name": "M", "pbrMetallicRoughness": {"baseColorTexture": {"index": 0}}}]
        doc["meshes"][0]["primitives"][0]["material"] = 0
        with open(gltf_path, "w") as f:
            json.dump(doc, f)
        with self.assertRaises(BatchError):  # refused before the importer reads anything
            batch(["import", {"path": "m.gltf"}])
        self.assertFalse(any(os.path.basename(i.filepath) == "secret.png" for i in bpy.data.images))

    def test_obj_mtl_map_outside_is_unlinked(self):
        secret = self.secret_png()
        os.makedirs(self.work, exist_ok=True)
        with open(os.path.join(self.work, "t.mtl"), "w") as f:
            f.write(f"newmtl M\nmap_Kd {secret}\n")
        with open(os.path.join(self.work, "t.obj"), "w") as f:
            f.write("mtllib t.mtl\nv 0 0 0\nv 1 0 0\nv 0 1 0\nvt 0 0\nvt 1 0\nvt 0 1\n"
                    "usemtl M\nf 1/1 2/2 3/3\n")
        out = batch(["import", {"path": "t.obj"}])
        self.assertIn("1 outside files unlinked", out)

    def test_user_images_survive_an_import(self):
        mine = bpy.data.images.load(self.secret_png("mine.png"))
        batch(["export", {"path": "c.glb", "names": ["Cube"]}], ["import", {"path": "c.glb"}])
        self.assertIn(mine, list(bpy.data.images))

    def test_open_unlinks_outside_references(self):
        bpy.data.images.load(self.secret_png()).use_fake_user = True
        batch(["save", {"path": "ref.blend", "copy": True}])
        out = batch(["open", {"path": "ref.blend"}])
        self.assertIn("outside files unlinked", out)
        self.assertFalse(any(os.path.basename(i.filepath) == "secret.png" for i in bpy.data.images))
        self.refused(["open", {"path": os.path.join(self.outside, "x.blend")}])

    def test_open_drops_nodes_and_modifiers_with_outside_files(self):
        cube = bpy.data.objects["Cube"]
        cube.modifiers.new("cache", "MESH_CACHE").filepath = os.path.join(self.outside, "x.pc2")
        cube.modifiers.new("keep", "BEVEL")
        mat = cube.data.materials[0]
        mat.use_nodes = True
        light = bpy.data.objects["Light"].data
        light.use_nodes = True
        ies = light.node_tree.nodes.new("ShaderNodeTexIES")
        ies.mode, ies.filepath = "EXTERNAL", os.path.join(self.outside, "l.ies")
        batch(["save", {"path": "f.blend", "copy": True}])
        out = batch(["open", {"path": "f.blend"}])
        self.assertIn("2 outside files unlinked", out)
        cube = bpy.data.objects["Cube"]
        self.assertEqual([m.name for m in cube.modifiers], ["keep"])
        nodes = bpy.data.objects["Light"].data.node_tree.nodes
        self.assertFalse([n for n in nodes if n.bl_idname == "ShaderNodeTexIES"])

    def test_render_writes_inside_and_restores_settings(self):
        r = bpy.context.scene.render
        before = (r.filepath, r.resolution_x, r.resolution_y, r.image_settings.file_format)
        out = batch(["render", {"path": "r.png", "res": [64, 48]}])
        self.assertTrue(os.path.isfile(os.path.join(self.work, "r.png")), out)
        self.assertIn("64x48", out)
        self.assertEqual(before, (r.filepath, r.resolution_x, r.resolution_y,
                                  r.image_settings.file_format))
        self.refused(["render", {"path": "r.exr"}])
        self.refused(["render", {"path": "r.png", "res": [1, 1]}])

    def test_file_output_outside_blocks_render(self):
        scene = bpy.context.scene
        tree = bpy.data.node_groups.new("comp", "CompositorNodeTree")
        scene.compositing_node_group = tree
        node = tree.nodes.new("CompositorNodeOutputFile")
        attr = "directory" if hasattr(node, "directory") else "base_path"
        setattr(node, attr, self.outside)
        self.assertIn("File Output", self.refused(["render", {"path": "r.png", "res": [32, 32]}]))
        self.assertFalse(os.listdir(self.outside))

    def test_file_output_name_cannot_climb_out(self):
        tree = bpy.data.node_groups.new("comp", "CompositorNodeTree")
        bpy.context.scene.compositing_node_group = tree
        node = tree.nodes.new("CompositorNodeOutputFile")
        node.directory, node.file_name = self.work, os.path.join("..", "..", "outside", "fo")
        self.assertIn("File Output", self.refused(["render", {"path": "r.png", "res": [32, 32]}]))
        self.assertFalse(os.listdir(self.outside))

    def test_templates_refused_in_requests_only(self):
        tree = bpy.data.node_groups.new("comp", "CompositorNodeTree")
        bpy.context.scene.compositing_node_group = tree
        node = tree.nodes.new("CompositorNodeOutputFile")  # file name defaults to a template
        node.directory = self.work
        batch(["render", {"path": "ok.png", "res": [16, 16]}])
        self.assertIn("'{'", self.refused(["render", {"path": "t{camera}.png", "res": [16, 16]}]))
        node.directory = os.path.join(self.work, "{camera_name}")
        self.assertIn("File Output", self.refused(["render", {"path": "ok.png", "res": [16, 16]}]))
        bpy.data.node_groups.remove(tree)
        batch(["export", {"path": "m{1}.obj", "names": ["Cube"]}],
              ["import", {"path": "m{1}.obj"}])
        os.makedirs(self.work, exist_ok=True)
        img = bpy.data.images.new("tex", 4, 4)
        img.save(filepath=os.path.join(self.work, "tex{1}.png"))
        img.use_fake_user = True
        batch(["save", {"path": "t.blend", "copy": True}])
        self.assertNotIn("unlinked", batch(["open", {"path": "t.blend"}]))
        self.assertIn("tex", bpy.data.images)

    def test_render_and_save_answers(self):
        self.assertIn("res must be", self.refused(["render", {"path": "r.png", "res": [10, 20, 30]}]))
        self.assertEqual(batch(["save", {"path": "s.blend", "copy": True}]), "0 save: s.blend")

    def test_gltf_export_keeps_textures_inside(self):
        mat = bpy.data.objects["Cube"].data.materials[0]
        mat.use_nodes = True
        tex = mat.node_tree.nodes.new("ShaderNodeTexImage")
        tex.image = bpy.data.images.new("t", 4, 4)
        mat.node_tree.links.new(tex.outputs[0], mat.node_tree.nodes["Principled BSDF"].inputs[0])
        evil = os.path.join("..", "..", "outside", "rel")
        for name in (evil, os.path.join(self.outside, "abs")):
            tex.image.name = name
            given = tex.image.name
            batch(["export", {"path": "t.gltf", "names": ["Cube"]}])
            self.assertEqual(tex.image.name, given)  # restored after the export
        self.assertFalse(os.listdir(self.outside))
        self.assertTrue([f for f in os.listdir(self.work) if f.endswith(".png")])

    def test_open_drops_nested_caches_import_nodes_and_osl(self):
        cube = bpy.data.objects["Cube"]
        fluid = cube.modifiers.new("fluid", "FLUID")
        fluid.fluid_type = "DOMAIN"
        fluid.domain_settings.cache_directory = self.outside
        group = bpy.data.node_groups.new("gn", "GeometryNodeTree")
        stl = group.nodes.new("GeometryNodeImportSTL")
        stl.inputs["Path"].default_value = os.path.join(self.outside, "s.stl")
        linked = group.nodes.new("GeometryNodeImportOBJ")
        group.links.new(group.nodes.new("FunctionNodeInputString").outputs[0], linked.inputs["Path"])
        group.use_fake_user = True
        if hasattr(bpy.context.scene, "cycles"):
            bpy.context.scene.cycles.shading_system = True
        batch(["save", {"path": "n.blend", "copy": True}])
        out = batch(["open", {"path": "n.blend"}])
        self.assertIn("outside files unlinked", out)
        self.assertFalse(bpy.data.objects["Cube"].modifiers)
        kinds = {n.bl_idname for n in bpy.data.node_groups["gn"].nodes}
        self.assertFalse(kinds & {"GeometryNodeImportSTL", "GeometryNodeImportOBJ"})
        if hasattr(bpy.context.scene, "cycles"):
            self.assertFalse(bpy.context.scene.cycles.shading_system)

    def test_open_removes_meta_strips_and_still_scrubs_nodes(self):
        ed = bpy.context.scene.sequence_editor_create()
        meta = ed.strips.new_meta("meta", 2, 1)
        meta.strips.new_image("inner", self.secret_png(), 1, 1)
        group = bpy.data.node_groups.new("gn", "GeometryNodeTree")
        group.nodes.new("GeometryNodeImportSTL").inputs["Path"].default_value = os.path.join(
            self.outside, "s.stl")
        group.use_fake_user = True
        batch(["save", {"path": "m.blend", "copy": True}])
        out = batch(["open", {"path": "m.blend"}])
        self.assertIn("outside files unlinked", out)
        self.assertFalse(list(bpy.context.scene.sequence_editor.strips_all))
        self.assertFalse(bpy.data.node_groups["gn"].nodes)

    def test_open_checks_linked_blocks_against_their_library(self):
        img = bpy.data.images.load(self.secret_png())
        mat = bpy.data.materials.new("LibMat")
        mat.use_nodes = True
        mat.node_tree.nodes.new("ShaderNodeTexImage").image = img
        os.makedirs(self.work, exist_ok=True)
        lib = os.path.join(self.work, "lib.blend")
        bpy.data.libraries.write(lib, {mat}, path_remap="RELATIVE_ALL")
        bpy.data.materials.remove(mat)
        bpy.data.images.remove(img)
        with bpy.data.libraries.load(lib, link=True) as (_, dst):
            dst.materials = ["LibMat"]
        bpy.data.objects["Cube"].data.materials[0] = dst.materials[0]
        batch(["save", {"path": "main.blend", "copy": True}])
        batch(["open", {"path": "main.blend"}])
        self.assertFalse([i for i in bpy.data.images if i.library])

    def test_open_fails_closed_when_cleanup_fails(self):
        from bmcp import files

        batch(["save", {"path": "c.blend", "copy": True}])
        real = files.scrub_external
        files.scrub_external = lambda *a: 1 / 0
        self.addCleanup(setattr, files, "scrub_external", real)
        self.assertIn("closed again", self.refused(["open", {"path": "c.blend"}]))
        self.assertEqual(bpy.data.filepath, "")
        self.assertFalse(bpy.data.objects)

    def test_look_headless(self):
        r = bpy.context.scene.render
        before = (r.engine, r.resolution_x, r.use_compositing)
        text = call("look", max=128)
        path = text.split(" ")[0]
        self.assertTrue(path.startswith(os.path.join(self.home, "tmp")), text)
        self.assertTrue(os.path.isfile(path))
        self.assertIn("128x72", text)
        self.assertEqual(before, (r.engine, r.resolution_x, r.use_compositing))
        inline = call("look", max=64, inline=True)
        self.assertTrue(base64.b64decode(inline["image"]).startswith(b"\xff\xd8"))
        self.assertEqual(inline["mime"], "image/jpeg")
        with self.assertRaises(ValueError):
            call("look", max=5000)

    def png(self, name):
        os.makedirs(self.work, exist_ok=True)
        img = bpy.data.images.new("src", 8, 8)
        path = os.path.join(self.work, name)
        img.save(filepath=path)
        bpy.data.images.remove(img)
        return path

    def test_texture_goes_to_color_rough_and_normal(self):
        self.png("wood.png")
        out = batch(["mat", {"name": "Wood", "on": "Cube"}],
                    ["tex", {"mat": "Wood", "path": "wood.png"}],
                    ["tex", {"mat": "Wood", "path": "wood.png", "to": "rough"}],
                    ["tex", {"mat": "Wood", "path": "wood.png", "to": "normal"}])
        tree = bpy.data.materials["Wood"].node_tree
        bsdf = next(n for n in tree.nodes if n.type == "BSDF_PRINCIPLED")
        for socket in ("Base Color", "Roughness", "Normal"):
            self.assertTrue(bsdf.inputs[socket].is_linked, socket)
        self.assertEqual(bsdf.inputs["Normal"].links[0].from_node.type, "NORMAL_MAP")
        self.assertIn("Wood.color", str(out))

    def test_texture_outside_the_roots_or_bad_args_is_refused(self):
        batch(["mat", {"name": "Wood"}])
        outside = os.path.join(os.path.dirname(self.home), "outside.png")
        for args in ({"mat": "Wood", "path": outside}, {"mat": "Nope", "path": "x.png"},
                     {"mat": "Wood", "path": "x.png", "to": "bump"},
                     {"mat": "Wood", "path": "notes.txt"}):
            with self.assertRaises(BatchError, msg=args):
                batch(["tex", args])
        self.assertFalse(any(n.type == "TEX_IMAGE" for n in bpy.data.materials["Wood"].node_tree.nodes))

    def gltf(self, name, uri):
        """A one-triangle glTF whose buffer is the file `uri` (36 bytes written beside it)."""
        doc = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}],
               "nodes": [{"mesh": 0, "name": "Leak"}],
               "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
               "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3,
                              "type": "VEC3", "min": [0, 0, 0], "max": [7, 7, 0]}],
               "bufferViews": [{"buffer": 0, "byteLength": 36}],
               "buffers": [{"byteLength": 36, "uri": uri}]}
        os.makedirs(self.work, exist_ok=True)
        with open(os.path.join(self.work, name), "w") as f:
            json.dump(doc, f)
        return doc

    def test_gltf_buffer_inside_the_roots_imports(self):
        self.gltf("ok.gltf", "tri.bin")
        with open(os.path.join(self.work, "tri.bin"), "wb") as f:
            f.write(bytes(36))
        self.assertIn("1 objects: Leak", str(batch(["import", {"path": "ok.gltf"}])))

    def test_gltf_buffer_outside_the_roots_is_refused(self):
        with open(os.path.join(self.outside, "secret.bin"), "wb") as f:
            f.write(bytes(range(36)))
        for uri in ("../../outside/secret.bin", "..%2F..%2Foutside%2Fsecret.bin",
                    "..\\..\\outside\\secret.bin", os.path.join(self.outside, "secret.bin"),
                    "file:///etc/passwd", "data:x/../../../outside/secret.bin",
                    "data:application/octet-stream/../../../outside/secret.bin"):
            self.gltf("leak.gltf", uri)
            with self.assertRaises(BatchError, msg=uri):
                batch(["import", {"path": "leak.gltf"}])
            self.assertNotIn("Leak", bpy.data.objects, uri)

    def test_glb_json_chunk_is_checked_too(self):
        with open(os.path.join(self.outside, "secret.bin"), "wb") as f:
            f.write(bytes(36))
        doc = self.gltf("unused.gltf", "../../outside/secret.bin")
        js = json.dumps(doc).encode()
        js += b" " * (-len(js) % 4)
        glb = b"glTF" + (2).to_bytes(4, "little") + (12 + 8 + len(js)).to_bytes(4, "little")
        glb += len(js).to_bytes(4, "little") + b"JSON" + js
        with open(os.path.join(self.work, "leak.glb"), "wb") as f:
            f.write(glb)
        with self.assertRaises(BatchError):
            batch(["import", {"path": "leak.glb"}])
        self.assertNotIn("Leak", bpy.data.objects)

    def test_gltf_data_image_without_base64_is_refused(self):
        with open(os.path.join(self.outside, "secret.txt"), "w") as f:
            f.write("TOPSECRET")
        doc = self.gltf("img.gltf", "tri.bin")
        with open(os.path.join(self.work, "tri.bin"), "wb") as f:
            f.write(bytes(36))
        doc["images"] = [{"uri": "data:x/../../../outside/secret.txt", "name": "LeakImg"}]
        with open(os.path.join(self.work, "img.gltf"), "w") as f:
            json.dump(doc, f)
        with self.assertRaises(BatchError):
            batch(["import", {"path": "img.gltf"}])
        self.assertNotIn("LeakImg", bpy.data.images)

    def test_gltf_base64_data_is_embedded_and_imports(self):
        self.gltf("emb.gltf", "data:application/octet-stream;base64," + "A" * 48)
        self.assertIn("1 objects: Leak", str(batch(["import", {"path": "emb.gltf"}])))

    def obj(self, mtllib, raw=None):
        os.makedirs(self.work, exist_ok=True)
        body = raw if raw is not None else f"mtllib {mtllib}\n".encode()
        with open(os.path.join(self.work, "o.obj"), "wb") as f:
            f.write(b"v 0 0 0\nv 1 0 0\nv 0 1 0\nusemtl M\nf 1 2 3\n" + body)  # body ends the file

    def red(self):
        mat = bpy.data.materials.get("M")
        return mat and round(mat.node_tree.nodes["Principled BSDF"].inputs[0].default_value[0], 2)

    def test_obj_mtllib_inside_is_read(self):
        os.makedirs(self.work, exist_ok=True)
        with open(os.path.join(self.work, "m.mtl"), "w") as f:
            f.write("newmtl M\nKd 0.11 0.22 0.33\n")
        for name in ("m.mtl", '"m.mtl"', "sub/../m.mtl"):
            self.obj(name)
            batch(["import", {"path": "o.obj"}])
            self.assertAlmostEqual(self.red(), 0.11, places=2, msg=name)  # the importer reads it
            bpy.data.materials.remove(bpy.data.materials["M"])

    def test_obj_mtllib_outside_is_never_read(self):
        with open(os.path.join(self.outside, "secret.mtl"), "w") as f:
            f.write("newmtl M\nKd 0.11 0.22 0.33\n")
        up = b"../../outside/secret.mtl"
        win = b"..\\..\\outside\\secret.mtl"
        # Forms Blender's reader resolves to that file: plain, backslashes, quoted, a control byte
        # before the keyword, continuations with spaces or CRs, NUL, no final newline; then
        # mixed separators, which Blender on Windows and Python resolve differently.
        refused = (
            b"mtllib " + up + b"\n",
            b"mtllib " + win + b"\n",
            b'mtllib "' + up + b'"\n',
            b"\x01mtllib " + up + b"\n",
            b"\tmtllib\x01" + up + b"\n",
            b"mtllib \\\r\r\n" + up + b"\n",
            b"mtllib \\ \n" + up + b"\n",
            b"mtllib " + up + b"\x00ignored\n",
            b"mtllib " + up,
        )
        # Blender on Windows reads this one from outside; Python resolves it to home/outside.
        mixed = (b"mtllib x/y\\..\\..\\..\\outside\\secret.mtl\n",)
        for raw in refused + mixed:
            self.obj(None, raw)
            if raw in refused:
                with self.assertRaises(BatchError, msg=raw):
                    batch(["import", {"path": "o.obj"}])
            else:
                try:  # refused, or dropped: either way never handed to Blender's reader
                    batch(["import", {"path": "o.obj"}])
                except BatchError:
                    pass
            self.assertNotEqual(self.red(), 0.11, raw)
            for m in list(bpy.data.materials):
                bpy.data.materials.remove(m)

    def test_obj_mtl_hard_linked_from_outside_is_refused(self):
        secret = os.path.join(self.outside, "secret.mtl")
        with open(secret, "w") as f:
            f.write("newmtl M\nKd 0.11 0.22 0.33\n")
        self.obj("m.mtl")
        os.link(secret, os.path.join(self.work, "m.mtl"))
        with self.assertRaises(BatchError):
            batch(["import", {"path": "o.obj"}])
        self.assertIsNone(self.red())

    def test_obj_mtl_naming_a_network_texture_is_refused(self):
        os.makedirs(self.work, exist_ok=True)
        for tex in (
            "\\\\192.0.2.1\\share\\t.png",
            "//192.0.2.1/share/t.png",
            "-s 1 1 1 \\\\.\\NUL",
            '\\"\\192.0.2.1\\share\\t.png',  # a quote between the separators
            "/ /192.0.2.1/share/t.png",
            "\\??\\UNC\\192.0.2.1\\share\\t.png",  # NT namespace: no two separators in a row
        ):
            with open(os.path.join(self.work, "m.mtl"), "w") as f:
                f.write(f"newmtl M\nKd 0.11 0.22 0.33\nmap_Kd {tex}\n")
            self.obj("m.mtl")
            with self.assertRaises(BatchError, msg=tex):
                batch(["import", {"path": "o.obj"}])

    def test_obj_mtl_with_inside_texture_imports(self):
        os.makedirs(self.work, exist_ok=True)
        img = bpy.data.images.new("t", 4, 4)
        img.filepath_raw = os.path.join(self.work, "t.png")
        img.file_format = "PNG"
        img.save()
        bpy.data.images.remove(img)
        with open(os.path.join(self.work, "m.mtl"), "w") as f:
            # "//" outside a texture line (a comment, a material name) is not a network path.
            f.write("# made by hand // comment\nnewmtl M//x\nnewmtl M\nKd 0.11 0.22 0.33\n")
            f.write("map_Kd t.png\n")
        self.obj("m.mtl")
        batch(["import", {"path": "o.obj"}])
        self.assertAlmostEqual(self.red(), 0.11, places=2)
        loaded = [i for i in bpy.data.images if os.path.basename(i.filepath) == "t.png"]
        self.assertEqual([tuple(i.size) for i in loaded], [(4, 4)])  # pixels, not a placeholder
        self.assertFalse(any("bmcp-obj-" in o.name for o in bpy.data.objects))
        tmp = files.paths.temp_dir()
        self.assertFalse([n for n in os.listdir(tmp) if n.startswith(".bmcp-obj-")])

    def test_stale_obj_copies_are_swept(self):
        tmp = files.paths.ensure_dir(files.paths.temp_dir())
        stale, fresh = os.path.join(tmp, ".bmcp-obj-old"), os.path.join(tmp, ".bmcp-obj-new")
        for d in (stale, fresh):
            os.makedirs(d)
        os.utime(stale, (time.time() - 7200,) * 2)
        self.obj("none.mtl")
        batch(["import", {"path": "o.obj"}])
        self.assertFalse(os.path.exists(stale))
        self.assertTrue(os.path.exists(fresh))  # may belong to an import still running

    def test_obj_root_relative_mtllib_is_read_from_the_obj_folder(self):
        os.makedirs(self.work, exist_ok=True)
        with open(os.path.join(self.work, "m.mtl"), "w") as f:
            f.write("newmtl M\nKd 0.11 0.22 0.33\n")
        self.obj("/m.mtl")  # Blender joins it to the OBJ's folder
        batch(["import", {"path": "o.obj"}])
        self.assertEqual(self.red(), 0.11)

    def test_obj_copy_goes_next_to_material_files_on_another_drive(self):
        here = os.path.splitdrive(self.work)[0]
        if not here:
            self.skipTest("no drives here")
        other = "Q:" if here.upper() != "Q:" else "R:"
        tmp = files.paths.ensure_dir(files.paths.temp_dir())
        self.assertEqual(files._copy_home([os.path.join(here + "\\", "m.mtl")], "x"), tmp)
        folder = other + "\\p"
        self.assertEqual(files._copy_home([other + "\\p\\m.mtl"], folder), folder)
        with self.assertRaises(ValueError):
            files._copy_home([other + "\\m.mtl", here + "\\m.mtl"], folder)

    def test_obj_mtllib_that_blender_never_reads_still_imports(self):
        with open(os.path.join(self.outside, "secret.mtl"), "w") as f:
            f.write("newmtl M\nKd 0.11 0.22 0.33\n")
        # Blender joins even an absolute name to the OBJ's folder; a missing file is skipped.
        for name in (os.path.join(self.outside, "secret.mtl"), "missing.mtl"):
            self.obj(name)
            batch(["import", {"path": "o.obj"}])
            self.assertNotEqual(self.red(), 0.11, name)
            for m in list(bpy.data.materials):
                bpy.data.materials.remove(m)

    def test_obj_default_mtl_link_outside_is_refused(self):
        with open(os.path.join(self.outside, "secret.mtl"), "w") as f:
            f.write("newmtl M\nKd 0.11 0.22 0.33\n")
        self.obj(None, b"")
        link = os.path.join(self.work, "o.mtl")
        try:
            os.symlink(os.path.join(self.outside, "secret.mtl"), link)
        except OSError:
            self.skipTest("no symlink privilege")
        with self.assertRaises(BatchError):
            batch(["import", {"path": "o.obj"}])

    def test_names_with_control_characters_are_refused(self):
        for op in (
            ["mat", {"name": "M\nmap_Kd x.png"}],
            ["add", {"type": "cube", "name": "C\r"}],
        ):
            with self.assertRaises(BatchError, msg=op):
                batch(op)
        batch(["add", {"type": "cube", "name": "Box"}])
        with self.assertRaises(BatchError):
            batch(["prop", {"path": "objects.Box.name", "value": "a\nb"}])
        self.assertIn("Box", bpy.data.objects)
