import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from clapperboard import assemble, context_refs, dependencies, gpu_process, operational_knowledge as knowledge, produce, visual


class ProductionKnowledgeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.index = self.root / "knowledge/records.jsonl"
        self.runtime = self.root / "runs/operational/records.jsonl"
        for setting, value in (("ROOT", self.root), ("INDEX", self.index), ("RUNTIME_INDEX", self.runtime)):
            active = patch.object(knowledge, setting, value, create=True)
            active.start()
            self.addCleanup(active.stop)
        active = patch.object(knowledge, "evidence_roots", return_value=(self.root,))
        active.start()
        self.addCleanup(active.stop)
        active = patch.dict("os.environ", {"CLAPPERBOARD_AUTO_KNOWLEDGE": "1"})
        active.start()
        self.addCleanup(active.stop)

    def write(self, part, value):
        path = self.root / part
        path.parent.mkdir(parents=True, exist_ok=True)
        produce.write_json(path, value)
        return path

    def receipt(self, name, **fields):
        return self.write(f"runs/works/movie/{name}/receipt.json",
                          {"schema": "clapperboard-receipt/1", "technical_qc": {"pass": True},
                           "outputs": {"video": {"sha256": "a" * 64}},
                           "tools": {"ffmpeg": "ffmpeg version fixture"}, "user_acceptance": "PENDING", **fields})

    def test_published_receipt_updates_one_capability_with_real_usage(self):
        path = self.receipt("take-001", resources={"id": "wan2.2-5b", "capability": "video_i2v",
                            "engine": "comfyui"}, model_sha256={"unet": "f" * 64},
                            metrics={"peak_vram_mib": 2048, "elapsed_seconds": 9},
                            T2={"provider": {"name": "local-qwen4-basalt"}, "decision": "ADOPT"})
        knowledge.index_delivery(path)
        before = self.runtime.read_bytes()
        knowledge.index_delivery(path)
        self.assertEqual(self.runtime.read_bytes(), before)
        result = {row["id"]: row for row in knowledge.rows("capability")}
        row = result["capability:wan2-2-5b"]
        self.assertEqual(row["level"], "OUTPUT_PRODUCED")
        self.assertEqual(row["production"]["route"], "video_i2v")
        self.assertEqual(row["production"]["model_sha256"]["unet"], "f" * 64)
        self.assertEqual(row["production"]["resources"]["peak_vram_mib"], 2048)
        self.assertEqual(result["capability:tiered-review"]["level"], "OUTPUT_PRODUCED")
        self.assertEqual(knowledge.verify(row)["status"], "OK")
        self.assertEqual(context_refs._lookup("capability", ["wan2-2-5b"])["path"], str(self.runtime))
        next_path = self.receipt("take-002", resources={"id": "wan2.2-5b", "capability": "video_i2v",
                                 "engine": "comfyui"}, user_acceptance="ACCEPTED")
        knowledge.index_delivery(next_path)
        matches = [row for row in knowledge.rows("capability") if row["id"] == "capability:wan2-2-5b"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["level"], "OUTPUT_PRODUCED")
        self.assertEqual(matches[0]["sources"][-1]["sha256"], produce.sha256(next_path))

    def test_failed_qc_and_external_receipts_do_not_promote(self):
        knowledge.index_delivery(self.receipt("failed", technical_qc={"pass": False}))
        path = self.write("outside/receipt.json", {"schema": "clapperboard-receipt/1",
                                                  "technical_qc": {"pass": True}})
        knowledge.index_delivery(path)
        self.assertFalse(self.runtime.exists())

    def test_failures_deduplicate_by_safe_symptom_and_component_and_reach_context(self):
        url = "https://unused.invalid/?key=private-test-token"
        for _ in range(2):
            with HTTPError(url, 503, "internal", {}, None) as error:
                knowledge.note_failure("basalt-endpoint", error, work_id="movie")
        knowledge.note_failure("comfyui", RuntimeError("CUDA out of memory allocating 2230 MB"), work_id="movie")
        knowledge.note_failure("produce", produce.ProduceError("source SHA-256 mismatch: C:/private/media"))
        repairs = knowledge.rows("repair")
        self.assertEqual(len(repairs), 3)
        self.assertEqual({row["symptom"] for row in repairs}, {"HTTP 503", "Out of memory", "SHA-256 mismatch"})
        self.assertNotIn("private", self.runtime.read_text(encoding="utf-8"))
        self.assertTrue(all(knowledge.verify(row)["status"] == "OK" for row in repairs))
        rows = list(knowledge.context_entries("review", "resolve out of memory", work_id="movie"))
        self.assertTrue(any("Out of memory" in row["conclusion"] for row in rows))

    def test_resource_declaration_without_used_route_cannot_upgrade_model(self):
        path = self.receipt("take-001", director={"selection": {"provider": "unused-provider"}},
                            resources={"id": "missing", "capability": "video_i2v", "ready": False})
        knowledge.index_delivery(path)
        rows = visual.read_records(self.runtime)
        self.assertEqual([row["id"] for row in rows], ["capability:ffmpeg-delivery"])

    def test_assemble_indexes_only_pinned_selected_shot_evidence(self):
        path = self.receipt("assembly")
        used = self.write("runs/works/movie/used/receipt.json", {
            "engine": "comfyui", "outputs": [{}], "resources": {"id": "chosen", "capability": "video_i2v"}})
        other = self.write("runs/works/movie/unused/receipt.json", {
            "engine": "comfyui", "outputs": [{}], "resources": {"id": "unused", "capability": "video_i2v"}})
        motion = self.write("runs/works/movie/take/render/image-first.receipt.json", {"shots": {
            "a": {"receipt": str(used), "sha256": produce.sha256(used)},
            "b": {"receipt": str(other), "sha256": produce.sha256(other)}}})
        review = self.write("runs/works/movie/take/render/review/shots/a.json", {})
        with patch.object(assemble.edit, "assemble", return_value=path):
            result = assemble.deliver("movie", {"clips": []}, {p: produce.sha256(p) for p in (motion, review)})
        self.assertTrue(result["technical_qc"])
        self.assertEqual({row["id"] for row in knowledge.rows("capability")},
                         {"capability:ffmpeg-delivery", "capability:chosen"})

    def test_resolver_and_gpu_boundaries_keep_original_failure_contract(self):
        with patch.object(dependencies, "resolve", return_value={
            "id": "fixture", "ready": False, "interventions": [{"code": "model_missing", "path": "secret"}],
        }):
            with self.assertRaisesRegex(ValueError, "fixture"):
                dependencies.require("video_i2v")
        worker = Mock(returncode=1)

        def launch(*args, stdout, **options):
            stdout.write(b"CUDA out of memory")
            return worker

        lease = Mock()
        lease.popen.side_effect = launch
        with patch.object(gpu_process, "_engine_lease", return_value=nullcontext(lease)):
            with gpu_process.guarded_process(["worker"], engine="comfyui", cwd=self.root, log=self.root / "log") as proc:
                self.assertIs(proc, worker)
        self.assertEqual({(row["component"], row["symptom"]) for row in knowledge.rows("repair")},
                         {("resolver-fixture", "model missing"), ("comfyui", "Out of memory")})
