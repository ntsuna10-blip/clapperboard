from contextlib import closing
from datetime import datetime
from hashlib import sha256
from io import BytesIO
import json
from types import SimpleNamespace
from uuid import uuid4

from PIL import Image, PngImagePlugin
import pytest

from comfy_reconcile import ComfyReadback, json_sha256
from comfy_image_dispatch import ImageNodeDispatch
from comfy_reference import ImageApproval, ImageCandidates, ReferenceAnchor, check_graph
from development.prepare_episode_keyframes import keyframe_graph
from dispatch import Observation
from gpu_guard import GPUReading, GPUResourceGuard, TAIWAN
from job_queue import JobQueue
from production_plan import read_first_episode
from receipts import Receipts


def graph_fixture():
    def node(kind, **inputs):
        return {"class_type": kind, "inputs": inputs}
    return {"1": node("UNETLoader"), "2": node("CLIPLoader"), "3": node("VAELoader"),
            "4": node("CLIPTextEncode", clip=["2", 0]), "5": node("ConditioningZeroOut"),
            "6": node("CFGGuider", model=["1", 0], positive=["4", 0]), "7": node("KSamplerSelect"),
            "8": node("Flux2Scheduler", width=16, height=24), "9": node("RandomNoise"),
            "10": node("EmptyFlux2LatentImage", width=16, height=24, batch_size=1),
            "11": node("SamplerCustomAdvanced", latent_image=["10", 0], guider=["6", 0]),
            "12": node("VAEDecode", samples=["11", 0], vae=["3", 0]),
            "13": node("SaveImage", images=["12", 0])}


def test_new_story_keyframe_requires_matching_frame_anchors_and_long_prompt():
    operations = {slot: uuid4() for slot in ("C01", "L01", "P01")}
    anchors = [ReferenceAnchor(slot=slot, asset_operation_id=operation, sha256=str(index) * 64,
                              media_type="image/png")
               for index, (slot, operation) in enumerate(operations.items(), 1)]
    graph = keyframe_graph(graph_fixture(), list(operations), "風格保持一致" * 100, 123, "fixture")
    filenames = {f"__BIND_APPROVED_COMFY_{anchor.slot}__": anchor.filename for anchor in anchors}
    for node in graph.values():
        if node["class_type"] == "LoadImage":
            node["inputs"]["image"] = filenames[node["inputs"]["image"]]
    approved = ImageApproval(operation_id=uuid4(), story_operation_id=uuid4(), source_sha256="b" * 64,
        graph_sha256=json_sha256(graph), slot="shot-06-start", output_node_id="13", width=16, height=24,
        port=18716, comfyui_version="0.45.0", requested_mib=7296, timeout_seconds=240,
        variant="keyframe", shot_number=6, shot_anchors=anchors)
    check_graph(approved, graph)
    with pytest.raises(ValueError, match="exact approved"):
        check_graph(approved.model_copy(update={"shot_number": 7}), graph)
    graph["4"]["inputs"]["text"] = "太短"
    with pytest.raises(ValueError, match="detailed prompt"):
        check_graph(approved.model_copy(update={"graph_sha256": json_sha256(graph)}), graph)


def test_registered_workflow_image_id_cannot_be_used_by_standalone_submit(tmp_path, monkeypatch):
    graph = graph_fixture()
    identifier = uuid4()
    approval = ImageApproval(operation_id=identifier, source_sha256=read_first_episode()["source_sha256"],
                             graph_sha256=json_sha256(graph), slot="C01", output_node_id="13", width=16, height=24,
                             port=1, comfyui_version="0.45.0", requested_mib=2000, timeout_seconds=60)
    uri = Receipts.open(tmp_path).db_uri
    candidates = ImageCandidates(GPUResourceGuard(uri))
    ImageNodeDispatch(JobQueue(uri), candidates)
    with closing(candidates.guard.connect()) as db, db:
        db.execute("INSERT INTO image_node_approvals_v1 VALUES (?,?,1,?,'{}','fixture')",
                   (str(uuid4()), str(uuid4()), str(identifier)))

    def deny_connection(*args, **kwargs):
        raise AssertionError("A reserved standalone operation must not contact the provider")

    monkeypatch.setattr("comfy_reference.HTTPConnection", deny_connection)
    assert candidates.submit(approval, graph)["reason"] == "WORKFLOW_IMAGE_RESERVED"


def test_reference_release_requires_original_prompt_and_explicit_adoption(tmp_path, monkeypatch):
    graph = graph_fixture()
    identifier, asset_id = uuid4(), uuid4()
    operation = str(identifier)
    approval = ImageApproval(operation_id=identifier, source_sha256=read_first_episode()["source_sha256"],
                             graph_sha256=json_sha256(graph), slot="C01", output_node_id="13", width=16, height=24,
                             port=1, comfyui_version="0.45.0", requested_mib=2000, timeout_seconds=60)
    hour = [6]
    guard = GPUResourceGuard(Receipts.open(tmp_path).db_uri, lambda: GPUReading(12288, 11000),
                             lambda: datetime(2026, 11, 19, hour[0], tzinfo=TAIWAN).timestamp())
    jobs = ImageCandidates(guard)
    posted = []
    detail = {"id": operation, "outputs": {"13": {"images": [{"filename": "candidate.png", "type": "output"}]}}}

    def png_for(prompt_id):
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text("ls4_operation_id", json.dumps(prompt_id))
        metadata.add_text("prompt", json.dumps(graph))
        stream = BytesIO()
        Image.new("RGB", (16, 24), "#846548").save(stream, format="PNG", pnginfo=metadata)
        return stream.getvalue()

    png = [png_for(str(uuid4()))]

    class ImageResponse(BytesIO):
        status = 200
        headers = SimpleNamespace(get_content_type=lambda: "image/png")

    class Connection:
        def close(self):
            pass

        def request(self, method, path, *args):
            if method == "POST":
                posted.append(json.loads(args[0]))
                assert jobs.get(operation)["status"] == "UNKNOWN"
                assert guard.active()["provider_job_id"] == operation
                raise OSError("simulated lost response")
            assert path.startswith("/view?")

        def getresponse(self):
            return ImageResponse(png[0])

    monkeypatch.setattr("comfy_reference.HTTPConnection", lambda *_args, **_kwargs: Connection())

    history_visible = [True]

    def provider_get(conn, path):
        if path == "/system_stats":
            return {"system": {"comfyui_version": "0.45.0"}, "devices": [{"type": "cuda"}]}
        if path == "/queue":
            return {"queue_running": [], "queue_pending": []}
        if path.startswith("/object_info/"):
            return {path.rsplit("/", 1)[1]: {"input": {}}}
        assert path == f"/api/jobs/{operation}"
        return detail if history_visible[0] else {}

    monkeypatch.setattr(ComfyReadback, "get", staticmethod(provider_get))
    monkeypatch.setattr("comfy_reference.check_node_inputs", lambda *_: None)
    assert jobs.submit(approval, graph)["reason"] == "QUIET_HOURS" and not posted
    hour[0] = 9
    assert jobs.submit(approval, graph)["status"] == "UNKNOWN"
    assert jobs.submit(approval, graph)["status"] == "UNKNOWN"
    assert len(posted) == 1 and posted[0]["prompt_id"] == operation
    monkeypatch.setattr(ComfyReadback, "lookup", lambda _self, _id: Observation(operation, "PROVIDER_COMPLETED", json_sha256(detail)))
    import pytest
    with pytest.raises(ValueError, match="different Comfy attempt"):
        jobs.reconcile(operation)
    assert jobs.get(operation)["status"] == "PROVIDER_COMPLETED" and guard.active() is None
    history_visible[0] = False
    monkeypatch.setattr(ComfyReadback, "lookup", lambda _self, _id: None)
    png[0] = png_for(operation)
    restarted = ImageCandidates(GPUResourceGuard(guard.db_uri))
    assert restarted.reconcile(operation)["status"] == "READY_FOR_REVIEW"
    assert len(posted) == 1
    from episode_assets import EpisodeAssets
    store = EpisodeAssets(guard.db_uri)
    assert store.current(approval.source_sha256) == {}
    from threading import Thread
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    from comfy_reference import REFERENCE_PATH
    from episode_assets import ASSETS_PATH
    from studio import StudioServer

    with StudioServer(0, Receipts.open(tmp_path)) as studio:
        worker = Thread(target=studio.serve_forever, daemon=True)
        worker.start()
        try:
            endpoint = studio.origin + REFERENCE_PATH
            with urlopen(endpoint, timeout=5) as response:
                assert json.load(response) == {"candidates": [{"operation_id": operation, "slot": "C01",
                    "status": "READY_FOR_REVIEW", "variant": "canonical", "shot_number": None}]}
            with urlopen(f"{endpoint}/{operation}", timeout=5) as response:
                preview = json.load(response)
            assert preview["status"] == "READY_FOR_REVIEW" and preview["replaces"] is None
            import asyncio
            import sys
            from pathlib import Path

            from mcp import Client, StdioServerParameters

            async def original_receipt():
                server = Path(__file__).resolve().parents[1] / "server.py"
                params = StdioServerParameters(command=sys.executable, args=["-X", "utf8", "-B", str(server),
                                                                            "--data-dir", str(tmp_path)])
                async with Client(params, mode="legacy") as client:
                    result = await client.call_tool("get_comfy_reference", {"operation_id": operation})
                    assert not result.is_error
                    return result.structured_content

            assert asyncio.run(original_receipt()) == {key: value for key, value in preview.items() if key != "replaces"}
            with urlopen(f"{endpoint}/{operation}/media", timeout=5) as response:
                assert response.headers.get_content_type() == "image/png" and response.read() == png[0]
            body = {"operation_id": str(asset_id), "candidate_id": operation, "replaces": None,
                    "rights": "fixture local use", "reviewed": True}

            def post(data, origin):
                return urlopen(Request(endpoint + "/adopt", json.dumps(data).encode(),
                              {"Content-Type": "application/json", "Origin": origin}), timeout=5)

            for bad, origin, expected in ((body, "http://example.invalid", 403),
                                          ({**body, "reviewed": False}, studio.origin, 422)):
                with pytest.raises(HTTPError) as refused:
                    post(bad, origin)
                with refused.value as response:
                    assert response.code == expected
            with post(body, studio.origin) as response:
                first = json.load(response)
            assert first["snapshot"]["generation"] == {"engine": "Comfy", "evidence": "Comfy prompt " + operation}
            assert jobs.adopt(operation, str(asset_id), None, "fixture local use") == first
            with urlopen(studio.origin + ASSETS_PATH + "/" + str(asset_id), timeout=5) as response:
                assert json.load(response) == first
            with pytest.raises(HTTPError) as stale:
                post({**body, "operation_id": str(uuid4())}, studio.origin)
            with stale.value as response:
                assert response.code == 409
        finally:
            studio.shutdown()
            worker.join(5)



def test_derivative_binds_latest_generated_anchor_without_replacing_it(tmp_path):
    import base64
    from hashlib import sha256
    from contextlib import closing
    from copy import deepcopy

    import pytest

    from comfy_reference import ReferenceAnchor, approved_anchor_bytes, check_graph
    from episode_assets import AssetUpload, EpisodeAssets, ImageGeneration

    guard = GPUResourceGuard(Receipts.open(tmp_path).db_uri)
    assets = EpisodeAssets(guard.db_uri)
    jobs = ImageCandidates(guard)
    episode_sha = read_first_episode()["source_sha256"]
    stream = BytesIO()
    Image.new("RGB", (16, 24), "#8a7157").save(stream, format="PNG")
    png = stream.getvalue()
    source = AssetUpload(operation_id=uuid4(), source_sha256=episode_sha, slot="C01", replaces=None,
                         source="fixture", rights="synthetic test", local_use_confirmed=True,
                         generation=ImageGeneration(engine="Comfy", evidence="synthetic fixture"),
                         content=base64.b64encode(png).decode())
    assert assets.save(source)["status"] == "SAVED"
    anchor = ReferenceAnchor(slot="C01", asset_operation_id=source.operation_id, sha256=sha256(png).hexdigest(),
                             media_type="image/png")
    request = ImageApproval(operation_id=uuid4(), source_sha256=episode_sha, graph_sha256="0" * 64, slot="C01",
                            output_node_id="13", width=16, height=24, port=1, comfyui_version="0.45.0",
                            requested_mib=2000, timeout_seconds=60, variant="profile", anchor=anchor)
    graph = graph_fixture()
    graph["14"] = {"class_type": "LoadImage", "inputs": {"image": "__BIND_APPROVED_COMFY_C01__"}}
    graph["15"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["14", 0], "vae": ["3", 0]}}
    graph["16"] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": ["4", 0], "latent": ["15", 0]}}
    graph["6"]["inputs"]["positive"] = ["16", 0]
    template = {"required_anchor_slot": "C01", "prompt": graph}
    inputs, draft = tmp_path / "inputs", tmp_path / "draft"
    inputs.mkdir()
    stage = jobs.bind_edit(request, deepcopy(template), inputs, draft)
    assert stage["status"] == "BOUND_NOT_SUBMITTED"
    assert (inputs / anchor.filename).read_bytes() == png
    approval = ImageApproval.model_validate_json((draft / "approval.json").read_bytes())
    bound = json.loads((draft / "workflow.json").read_bytes())
    with pytest.raises(ValueError, match="original approved"):
        check_graph(approval.model_copy(update={"slot": "C02"}), bound)
    with closing(guard.connect()) as db, db:
        db.execute("INSERT INTO comfy_reference_candidates_v1 VALUES (?,?,'READY_FOR_REVIEW',?,?,?)",
                   (str(approval.operation_id), approval.model_dump_json(), "a" * 64, png, anchor.sha256))
    with pytest.raises(ValueError, match="cannot replace"):
        jobs.adopt(str(approval.operation_id), str(uuid4()), str(source.operation_id), "fixture")
    assert assets.current(episode_sha)["C01"]["operation_id"] == str(source.operation_id)
    assert assets.save(source.model_copy(update={"operation_id": uuid4(), "replaces": source.operation_id}))["status"] == "SAVED"
    with closing(guard.connect()) as db:
        with pytest.raises(ValueError, match="version changed"):
            approved_anchor_bytes(db, approval)
    with pytest.raises(ValueError, match="version changed"):
        jobs.bind_edit(request, deepcopy(template), inputs, tmp_path / "stale")
    assert not (tmp_path / "stale").exists()


@pytest.mark.parametrize("rejection", ["MASK_PIXELS_CHANGED", "MASK_SIZE_MISMATCH"])
def test_shot_keyframe_requires_exact_references_in_conditioning_path(tmp_path, monkeypatch, rejection):
    graph = graph_fixture()
    graph["4"]["inputs"]["text"] = "保持原場景與鏡頭構圖。"
    anchors = [
        ReferenceAnchor(slot=slot, asset_operation_id=uuid4(), sha256=sha256(slot.encode()).hexdigest(),
                        media_type="image/png")
        for slot in ("L01", "P01", "S01")
    ]

    def node(kind, **inputs):
        return {"class_type": kind, "inputs": inputs}

    conditioning = ["4", 0]
    for index, anchor in enumerate(anchors):
        load, encode, reference = [str(14 + 3 * index + offset) for offset in range(3)]
        graph[load] = node("LoadImage", image=anchor.filename)
        graph[encode] = node("VAEEncode", pixels=[load, 0], vae=["3", 0])
        graph[reference] = node("ReferenceLatent", conditioning=conditioning, latent=[encode, 0])
        conditioning = [reference, 0]
    graph["6"]["inputs"]["positive"] = conditioning
    approval = ImageApproval(
        operation_id=uuid4(), source_sha256=read_first_episode()["source_sha256"],
        graph_sha256=json_sha256(graph), slot="SHOT", variant="keyframe", shot_number=11,
        shot_anchors=anchors, output_node_id="13", width=16, height=24, port=1,
        comfyui_version="0.45.0", requested_mib=2000, timeout_seconds=60,
    )
    check_graph(approval, graph)

    source_id, edit_id, candidate_id = (str(uuid4()) for _ in range(3))
    selected = anchors[0].model_dump(mode="json")
    snapshot = {
        "source": "sample-episode-v1",
        "episode": read_first_episode(),
        "workflow": {
            "nodes": [{"id": edit_id, "kind": "edit", "prompt": ""}],
            "edges": [{"source": source_id, "target": edit_id, "input": "image"}],
        },
        "reference_bindings": {anchor.slot: {"operation_id": str(anchor.asset_operation_id), "sha256": anchor.sha256,
                                             "media_type": anchor.media_type} for anchor in anchors},
        "image_bindings": {source_id: {"operation_id": candidate_id, "asset_anchor": selected}},
    }
    assert ImageNodeDispatch.validate(snapshot, edit_id, approval, graph) == {
        "node_id": source_id, "operation_id": candidate_id, "asset_anchor": selected,
    }
    snapshot["image_bindings"][source_id]["asset_anchor"] = {**selected, "sha256": "0" * 64}
    with pytest.raises(ValueError, match="linked, adopted Comfy reference"):
        ImageNodeDispatch.validate(snapshot, edit_id, approval, graph)

    for wrong_anchors in (anchors[:-1], list(reversed(anchors))):
        wrong_approval = approval.model_copy(update={"shot_anchors": wrong_anchors})
        with pytest.raises(ValueError, match="exact shot references"):
            check_graph(wrong_approval, graph)

    graph["21"]["inputs"]["pixels"] = ["17", 0]
    wrong_approval = approval.model_copy(update={"graph_sha256": json_sha256(graph)})
    with pytest.raises(ValueError, match="original slot and SHA-256"):
        check_graph(wrong_approval, graph)


    from base64 import b64encode
    from episode_assets import AssetUpload, EpisodeAssets, ImageGeneration

    graph["21"]["inputs"]["pixels"] = ["20", 0]
    template = {"shot_number": 11, "episode_sha256": approval.source_sha256,
                "required_anchor_slots": [anchor.slot for anchor in anchors], "prompt": graph}
    for slot, node_id in zip(template["required_anchor_slots"], ("14", "17", "20"), strict=True):
        graph[node_id]["inputs"]["image"] = "__BIND_APPROVED_COMFY_" + slot + "__"
    db_uri = Receipts.open(tmp_path).db_uri
    jobs = ImageCandidates(GPUResourceGuard(db_uri))
    assets = EpisodeAssets(db_uri)
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    bundle = tmp_path / "bundle"
    with pytest.raises(ValueError, match="Missing approved generated reference for L01"):
        jobs.bind_shot(str(approval.operation_id), template, inputs, bundle,
                       port=1, requested_mib=2000, timeout_seconds=60)
    assert not bundle.exists() and not list(inputs.iterdir())
    expected = []
    for index, slot in enumerate(template["required_anchor_slots"]):
        stream = BytesIO()
        Image.new("RGB", (16, 24), (120, 80, index)).save(stream, format="PNG")
        png = stream.getvalue()
        reference_id = uuid4()
        assets.save(AssetUpload(operation_id=reference_id, source_sha256=approval.source_sha256, slot=slot,
                                replaces=None, source="test fixture", rights="local", local_use_confirmed=True,
                                generation=ImageGeneration(engine="Comfy", evidence="test fixture"),
                                content=b64encode(png).decode("ascii")))
        expected.append((reference_id, png))
    result = jobs.bind_shot(str(approval.operation_id), template, inputs, bundle,
                            port=1, requested_mib=2000, timeout_seconds=60)
    bound = ImageApproval.model_validate_json((bundle / "approval.json").read_bytes())
    assert result["status"] == "BOUND_NOT_SUBMITTED"
    assert jobs.get(str(approval.operation_id))["status"] == "NOT_FOUND"
    for anchor, (reference_id, png) in zip(bound.shot_anchors, expected, strict=True):
        assert anchor.asset_operation_id == reference_id
        assert (inputs / anchor.filename).read_bytes() == png
    stream = BytesIO()
    Image.new("RGB", (16, 24), "#65b5ec").save(stream, format="PNG")
    guide = tmp_path / "shot11-start.png"
    guide.write_bytes(stream.getvalue())
    edit_bundle = tmp_path / "edit"
    original_bytes = guide.read_bytes()
    original_hash = sha256(original_bytes).hexdigest()
    with closing(jobs.guard.connect()) as db, db:
        db.execute("INSERT INTO comfy_reference_candidates_v1 VALUES (?,?,'READY_FOR_REVIEW',?,?,?)",
                   (str(bound.operation_id), bound.model_dump_json(), "b" * 64, original_bytes, original_hash))
    jobs.bind_shot(str(uuid4()), template, inputs, edit_bundle, port=1, requested_mib=2000,
                   timeout_seconds=60, edit_keyframe=str(bound.operation_id))
    edited = ImageApproval.model_validate_json((edit_bundle / "approval.json").read_bytes())
    edited_graph = json.loads((edit_bundle / "workflow.json").read_bytes())
    assert edited.keyframe_input.operation_id == bound.operation_id
    assert edited.keyframe_input.sha256 == original_hash
    assert (inputs / edited.keyframe_input.filename).read_bytes() == original_bytes
    assert edited.shot_anchors == bound.shot_anchors
    from comfy_reference import verified_mask, verify_masked_pixels

    mask_path = tmp_path / "mask.png"
    mask_image = Image.new("L", (16, 24), 0)
    mask_image.paste(255, (4, 5, 8, 10))
    mask_image.save(mask_path)
    masked = tmp_path / "masked"
    jobs.bind_shot(str(uuid4()), template, inputs, masked, port=1, requested_mib=2000, timeout_seconds=60,
                   edit_keyframe=str(bound.operation_id), mask=mask_path)
    masked_request = ImageApproval.model_validate_json((masked / "approval.json").read_bytes())
    masked_graph = json.loads((masked / "workflow.json").read_bytes())
    assert (inputs / masked_request.edit_mask.filename).read_bytes() == mask_path.read_bytes()
    check_graph(masked_request, masked_graph)
    composite, = (node["inputs"] for node in masked_graph.values() if node["class_type"] == "ImageCompositeMasked")
    composite["x"] = 1
    with pytest.raises(ValueError, match="original full frame"):
        check_graph(masked_request.model_copy(update={"graph_sha256": json_sha256(masked_graph)}), masked_graph)
    decoded_mask = verified_mask(mask_path.read_bytes(), masked_request)
    changed = Image.open(BytesIO(original_bytes)).copy()
    changed.putpixel((4, 5), (0, 0, 0))
    buffer = BytesIO()
    changed.save(buffer, format="PNG")
    verify_masked_pixels(original_bytes, buffer.getvalue(), decoded_mask)
    changed.putpixel((0, 0), (0, 0, 0))
    buffer = BytesIO()
    changed.save(buffer, format="PNG")
    with pytest.raises(ValueError, match="outside the approved mask"):
        verify_masked_pixels(original_bytes, buffer.getvalue(), decoded_mask)
    composite["x"] = 0
    rgba = Image.open(BytesIO(original_bytes)).convert("RGBA")
    rgba.putpixel((4, 5), (0, 0, 0, 255))
    rgba.putpixel((0, 0), (*rgba.getpixel((0, 0))[:3], 0))
    output_id = str(masked_request.operation_id)
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("ls4_operation_id", json.dumps(output_id))
    metadata.add_text("prompt", json.dumps(masked_graph))
    unverified = BytesIO()
    if rejection == "MASK_SIZE_MISMATCH":
        rgba = rgba.crop((0, 0, 15, 24))
    rgba.save(unverified, format="PNG", pnginfo=metadata)
    envelope = masked_request.model_dump(mode="json")
    completion = "d" * 64
    queue = JobQueue(db_uri)
    dispatcher = ImageNodeDispatch(queue, jobs)
    job_id, template_id = str(uuid4()), str(uuid4())
    with closing(jobs.guard.connect()) as db, db:
        db.execute("INSERT INTO comfy_reference_candidates_v1 VALUES (?,?,'PROVIDER_COMPLETED',?,NULL,NULL)",
                   (output_id, masked_request.model_dump_json(), completion))
        db.execute("INSERT INTO comfy_edit_masks_v1 VALUES (?,?)", (output_id, mask_path.read_bytes()))
        db.execute("INSERT INTO production_queue_v1 VALUES (?,?,?,'QUEUED',0,'2026-11-19T00:00:00Z')",
                   (job_id, template_id, '{}'))
        db.execute("""INSERT INTO node_dispatch_v1 (job_id,node_id,provider_job_id,namespace,status,intent,attempt)
                      VALUES (?,?,?,?,'RUNNING',?,1)""",
                   (job_id, edit_id, output_id, "comfy-image-node-v1", '{}'))
    image = BytesIO(unverified.getvalue())
    image.status = 200
    image.headers = SimpleNamespace(get_content_type=lambda: "image/png")
    gets = []
    http = SimpleNamespace(close=lambda: None, request=lambda *args: gets.append(args), getresponse=lambda: image)
    monkeypatch.setattr("comfy_reference.HTTPConnection", lambda *_args, **_kwargs: http)
    monkeypatch.setattr(jobs, "output_filename", lambda *_args: "candidate.png")
    for _ in range(2):
        dispatcher.reconcile_pending()
    assert len(gets) == 1
    assert jobs.get(output_id) == {"operation_id": output_id, "status": "FAILED", "reason": rejection,
                                  "approval": envelope, "evidence_sha256": completion, "image_sha256": None}
    with closing(jobs.guard.connect()) as db:
        assert db.execute("SELECT status,issue_code FROM node_dispatch_v1 WHERE provider_job_id=?",
                          (output_id,)).fetchone() == ("FAILED", rejection)
    check_graph(edited, edited_graph)

    from episode_image_nodes import pin_comfy_image
    from episode_assets import freeze_references

    with closing(jobs.guard.connect()) as db:
        snapshot["reference_bindings"] = freeze_references(db, snapshot["episode"])
        snapshot["image_bindings"][source_id] = pin_comfy_image(
            db, str(bound.operation_id), snapshot["episode"], snapshot["reference_bindings"],
        )
    assert ImageNodeDispatch.validate(snapshot, edit_id, edited, edited_graph) == {
        "node_id": source_id, "operation_id": str(bound.operation_id),
        "keyframe_input": edited.keyframe_input.model_dump(mode="json"),
    }
    with pytest.raises(ValueError, match="same shot"):
        check_graph(edited.model_copy(update={"keyframe_input": edited.keyframe_input.model_copy(update={
            "shot_number": 15,
        })}), edited_graph)
    with closing(jobs.guard.connect()) as db, db:
        db.execute("UPDATE comfy_reference_candidates_v1 SET image=? WHERE operation_id=?",
                   (b"damaged image", str(bound.operation_id)))
    with pytest.raises(ValueError, match="verified keyframe"):
        jobs.bind_shot(str(uuid4()), template, inputs, tmp_path / "damaged-edit", port=1, requested_mib=2000,
                       timeout_seconds=60, edit_keyframe=str(bound.operation_id))
    assert not (tmp_path / "damaged-edit").exists()
    guide_hash = sha256(guide.read_bytes()).hexdigest()
    guide_record = tmp_path / "motion.json"
    record = {"role": "AUXILIARY_COMFY_GUIDANCE_ONLY", "shot": 11, "source_p01_sha256": "1" * 64,
              "preview_sha256s": {guide.name: "0" * 64}}
    guide_record.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError, match="guide.*SHA-256"):
        jobs.bind_shot(str(uuid4()), template, inputs, tmp_path / "drift",
                       port=1, requested_mib=2000, timeout_seconds=60, guide=(guide, guide_record))
    assert not (tmp_path / "drift").exists()
    record["preview_sha256s"][guide.name] = guide_hash
    guide_record.write_text(json.dumps(record), encoding="utf-8")
    guided = tmp_path / "guided"
    jobs.bind_shot(str(uuid4()), template, inputs, guided,
                   port=1, requested_mib=2000, timeout_seconds=60, guide=(guide, guide_record))
    receipt = ImageApproval.model_validate_json((guided / "approval.json").read_bytes())
    assert receipt.shot_anchors == bound.shot_anchors
    assert receipt.guide.sha256 == guide_hash
    assert (inputs / receipt.guide.filename).read_bytes() == guide.read_bytes()
    guided_graph = json.loads((guided / "workflow.json").read_bytes())
    check_graph(receipt, guided_graph)
    with pytest.raises(ValueError, match="guide.*shot"):
        check_graph(receipt.model_copy(update={"shot_number": 15}), guided_graph)

    redraw = tmp_path / "redraw"
    graph["8"]["inputs"]["steps"] = 4
    jobs.bind_shot(str(uuid4()), template, inputs, redraw, port=1, requested_mib=2000, timeout_seconds=60,
                   guide=(guide, guide_record), guide_as_latent=True)
    redraw_receipt = ImageApproval.model_validate_json((redraw / "approval.json").read_bytes())
    redraw_graph = json.loads((redraw / "workflow.json").read_bytes())
    check_graph(redraw_receipt, redraw_graph)
    redraw_graph["11"]["inputs"]["latent_image"] = ["18", 0]
    wrong_latent = redraw_receipt.model_copy(update={"graph_sha256": json_sha256(redraw_graph)})
    with pytest.raises(ValueError, match="exact geometry latent"):
        check_graph(wrong_latent, redraw_graph)


def test_canonical_photo_edit_binds_exact_bytes_and_carries_attribution(tmp_path):
    from contextlib import closing

    import pytest

    from comfy_reference import check_graph

    guard = GPUResourceGuard(Receipts.open(tmp_path).db_uri)
    jobs = ImageCandidates(guard)
    stream = BytesIO()
    Image.new("RGB", (16, 24), "#8a7157").save(stream, format="JPEG")
    jpeg = stream.getvalue()
    photo = tmp_path / "source.jpg"
    photo.write_bytes(jpeg)
    provenance = {"slot": "P01", "sha256": sha256(jpeg).hexdigest(), "media_type": "image/jpeg",
                  "source_url": "https://example.org/collection/1", "credit": "Museum fixture, photographer",
                  "license": "CC BY 4.0"}
    approval = ImageApproval.model_validate_json(json.dumps({
        "operation_id": str(uuid4()), "source_sha256": read_first_episode()["source_sha256"],
        "graph_sha256": "0" * 64, "slot": "P01", "output_node_id": "13", "width": 16, "height": 24,
        "port": 1, "comfyui_version": "0.45.0", "requested_mib": 2000, "timeout_seconds": 60,
        "variant": "photo-edit", "photo": provenance,
    }))
    graph = graph_fixture()
    graph["14"] = {"class_type": "LoadImage", "inputs": {"image": "__BIND_APPROVED_COMFY_P01__"}}
    graph["15"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["14", 0], "vae": ["3", 0]}}
    graph["16"] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": ["4", 0], "latent": ["15", 0]}}
    graph["6"]["inputs"]["positive"] = ["16", 0]
    template = {"required_anchor_slot": "P01", "prompt": graph}
    inputs, draft = tmp_path / "inputs", tmp_path / "draft"
    inputs.mkdir()
    with pytest.raises(ValueError, match="photo"):
        check_graph(approval.model_copy(update={"slot": "C01"}), graph)
    photo.write_bytes(jpeg + b"changed")
    with pytest.raises(ValueError, match="SHA-256"):
        jobs.bind_edit(approval, template, inputs, draft, photo_file=photo)
    assert not draft.exists() and not list(inputs.iterdir())
    photo.write_bytes(jpeg)
    jobs.bind_edit(approval, template, inputs, draft, photo_file=photo)
    bound = ImageApproval.model_validate_json((draft / "approval.json").read_bytes())
    assert (inputs / bound.photo.filename).read_bytes() == jpeg
    assert bound.model_dump(mode="json")["photo"] == provenance
    stream = BytesIO()
    Image.new("RGB", (16, 24), "#8a7157").save(stream, format="PNG")
    png = stream.getvalue()
    with closing(guard.connect()) as db, db:
        db.execute("INSERT INTO comfy_reference_candidates_v1 VALUES (?,?,'READY_FOR_REVIEW',?,?,?)",
                   (str(bound.operation_id), bound.model_dump_json(), "a" * 64, png, sha256(png).hexdigest()))
    receipt = jobs.adopt(str(bound.operation_id), str(uuid4()), None, "Local reproduction")
    assert receipt["status"] == "SAVED"
    assert receipt["snapshot"]["source"] == provenance["source_url"]
    assert provenance["credit"] in receipt["snapshot"]["rights"]
    assert provenance["license"] in receipt["snapshot"]["rights"]


def test_comfy_image_metadata_accepts_only_the_matching_input_cache_digest():
    from comfy_reference import output_graph_sha256

    graph = {"14": {"class_type": "LoadImage", "inputs": {"image": f"ls4-ref-{'a' * 64}.jpg"}}}
    expected = json_sha256(graph)
    actual = graph["14"]
    actual["is_changed"] = ["a" * 64]
    approval = {
        "operation_id": str(uuid4()), "source_sha256": read_first_episode()["source_sha256"],
        "graph_sha256": expected, "slot": "P01", "output_node_id": "13", "width": 16, "height": 24,
        "port": 1, "comfyui_version": "0.45.0", "requested_mib": 2000, "timeout_seconds": 60,
        "variant": "photo-edit", "photo": {
            "slot": "P01", "sha256": "a" * 64, "media_type": "image/jpeg",
            "source_url": "https://example.org/photo/1", "credit": "Museum fixture", "license": "CC BY 4.0",
        },
    }
    assert output_graph_sha256(json.dumps(graph), approval) == expected
    actual["is_changed"] = ["b" * 64]
    assert output_graph_sha256(json.dumps(graph), approval) != expected
    actual["is_changed"] = ["a" * 64]
    actual["inputs"]["image"] = "different.jpg"
    assert output_graph_sha256(json.dumps(graph), approval) != expected
