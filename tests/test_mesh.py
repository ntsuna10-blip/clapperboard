import json
import os
import struct
import tempfile
import unittest
import zlib
from importlib.metadata import EntryPoint, EntryPoints
from pathlib import Path
from unittest.mock import patch

from clapperboard import mesh, produce, work


def triangle_glb(width=1, texture_size=None):
    vertices = struct.pack("<9f", 0, 0, 0, width, 0, 0, 0, 1, 0)
    description = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
                       "min": [0, 0, 0], "max": [width, 1, 0]}],
        "bufferViews": [{"buffer": 0, "byteLength": len(vertices)}],
        "buffers": [{"byteLength": len(vertices)}],
    }
    if texture_size is not None:
        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        scanline = b"\0" + b"\xff\x00\x00" * texture_size
        png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", texture_size, texture_size, 8, 2, 0, 0, 0))
               + chunk(b"IDAT", zlib.compress(scanline * texture_size)) + chunk(b"IEND", b""))
        description["images"] = [{"bufferView": 1, "mimeType": "image/png"}]
        description["textures"] = [{"source": 0}]
        description["materials"] = [{"pbrMetallicRoughness": {"baseColorTexture": {"index": 0}}}]
        description["meshes"][0]["primitives"][0]["material"] = 0
        description["bufferViews"].append({"buffer": 0, "byteOffset": len(vertices), "byteLength": len(png)})
        vertices += png + b"\0" * (-len(png) % 4)
        description["buffers"][0]["byteLength"] = len(vertices)
    metadata = json.dumps(description, separators=(",", ":")).encode("utf-8")
    metadata += b" " * (-len(metadata) % 4)
    chunks = struct.pack("<I4s", len(metadata), b"JSON") + metadata
    chunks += struct.pack("<I4s", len(vertices), b"BIN\0") + vertices
    return struct.pack("<4sII", b"glTF", 2, 12 + len(chunks)) + chunks


class TestMesh(unittest.TestCase):
    work_id = "night-lantern"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="clapperboard-mesh-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        root_patch = patch.object(work, "ROOT", self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        created = work.new(self.work_id, "Lantern at night", "0.5", "64x48", 24)
        self.working = Path(created["manifest"]).parent

    def candidate(self, run_id, width=1):
        run = self.root / "runs" / "works" / self.work_id / "mesh" / run_id
        run.mkdir(parents=True)
        model = run / "mesh.glb"
        model.write_bytes(triangle_glb(width))
        produce.write_json(run / "receipt.json", {
            "schema": "clapperboard-mesh-receipt/1", "purpose": "ASSET_3D", "work": self.work_id,
            "id": run_id, "state": "CANDIDATE", "events": [], "sha256": produce.sha256(model),
            "generator": {"name": "fixture", "model_repository": "fixture/model", "license": "MIT"},
        })
        return run

    def state(self, run_id):
        return {asset["id"]: asset["state"] for asset in mesh.assets(self.work_id)}[run_id]

    def test_accept_requires_director_adoption_and_preserves_adopted_asset(self):
        self.candidate("first")
        self.assertEqual(self.state("first"), "CANDIDATE")
        with self.assertRaises(produce.ProduceError):
            mesh.decide(self.work_id, "first", "accept", "fixture user")
        self.assertEqual(self.state("first"), "CANDIDATE")

        mesh.decide(self.work_id, "first", "adopt", "fixture director")
        self.assertEqual(self.state("first"), "DIRECTOR_ADOPTED")
        self.assertFalse((self.working / "scene-assets.json").exists())
        accepted = mesh.decide(self.work_id, "first", "accept", "fixture user", "hero_prop")
        self.assertEqual(self.state("first"), "USER_ACCEPTED")
        self.assertEqual([event["actor"] for event in accepted["events"]], ["fixture director", "fixture user"])

    def test_changed_glb_cannot_be_adopted(self):
        run = self.candidate("changed")
        model = run / "mesh.glb"
        raw = model.read_bytes()
        model.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        with self.assertRaises(produce.ProduceError):
            mesh.decide(self.work_id, "changed", "adopt", "fixture director")
        self.assertEqual(self.state("changed"), "CANDIDATE")

    def test_acceptance_cannot_replace_an_accepted_objects_entry(self):
        first = self.candidate("first")
        self.candidate("replacement", width=2)
        mesh.decide(self.work_id, "first", "adopt", "fixture director")
        mesh.decide(self.work_id, "first", "accept", "fixture user", "hero_prop")
        mesh.decide(self.work_id, "replacement", "adopt", "fixture director")
        entries = self.working / "scene-assets.json"
        original = entries.read_bytes()

        with self.assertRaises(produce.ProduceError):
            mesh.decide(self.work_id, "replacement", "accept", "fixture user", "hero_prop")
        self.assertEqual(self.state("first"), "USER_ACCEPTED")
        self.assertEqual(self.state("replacement"), "DIRECTOR_ADOPTED")
        self.assertEqual(entries.read_bytes(), original)
        pin = json.loads(original)["hero_prop"]
        self.assertEqual((self.working / pin["path"]).read_bytes(), (first / "mesh.glb").read_bytes())
        self.assertEqual(pin["sha256"], produce.sha256(first / "mesh.glb"))

    def test_acceptance_write_failure_cannot_publish_an_unaccepted_asset(self):
        run = self.candidate("first")
        mesh.decide(self.work_id, "first", "adopt", "fixture director")
        entries = self.working / "scene-assets.json"

        def fail_receipt_write(path, value):
            if path == run / "receipt.json":
                raise OSError("fixture receipt storage failure")
            produce.write_json(path, value)

        with patch.object(mesh, "write_json", side_effect=fail_receipt_write):
            with self.assertRaises((OSError, produce.ProduceError)):
                mesh.decide(self.work_id, "first", "accept", "fixture user", "hero_prop")
        self.assertEqual(self.state("first"), "DIRECTOR_ADOPTED")
        self.assertFalse(entries.exists())

        mesh.decide(self.work_id, "first", "accept", "fixture user", "hero_prop")
        self.assertEqual(self.state("first"), "USER_ACCEPTED")
        self.assertIn("hero_prop", json.loads(entries.read_bytes()))

    def test_finish_creates_new_candidate_with_embedded_atlas_and_source_provenance(self):
        original = self.candidate("raw")
        source_hash = produce.sha256(original / "mesh.glb")
        source_receipt = (original / "receipt.json").read_bytes()

        def process(plan, run):
            self.assertIn("--background", plan.cmd)
            self.assertEqual(produce.sha256(run / "source.glb"), source_hash)
            (run / "mesh.glb").write_bytes(triangle_glb(texture_size=128))
            produce.write_json(run / "worker.json", {"output_triangles": 1})
            return 0

        with (patch.object(work, "configured_tools", return_value={"blender": "blender.exe"}),
              patch.object(mesh, "run_process", side_effect=process),
              patch.object(mesh, "_preview", return_value=None)):
            result = mesh.finish(self.work_id, "raw", "version-2", texture_size=128)
            with self.assertRaises(FileExistsError):
                mesh.finish(self.work_id, "raw", "version-2", texture_size=128)

        self.assertEqual(result["state"], "CANDIDATE")
        self.assertEqual(result["source_id"], "raw")
        self.assertEqual(result["source"]["sha256"], source_hash)
        self.assertEqual(result["geometry"]["faces"], 1)
        self.assertEqual((result["texture"]["width"], result["texture"]["height"]), (128, 128))
        self.assertRegex(result["texture"]["sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual((original / "receipt.json").read_bytes(), source_receipt)
        self.assertEqual(produce.sha256(original / "mesh.glb"), source_hash)
        candidates = {row["id"]: row for row in mesh.assets(self.work_id)}
        self.assertEqual(candidates["version-2"]["source_id"], "raw")

    def test_finish_requires_source_integrity_and_projection_inputs(self):
        original = self.candidate("raw")
        with self.assertRaisesRegex(produce.ProduceError, "both a PNG and a camera"):
            mesh.finish(self.work_id, "raw", "unconfigured", mode="projection")
        (original / "mesh.glb").write_bytes(triangle_glb(width=2))
        with self.assertRaisesRegex(produce.ProduceError, "Source mesh hash changed"):
            mesh.finish(self.work_id, "raw", "unverified")
        self.assertFalse(mesh.asset_run(self.work_id, "unverified").exists())

    def test_duplicate_mesh_provider_names_are_rejected(self):
        group = "clapperboard.mesh_generators"
        single = EntryPoint("custom", "vendor_one:plan", group)
        duplicate = EntryPoint("custom", "vendor_two:plan", group)
        builtin_collision = EntryPoint("triposr", "vendor_one:plan", group)
        for name, entries in (("custom", [single, duplicate]), ("triposr", [builtin_collision])):
            with self.subTest(name=name), patch.object(mesh.plugins.metadata, "entry_points",
                                                        return_value=EntryPoints(entries)):
                with self.assertRaisesRegex(produce.ProduceError, "Multiple mesh generator entry points"):
                    mesh.entry_point(name)

    def test_catalog_and_decisions_reject_a_redirected_asset_root(self):
        asset_root = self.root / "runs" / "works" / self.work_id / "mesh"
        asset_root.parent.mkdir(parents=True)
        redirected = self.root / "redirected"
        redirected.mkdir()
        if os.name == "nt":
            from _winapi import CreateJunction

            CreateJunction(str(redirected), str(asset_root))
        else:
            asset_root.symlink_to(redirected, target_is_directory=True)
        run = self.candidate("outside")
        receipt = run / "receipt.json"
        original = receipt.read_bytes()

        self.assertEqual(mesh.assets(self.work_id), [])
        with self.assertRaises(produce.ProduceError):
            mesh.decide(self.work_id, "outside", "adopt", "fixture director")
        self.assertEqual(receipt.read_bytes(), original)
