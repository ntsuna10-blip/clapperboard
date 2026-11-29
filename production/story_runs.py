"""Own the durable stages of a production started from an approved Yoko episode."""
from base64 import b64encode
from io import BytesIO
import wave
from contextlib import closing
from copy import deepcopy
from hashlib import file_digest, sha256
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from typing import Annotated
import sqlite3
from subprocess import SubprocessError
from tempfile import TemporaryDirectory
from time import time
from uuid import UUID, uuid4
from wave import Error as WaveError

from pydantic import Field

import comfy_h3
from comfy_artifact import run_video_verification
from comfy_identity import WEIGHTS
from comfy_reconcile import ComfyReadback
from comfy_reference import ImageApproval
from comfy_submit import BrowserDispatch, LocalApproval, register_approval, submit_registered
from content_index import digest_json
from development.local_comfy_trial import DATA, creation_date, verify_ready
from development.pika_h3_runtime import MIN_RAM_BYTES
from development.prepare_episode_keyframes import keyframe_graph
from development.run_ltx_candidate import start_lock, video_attempt
from development.run_reference_batch import OBSERVING, submit_locked
from development.stage_story_h3 import stage as stage_h3
from development.stage_story_trial import stage
from episode_animatic import bounded_read
from episode_library import plain_entry
from gpu_guard import RESERVE_MIB, quiet_hours
from host_admission import admission_enabled
from production.execution_phase import production_hold
from production.comfy_recovery import drain_peer, process_departed, restart_blocker, restart_offline, restore_headroom
from production.assemble_story_cut import guarded_pilot, load_sound
from production.story_finish import FinishRequest, VISION_PENDING
from production.story_queue import StoryQueue, child_id
from production.pilot_recheck import read_recheck, ready_recheck, verified_recheck
from production.story_quality import pcm
from production.yoko_story import MAX_METADATA, LocalFile, YokoStory, read_confirmed_story, read_file
from reference_image import MAX_BYTES
from story_cut import Cut, SaveCut, check
from story_draft import Record
from story_production import StoryAssetUpload
from vision_batches import VisionBatch, read_batch, vision_worker_lock
from workflows import SaveWorkflow, Workflows


RUN_PATH = "/api/story-runs"
ACTIVE = ("QUEUED", "WAITING_FOR_COMFY", "GENERATING_KEYFRAMES", "GENERATING_SHOTS",
          "FINISHING", "WAITING_FOR_LOCAL_INPUT", "WAITING_FOR_APPROVED_RETAKE",
          "WAITING_FOR_PILOT_REVIEW", "WAITING_FOR_HUMAN_REVIEW", "WAITING_FOR_PILOT_VISION")


class Profile(Record):
    launch: LocalFile
    keyframe: LocalFile
    video: LocalFile
    h3_launch: LocalFile | None = None
    managed_recycle: bool = False
    keyframe_reservation_mib: Annotated[int, Field(ge=7296, le=12_288)] = 7296


class WaitForComfy(ValueError):
    pass


def frozen_id(value):
    return str(UUID(bytes=bytes.fromhex(digest_json(value))[:16], version=4))


def keyframe_slots(shot):
    return sorted(shot.assets)


def write_once(path, data):
    try:
        with path.open("xb") as stream:
            stream.write(data)
    except FileExistsError:
        if bounded_read(path, len(data)) != data:
            raise ValueError("凍結的交付輸入已變更") from None


def weight_files(launch, graph):
    names = {value for node in graph.values() for value in node["inputs"].values()
             if isinstance(value, str) and Path(value).suffix.lower() in WEIGHTS}
    if not names or any(Path(name).name != name for name in names):
        raise ValueError("已核准模型須使用由本機模型清冊解析的單一檔名")
    model_paths = launch["model_paths"]["ls4"]
    root = Path(model_paths["base_path"])
    return {find_weight(root, model_paths, name) for name in names}


def profile_weights(source, launch, h3, image, video):
    def uses_model(graph, name):
        return any(node["class_type"] == "UNETLoader" and node["inputs"].get("unet_name") == name
                   for node in graph.values())

    if source.quality is not None and not uses_model(image, "flux3-image-klein-base-int8-convrot.safetensors"):
        raise ValueError("新作首尾幀須使用核准的 FLUX.3 Image Klein Base INT8")
    if source.video_routes and h3 is None:
        raise ValueError("本機核准設定缺少 H3 專用工作區")
    weights = weight_files(launch, image)
    if len(source.video_routes) < len(source.draft.shots):
        if source.quality is not None and not uses_model(video, "ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors"):
            raise ValueError("新作影片須使用已核准 LTX-2.5 權重")
        weights |= weight_files(launch, video)
    for mode in sorted({route.mode for route in source.video_routes.values()}):
        graph = comfy_h3.api_graph(mode, ["binding.png"] * comfy_h3.MODES[mode], "weights", "weights", 107)
        weights |= weight_files(h3, graph)
    return weights


def find_weight(root, model_paths, name):
    candidates = [root / folder / name for key, folder in model_paths.items() if key != "base_path"]
    matches = [path for path in candidates if plain_entry(path, S_ISREG) is not None]
    if len(matches) != 1:
        raise ValueError(f"找不到唯一的已核准本機權重：{name}")
    return matches[0]


def weight_stamp(path):
    info = plain_entry(path, S_ISREG)
    if info is None:
        raise ValueError(f"原權重檔已移除：{path.name}")
    return [info.st_size, info.st_mtime_ns, info.st_ino]


def check_weight_seal(paths, saved=None):
    fingerprints = {}
    if saved is not None and set(saved) != {str(path) for path in paths}:
        raise ValueError("採用權重清單已變更")
    for path in sorted(paths):
        stamp = weight_stamp(path)
        if saved is not None:
            if stamp != saved[str(path)]["file_stamp"]:
                raise ValueError(f"採用權重已變更：{path.name}")
            continue
        with path.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        if weight_stamp(path) != stamp:
            raise ValueError(f"權重在預檢期間已變更：{path.name}")
        fingerprints[str(path)] = {"file_stamp": stamp, "sha256": digest}
    return saved if saved is not None else fingerprints


class StoryRuns:
    def __init__(self, data, jobs, finishes=None, candidates=None):
        self.data = data
        self.jobs = jobs
        self.finishes = finishes
        self.candidates = candidates
        self.queue = StoryQueue(data, jobs)
        with closing(jobs.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS story_runs_v1 (
                operation_id TEXT PRIMARY KEY, request TEXT NOT NULL, status TEXT NOT NULL, receipt TEXT NOT NULL)""")

    def submit(self, plan, profile):
        operation = plan["operation_id"]
        request = {**plan, "profile_path": str(profile)}
        encoded = json.dumps(request, sort_keys=True, ensure_ascii=False)
        with closing(self.jobs.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT request,receipt FROM story_runs_v1 WHERE operation_id=?", (operation,)).fetchone()
            if row:
                return json.loads(row["receipt"]) if row["request"] == encoded else {
                    "status": "CONFLICT", "operation_id": operation}
            if hold := production_hold(self.data, work_id=operation):
                return {**hold, "operation_id": operation}
            receipt = {
                "status": "QUEUED", "operation_id": operation, "episode_id": plan["episode_id"],
                "story_operation_id": str(uuid4()), "workflow_id": str(uuid4()),
                "cut_operation_id": str(uuid4()), "finish_operation_id": str(uuid4()),
                "reference_ids": {key: str(uuid4()) for key in plan["references"]},
                "shots": [{"shot": number, "native_shot_id": native_id, "operation_id": str(uuid4()),
                           "retake_id": str(uuid4()), "frames": {edge: {
                               "candidate_id": str(uuid4()), "asset_operation_id": str(uuid4()),
                           } for edge in ("start", "end")}}
                          for number, native_id in enumerate(plan["shot_ids"], 1)],
            }
            db.execute("INSERT INTO story_runs_v1 VALUES (?,?,?,?)",
                       (operation, encoded, receipt["status"], json.dumps(receipt, ensure_ascii=False)))
        return receipt

    def saved_receipt(self, operation):
        with closing(self.jobs.connect("ro")) as db:
            row = db.execute("SELECT receipt FROM story_runs_v1 WHERE operation_id=?", (operation,)).fetchone()
        return json.loads(row[0]) if row else None

    def get(self, operation):
        result = self.saved_receipt(operation)
        queued = self.queue.get(operation)
        if result is not None and queued is not None:
            return {**result, "batch_id": queued["batch_id"]}
        return result or queued or {"operation_id": operation, "status": "UNKNOWN"}

    def workspace_receipt(self, operation, workspace):
        with closing(self.jobs.connect("ro")) as db:
            row = db.execute("SELECT receipt FROM story_runs_v1 WHERE operation_id=? "
                             "AND json_extract(request, '$.workspace')=?", (operation, str(workspace))).fetchone()
        return json.loads(row[0]) if row else None

    def advance(self, operation):
        if production_hold(self.data, work_id=operation):
            return
        folder = self.data / "story-runs" / operation
        folder.mkdir(parents=True, exist_ok=True)
        with vision_worker_lock(folder) as owned:
            if not owned:
                return
            with closing(self.jobs.connect("ro")) as db:
                row = db.execute("SELECT * FROM story_runs_v1 WHERE operation_id=?", (operation,)).fetchone()
            if row is None:
                return
            request = json.loads(row["request"])
            result = json.loads(row["receipt"])
            previous = deepcopy(result)
            if row["status"] not in ACTIVE:
                if row["status"] != "PREVIEW_NEEDS_REVIEW":
                    return
                vision_operation = result.get("pilot_vision_operation_id")
                recheck = read_recheck(folder, vision_operation)
                if recheck is None:
                    return
                fingerprint = sha256(recheck).hexdigest()
                if (result.get("pilot_recheck_attempt_sha256") == fingerprint
                        or not ready_recheck(self.jobs, result, vision_operation, recheck)):
                    return
                result["pilot_recheck_attempt_sha256"] = fingerprint
            result.pop("reason", None)
            try:
                result["status"] = self.produce(request, result, folder)
            except TimeoutError:
                result.update(status="WAITING_FOR_COMFY", reason="試鏡預覽需等日間時段")
            except WaitForComfy as error:
                result.update(status="WAITING_FOR_COMFY", reason=str(error))
            except (FileNotFoundError, PermissionError):
                result.update(status="WAITING_FOR_LOCAL_INPUT", reason="等待工作區或核准的本機輸入")
            except (OSError, HTTPException):
                result.update(status="WAITING_FOR_COMFY", reason="服務暫不可查，保留原操作 ID")
            except (ValueError, KeyError, TypeError, AttributeError, EOFError, WaveError, SubprocessError) as error:
                result.update(status="BLOCKED", reason=(str(error).partition(chr(10))[0] or type(error).__name__)[:240])
            if result != previous:
                with closing(self.jobs.connect()) as db, db:
                    db.execute("UPDATE story_runs_v1 SET status=?,receipt=? WHERE operation_id=?",
                               (result["status"], json.dumps(result, ensure_ascii=False), operation))

    def run(self, stop):
        while not stop.is_set():
            try:
                with closing(self.jobs.connect("ro")) as db:
                    placeholders = ",".join("?" for _ in ACTIVE)
                    pending = db.execute(f"""
                        SELECT run.operation_id FROM story_runs_v1 AS run
                        WHERE run.status IN ({placeholders}) AND NOT EXISTS (
                            SELECT 1 FROM story_queue_works_v1 AS work WHERE work.id=run.operation_id
                        )
                        ORDER BY run.rowid
                    """, ACTIVE).fetchall()
                for (operation,) in pending:
                    if stop.is_set():
                        break
                    self.advance(operation)
            except sqlite3.Error:
                pass
            stop.wait(2)

    def checked_source(self, request):
        workspace = Path(request["workspace"])
        current = read_confirmed_story(workspace, verify_media=False)
        if any(request[key] != value for key, value in current.items()):
            raise ValueError("洋子已更換定稿或素材版次，請重新確認並啟動新版本")
        source = current["source"]
        return workspace, YokoStory.model_validate_json(read_file(workspace, source["path"],
                                                                  MAX_METADATA, source["sha256"]))

    @staticmethod
    def load_profile(path, expected_sha256=None):
        raw = bounded_read(path, 24000)
        digest = sha256(raw).hexdigest()
        if expected_sha256 is not None and digest != expected_sha256:
            raise ValueError("工作流核准設定已變更")
        config = Profile.model_validate_json(raw)
        launch = StoryRuns.load_launch(path, config.launch, "0.45.0", {18716, 18717}, config.managed_recycle)
        h3 = (StoryRuns.load_launch(path, config.h3_launch, comfy_h3.VERSION, {comfy_h3.PORT}, config.managed_recycle)
              if config.h3_launch is not None else None)
        image = json.loads(read_file(path.parent, config.keyframe.path, MAX_METADATA, config.keyframe.sha256))
        video = json.loads(read_file(path.parent, config.video.path, MAX_METADATA, config.video.sha256))
        if not any(node["class_type"] == "LTXVLatentUpsampler" for node in video.values()):
            raise ValueError("影片工作流須使用已核准的 LTX 二採")
        return digest, config, launch, h3, image.get("prompt", image), video

    def templates(self, request):
        _, *templates = self.load_profile(Path(request["profile_path"]), request["profile_sha256"])
        return tuple(templates)

    @staticmethod
    def load_launch(profile_path, pin, version, ports, managed):
        root = profile_path.parent
        launch = json.loads(read_file(root, pin.path, MAX_METADATA, pin.sha256))
        session = Path(launch["session"])
        if (launch["version"] != version or launch["port"] not in ports
                or session != (root / pin.path).parent
                or not {"--offline", "--disable-all-custom-nodes"} <= set(launch["command"])):
            raise ValueError("需要已核准的本機離線 Comfy 隔離工作區")
        if managed and (session.parent != DATA or plain_entry(session, S_ISDIR) is None
                        or not session.name.startswith("ls5-") or launch["port"] == 18716):
            raise ValueError("自動顯存回收只適用於 LS5 專屬 Comfy 工作區")
        return launch

    def ready(self, request, launch, folder, operation, reservation, budget, managed=False, peer=None):
        if quiet_hours(time(), budget):
            raise WaitForComfy("QUIET_HOURS")
        if self.candidates.guard.active() is not None:
            raise WaitForComfy("GPU_BUSY")
        if state := restart_blocker(folder, operation):
            raise WaitForComfy(state)
        process = json.loads(bounded_read(Path(launch["session"]) / "process.json", 24000))
        for port in sorted({8188, 18716, 18717, comfy_h3.PORT, 18726, 18727, 18731} - {launch["port"]}):
            with closing(HTTPConnection("127.0.0.1", port, timeout=4)) as conn:
                try:
                    queue = ComfyReadback.get(conn, "/queue")
                except ConnectionRefusedError:
                    continue
                if queue.get("queue_running") != [] or queue.get("queue_pending") != []:
                    raise WaitForComfy("OTHER_COMFY_BUSY")
        self.checked_source(request)
        with closing(HTTPConnection("127.0.0.1", launch["port"], timeout=4)) as conn:
            try:
                state = verify_ready(conn, launch)
            except ConnectionRefusedError:
                if managed:
                    if not process_departed(process):
                        raise WaitForComfy("SERVICE_EXIT_UNCONFIRMED") from None
                    if admission_enabled() and peer is not None:
                        if blocker := drain_peer(peer):
                            raise WaitForComfy(blocker) from None
                    raise WaitForComfy(restart_offline(self.candidates, launch, process, folder, operation)) from None
                raise
            if state != "READY":
                raise WaitForComfy(state)
        if not process["creation_date"] or creation_date(process["pid"]) != process["creation_date"]:
            raise WaitForComfy("SERVICE_IDENTITY_MISMATCH")
        reason = restore_headroom(self.candidates, launch, process, folder, operation,
                                  reservation + RESERVE_MIB,
                                  minimum_ram=MIN_RAM_BYTES if launch["version"] == comfy_h3.VERSION else 0,
                                  peer=peer)
        if reason:
            raise WaitForComfy(reason)

    def initialize(self, workspace, source, request, result, folder):
        store = Workflows(self.jobs.db_uri)
        original = result["story_operation_id"]
        saved = store.get(original)
        if saved["status"] == "UNKNOWN":
            story_id = "yoko-" + digest_json([request["project_id"], request["episode_id"]])[:32]
            with closing(store.connect()) as db:
                prior, revision = store.story_head(db, story_id) or (None, 0)
            draft = source.draft.model_dump(mode="json") | {"story_id": story_id, "revision": revision + 1,
                                                          "source_operation_id": prior}
            saved = self.save_workflow(store, original, {"title": source.draft.story_id, "story_draft": draft,
                                                         "nodes": [], "edges": []})
        if saved["status"] != "SAVED":
            raise ValueError("無法凍結正式劇本")
        digest = digest_json(saved["workflow"]["story_draft"])
        audio = folder / "audio"
        audio.mkdir(exist_ok=True)
        files = {}
        for field, name, maximum in (("soundtrack", "soundtrack.wav", source.draft.total_frames * 4000 + 4096),
                                     ("subtitles", "sound-captions.srt", 128 * 1024)):
            pin = getattr(source.audio, field)
            write_once(audio / name, read_file(workspace, pin.path, maximum, pin.sha256))
            files[name] = pin.sha256
        if source.quality is not None:
            source.quality.verify_media(source, lambda pin, limit: read_file(
                workspace, pin.path, limit, pin.sha256), MAX_BYTES)
            pin = source.quality.dialogue_track
            name = "dialogue.wav"
            write_once(audio / name, read_file(workspace, pin.path, source.draft.total_frames * 4000 + 4096, pin.sha256))
            files[name] = pin.sha256
        audio_receipt = {"story_operation_id": original, "story_sha256": digest,
                          "frames": source.draft.total_frames, "files": files, "source": source.audio.model_dump()}
        if source.quality is not None:
            audio_receipt["caption_style"] = "white-v1"
        write_once(audio / "audio-receipt.json", json.dumps(audio_receipt, sort_keys=True).encode())
        load_sound(audio, {**audio_receipt, "fps": source.draft.fps})
        for key, ref in source.references.items():
            pin = request["references"][key]
            body = read_file(workspace, pin["path"], MAX_BYTES, pin["sha256"])
            self.save_asset(result["reference_ids"][key], original, key, ref.rights, ref.generation.model_dump(), body)
        ids = {kind: frozen_id([result["workflow_id"], kind]) for kind in ("script", "board", "video")}
        workflow = {"title": "洋子核准鏡頭", "nodes": [{"id": ids[kind], "kind": kind, "title": kind} for kind in ids],
                    "edges": [{"source": ids[a], "target": ids[b], "input": port, "output": port}
                              for a, b, port in (("script", "board", "script"), ("board", "video", "shots"))]}
        if self.save_workflow(store, result["workflow_id"], workflow)["status"] != "SAVED":
            raise ValueError("無法保存單鏡製片流程")
        result["source_sha256"] = digest
        result["audio_receipt_sha256"] = digest_json(audio_receipt)

    @staticmethod
    def save_workflow(store, operation, payload):
        return store.save(SaveWorkflow.model_validate_json(json.dumps({
            "operation_id": operation, "workflow": {"version": 1, **payload}})))

    def save_asset(self, operation, original, slot, rights, generation, body, *, candidate=None):
        saved = self.jobs.story_production.save(StoryAssetUpload.model_validate_json(json.dumps({
            "operation_id": operation, "story_operation_id": original, "slot": slot, "replaces": None,
            "rights": rights, "local_use_confirmed": True, "generation": generation,
            "content": b64encode(body).decode(),
        })), candidate=candidate)
        if saved["status"] != "SAVED":
            raise ValueError(f"採用的 {slot} 素材無法保存")

    def frame(self, request, result, source, shot, edge, launch, prototype, folder, config, peer=None):
        pin = result["shots"][shot.number - 1]["frames"][edge]
        operation = pin["candidate_id"]
        receipt = self.candidates.get(operation)
        status = receipt["status"]
        slot = f"shot-{shot.number:02}-{edge}"
        original = result["story_operation_id"]
        input_dir = Path(launch["session"]) / "input"
        if status == "READY_FOR_REVIEW":
            candidate, body = self.candidates.reviewed_bytes(operation)
            self.save_asset(pin["asset_operation_id"], original, slot, "凍結已授權素材的本機衍生圖",
                            {"engine": "Comfy", "evidence": operation}, body, candidate=candidate)
            pin["status"] = "SAVED"
            return True
        if status == "NOT_FOUND":
            memory = config.keyframe_reservation_mib
            large = any(node["class_type"] == "EmptyFlux2LatentImage" and node["inputs"]["height"] == 2560
                        for node in prototype.values())
            budget = 540 if large else 240
            self.ready(request, launch, folder, operation, memory, budget, config.managed_recycle, peer)
            refs = keyframe_slots(shot)
            anchors = []
            for ref in refs:
                approved = self.jobs.story_production.get(result["reference_ids"][ref])
                anchors.append({"slot": ref, "asset_operation_id": approved["operation_id"],
                                "sha256": approved["asset"]["sha256"], "media_type": approved["asset"]["media_type"]})
            graph = keyframe_graph(prototype, refs, source.keyframes[slot], UUID(operation).int % 2**53,
                                   f"ls5ref_{UUID(operation).hex}")
            dims, = (node["inputs"] for node in graph.values() if node["class_type"] == "EmptyFlux2LatentImage")
            output, = (key for key, node in graph.items() if node["class_type"] == "SaveImage")
            approval = ImageApproval.model_validate_json(json.dumps({
                "operation_id": operation, "story_operation_id": original, "source_sha256": result["source_sha256"],
                "graph_sha256": "0" * 64, "slot": slot, "output_node_id": output, "width": dims["width"],
                "height": dims["height"], "port": launch["port"], "comfyui_version": launch["version"],
                "requested_mib": memory, "timeout_seconds": budget, "variant": "keyframe",
                "shot_number": shot.number, "shot_anchors": anchors,
            }))
            with TemporaryDirectory(dir=folder) as temporary:
                staged = Path(temporary) / "staged"
                self.candidates.bind_edit(approval, {"prompt": graph, "required_anchor_slots": refs}, input_dir, staged)
                receipt = submit_locked(self.candidates, ImageApproval.model_validate_json(
                    (staged / "approval.json").read_bytes()), json.loads((staged / "workflow.json").read_bytes()),
                    input_dir, folder)
            if receipt["status"] == "BLOCKED":
                raise WaitForComfy(receipt.get("reason", "IMAGE_BLOCKED"))
        elif status in {"FAILED", "CANCELLED", "OUTPUT_REJECTED", "CONFLICT"}:
            raise ValueError(f"{slot} 原任務狀態 {status}")
        else:
            receipt = self.candidates.reconcile(operation)
        pin["status"] = receipt["status"]
        return False

    def shot_voice(self, folder, shot, frames, audio_receipt_sha256):
        audio = folder / "audio"
        proof = json.loads(bounded_read(audio / "audio-receipt.json", 128 * 1024))
        if digest_json(proof) != audio_receipt_sha256:
            raise ValueError("原對白收據已變更")
        if "dialogue.wav" not in proof["files"] or not shot.dialogue:
            return None
        body = bounded_read(audio / "dialogue.wav", proof["frames"] * 4000 + 4096)
        if sha256(body).hexdigest() != proof["files"]["dialogue.wav"]:
            raise ValueError(f"第 {shot.number} 鏡原對白雜湊已變更")
        clip = pcm(body, "獨立對白")[shot.start_frame * 4000:shot.end_frame * 4000]
        buffer = BytesIO()
        with wave.open(buffer, "wb") as out:
            out.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            out.writeframes(clip.ljust(frames * 4000, b"\0"))
        return buffer.getvalue()

    def video(self, request, result, shot, operation, launch, prototype, folder, config, route, peer=None):
        needed = shot.end_frame - shot.start_frame
        frames = comfy_h3.native_length(needed) if route else ((needed + 6) // 8) * 8 + 1
        job = self.jobs.get(operation, verify_artifacts=False)
        if job["status"] == "UNKNOWN":
            voice = self.shot_voice(folder, shot, frames, result["audio_receipt_sha256"])
            voice_sha = sha256(voice).hexdigest() if voice else None
            job = self.jobs.admit(operation, result["workflow_id"], story_operation_id=result["story_operation_id"],
                                  story_trial_shot=shot.number, story_video_route=route, story_dialogue_sha256=voice_sha)
        if job["status"] not in {"QUEUED", "COMPLETED"}:
            raise ValueError(f"第 {shot.number} 鏡原工作狀態 {job['status']}")
        node, = (item["id"] for item in job["snapshot"]["workflow"]["nodes"] if item["kind"] == "video")
        job, attempt = video_attempt(self.jobs, operation, node)
        if attempt is None:
            if sum(item["status"] == "SUCCEEDED" for item in job.get("node_attempts", ())) < 2:
                return None
            frozen_route = job["snapshot"]["story_trial"].get("video_route")
            reservation, budget = (comfy_h3.reservation_for(frozen_route), comfy_h3.TIMEOUT) if frozen_route else (9700, 420)
            self.ready(request, launch, folder, operation, reservation, budget, config.managed_recycle, peer=peer)
            runtime = Path(launch["session"])
            with TemporaryDirectory(dir=folder) as temporary:
                staged = Path(temporary) / "staged"
                if route:
                    voice = self.shot_voice(folder, shot, frames, result["audio_receipt_sha256"])
                    stage_h3(self.jobs, operation, staged, runtime / "input", voice=voice)
                else:
                    voice = self.shot_voice(folder, shot, frames, result["audio_receipt_sha256"])
                    graph = deepcopy(prototype)
                    for item in graph.values():
                        if item["class_type"] == "RandomNoise":
                            item["inputs"]["noise_seed"] = UUID(operation).int % 2**53
                    stage(self.jobs, operation, graph, staged, runtime / "input", launch["port"], frames, reservation, voice=voice)
                approval = LocalApproval.model_validate_json((staged / "approval.json").read_bytes())
                registered = register_approval(self.jobs, approval, json.loads((staged / "workflow.json").read_bytes()),
                                               expected_revision=job["revision"])
                if registered["status"] != "REGISTERED":
                    raise ValueError("原影片工作流註冊失敗")
                holder = start_lock(self.data, runtime, staged, folder, operation, guard_owner=True)
                try:
                    reply = submit_registered(self.jobs, self.candidates.guard, operation, node,
                                              BrowserDispatch(revision=registered["revision"], attempt=1))
                finally:
                    _, original_attempt = video_attempt(self.jobs, operation, node)
                    if original_attempt is None and holder.poll() is None:
                        holder.terminate()
                if reply["status"] == "BLOCKED":
                    raise WaitForComfy(reply.get("reason", "VIDEO_BLOCKED"))
            return None
        provider = attempt["provider_job_id"]
        if attempt["status"] == "PROVIDER_COMPLETED":
            verification = run_video_verification(self.jobs, operation, provider)
            if verification["status"] == "SUCCEEDED":
                return provider
            reason = verification.get("reason", "VERIFICATION_FAILED")
            if reason in {"QUIET_HOURS", "VERIFICATION_BUSY", "VERIFIER_UNAVAILABLE", "DISK_SPACE_LIMIT"}:
                raise WaitForComfy(reason)
            raise ValueError(f"第 {shot.number} 鏡原片驗證未通過：{reason}")
        if attempt["status"] == "SUCCEEDED":
            return provider
        if attempt["status"] in {"FAILED", "CANCELLED"}:
            raise ValueError(f"第 {shot.number} 鏡原 Comfy 任務 {attempt['status']}")
        return None

    def review_gate(self, workspace, request, result, stage, evidence, checks):
        binding = digest_json({"recipe": request["source"]["sha256"], "profile": request["profile_sha256"],
                               "operation": result["operation_id"], "evidence": evidence, "checks": checks})
        filename = f'{stage}-{result["operation_id"]}.json'
        result["review_gate"] = {"stage": stage, "binding_sha256": binding, "evidence": evidence,
                                 "required_checks": checks, "path": f"ls5/reviews/{filename}"}
        review_dir = workspace / "ls5" / "reviews"
        if not review_dir.exists():
            return False
        try:
            raw = read_file(workspace, result["review_gate"]["path"], 64 * 1024)
        except FileNotFoundError:
            return False
        receipt = json.loads(raw)
        if receipt.get("binding_sha256") != binding:
            raise ValueError("人工驗片收據對應另一版，請依目前原操作及產物重驗")
        if receipt.get("passed") is False:
            raise ValueError("人工退回，上列原操作保留；修正後登記新製片版本")
        if (receipt.get("passed") is not True or not str(receipt.get("reviewer", "")).strip()
                or sorted(receipt.get("checks", [])) != sorted(checks)):
            raise ValueError("人工驗片收據缺少審片者或未涵蓋全部檢查")
        result[f"{stage}_review_sha256"] = sha256(raw).hexdigest()
        result.pop("review_gate")
        return True

    def automatic_pilot(self, source, result, shots, checks_spec):
        from story_cut import conform_indices

        evidence = []
        for shot in shots:
            number = shot["shot"]
            used = shot["used_frames"]
            offset = shot["start_frame"]
            checks = [dict(entry) for entry in checks_spec if offset <= entry["frame"] < shot["end_frame"]]
            if not checks:
                result.update(reason=f"Pilot shot {number} has no local quality checks",
                              review_timecodes_ms=[offset * 1000 // source.draft.fps])
                return "PREVIEW_NEEDS_REVIEW"
            mapping = (conform_indices(shot["source_spec"]["frames"], used)
                       if "conform_index_sha256" in shot else range(used))
            timecodes = [entry["frame"] * 1000 // source.draft.fps for entry in checks]
            for entry in checks:
                entry["frame"] = mapping[entry["frame"] - offset]
            operation = child_id(result["operation_id"], f"pilot-vision:{number}")
            spec = VisionBatch.model_validate_json(json.dumps({
                "operation_id": operation, "policy": "two_stage", "cpu": self.finishes.refinement_cpu,
                "media": {"source": {"kind": "clip", "workflow_id": shot["operation_id"],
                                     "provider_job_id": shot["provider_job_id"]}, "checks": checks},
            }))
            reviewed = read_batch(self.data, operation)
            if reviewed["status"] == "UNKNOWN":
                reviewed = self.finishes.vision.submit(spec)
            if reviewed["status"] in VISION_PENDING:
                return "WAITING_FOR_PILOT_VISION"
            supplemental = None
            if reviewed["status"] == "REVIEW_READY":
                self.finishes.require_vision_request(spec)
                if reviewed["review"]["disposition"] == "REVIEW_REQUIRED":
                    raw = read_recheck(self.data / "story-runs" / result["operation_id"], operation)
                    supplemental = verified_recheck(self.jobs, result["operation_id"], number, spec,
                                                   shot["source_sha256"], raw)
            if (reviewed["status"] != "REVIEW_READY"
                    or (reviewed["review"]["disposition"] != "NO_FLAG" and supplemental is None)):
                result.update(reason=f"Pilot shot {number} needs local review",
                              pilot_vision_operation_id=operation, review_timecodes_ms=timecodes)
                return "PREVIEW_NEEDS_REVIEW"
            entry = {"shot": number, "operation_id": operation,
                     "source_sha256": shot["source_sha256"], "review": reviewed["review"]}
            if supplemental is not None:
                entry["supplemental"] = supplemental
                result.setdefault("pilot_rechecks", {})[operation] = supplemental
                if result.get("pilot_vision_operation_id") == operation:
                    result.pop("pilot_vision_operation_id", None)
                    result.pop("review_timecodes_ms", None)
            evidence.append(entry)
        result["pilot_review_sha256"] = digest_json(evidence)
        result["pilot_vision_operation_ids"] = [entry["operation_id"] for entry in evidence]
        result.pop("pilot_vision_operation_id", None)
        result.pop("review_timecodes_ms", None)
        return "PASS"

    def produce(self, request, result, folder):
        automatic = request.get("automatic_review", False)
        finish_id = result["finish_operation_id"]
        finish = self.finishes.get(finish_id)
        if finish["status"] not in {"UNKNOWN", "WAITING_FOR_APPROVED_RETAKE"}:
            result["delivery"] = finish
            if finish["status"] in {"READY_FOR_DELIVERY", "WAITING_FOR_HUMAN_REVIEW"} and finish.get("requires_human"):
                numbers = [item["shot"] for item in result["shots"]]
                checks = [f"shot-{n}" for n in numbers] + [f"cut-{n}-{n+1}" for n in numbers[:-1]]
                checks += ["continuity", "dialogue-sync", "mix", "subtitle-light", "subtitle-dark", "vlc", "phone"]
                if not self.review_gate(Path(request["workspace"]), request, result, "delivery",
                                        {"review_operation_id": finish["review_operation_id"],
                                         "bundle_sha256": finish["bundle_sha256"]}, checks):
                    result["preview_review_operation_id"] = finish["review_operation_id"]
                    return "WAITING_FOR_HUMAN_REVIEW"
                finish = self.finishes.approve_human(finish_id, finish["bundle_sha256"],
                                                    result["delivery_review_sha256"])
            result["delivery"] = finish
            if finish["status"] == "WAITING_FOR_LOCAL_INPUT":
                if finish.get("reason"):
                    result["reason"] = finish["reason"]
                return "WAITING_FOR_LOCAL_INPUT"
            return finish["status"] if finish["status"] in {"READY_FOR_DELIVERY", "PREVIEW_NEEDS_REVIEW", "BLOCKED"} else "FINISHING"
        if "source_sha256" in result and finish["status"] == "UNKNOWN":
            first = next((pin for shot in result["shots"] for pin in shot["frames"].values()
                          if pin.get("status") != "SAVED"), None)
            if first and self.candidates.get(first["candidate_id"])["status"] in OBSERVING:
                first["status"] = self.candidates.reconcile(first["candidate_id"])["status"]
                if first["status"] in OBSERVING:
                    return "GENERATING_KEYFRAMES"
        gate = result.get("review_gate")
        if gate and gate["stage"] == "pilot" and not (Path(request["workspace"]) / gate["path"]).exists():
            return "WAITING_FOR_PILOT_REVIEW"
        workspace, source = self.checked_source(request)
        if "source_sha256" not in result:
            self.initialize(workspace, source, request, result, folder)
        config, launch, h3, image, video = self.templates(request)
        if source.video_routes and h3 is None:
            raise ValueError("本機核准設定缺少 H3 專用工作區")
        if source.quality is not None:
            weights = profile_weights(source, launch, h3, image, video)
            existing = result.get("weight_fingerprints")
            if existing is None and quiet_hours(time(), 180):
                raise WaitForComfy("QUIET_HOURS")
            result["weight_fingerprints"] = check_weight_seal(weights, existing)
        if finish["status"] == "WAITING_FOR_APPROVED_RETAKE":
            result["delivery"] = finish
            for number in finish["missing_shots"]:
                shot = source.draft.shots[number - 1]
                current = result["shots"][number - 1]
                if "retake_provider_job_id" not in current:
                    route = source.video_routes.get(str(number))
                    if route and not automatic:
                        return "WAITING_FOR_APPROVED_RETAKE"
                    provider = self.video(request, result, shot, current["retake_id"], h3 if route else launch,
                                          video, folder, config, route, peer=launch if route else h3)
                    if provider is None:
                        return "GENERATING_SHOTS"
                    current["retake_provider_job_id"] = provider
            return "FINISHING"
        shots = source.draft.shots
        pilot = source.quality is not None and "pilot_review_sha256" not in result
        if pilot:
            shots = [shots[number - 1] for number in source.quality.pilot_shots]
        for shot in shots:
            for edge in ("start", "end"):
                pin = result["shots"][shot.number - 1]["frames"][edge]
                if pin.get("status") != "SAVED" and not self.frame(
                        request, result, source, shot, edge, launch, image, folder, config, peer=h3):
                    return "GENERATING_KEYFRAMES"
        for shot in shots:
            current = result["shots"][shot.number - 1]
            if "provider_job_id" not in current:
                route = source.video_routes.get(str(shot.number))
                provider = self.video(request, result, shot, current["operation_id"], h3 if route else launch,
                                      video, folder, config, route, peer=launch if route else h3)
                if provider is None:
                    return "GENERATING_SHOTS"
                current["provider_job_id"] = provider
        if pilot:
            keys = ("shot", "operation_id", "provider_job_id")
            selected = [{key: result["shots"][shot.number - 1][key] for key in keys} for shot in shots]
            selection = Cut.model_validate_json(json.dumps({
                "story_operation_id": result["story_operation_id"], "selected": selected,
            }))
            report = check(self.data, selection)
            evidence = [shot for shot in report["shots"] if shot["shot"] in source.quality.pilot_shots]
            if any(shot["status"] != "READY" for shot in evidence) or len(evidence) != len(shots):
                raise ValueError("試鏡原片有缺件、版本不符或無法完整解碼")
            preview = guarded_pilot(self.data, folder / "pilot", folder / "audio", report,
                                    source.quality.dialogue, result["operation_id"], automatic=automatic)
            if preview.get("reason"):
                raise WaitForComfy(preview["reason"])
            if preview["files"] is None:
                raise WaitForComfy("QUIET_HOURS")
            result["pilot_preview_dir"] = str(folder / "pilot")
            if automatic:
                raw_proof = bounded_read(folder / "pilot" / "receipt.json", 64 * 1024)
                proof_hash = sha256(raw_proof).hexdigest()
                if result.setdefault("pilot_preview_receipt_sha256", proof_hash) != proof_hash:
                    raise ValueError("The automatic pilot receipt changed")
                technical = json.loads(raw_proof)["technical"]
                freezes = [[point + record["start_frame"] * 1000 // report["fps"] for point in interval]
                           for record in technical for interval in record["checks"]["suspected_freeze_intervals_ms"]]
                if freezes:
                    result.update(reason="Pilot preview contains suspected freezes",
                                  suspected_freeze_intervals_ms=freezes,
                                  review_timecodes_ms=[start for start, _ in freezes])
                    return "PREVIEW_NEEDS_REVIEW"
                state = self.automatic_pilot(source, result, evidence, request["quality_checks"])
                if state != "PASS":
                    return state
                return "GENERATING_KEYFRAMES"
            if not self.review_gate(workspace, request, result, "pilot",
                                    {"shots": evidence, "previews": preview["files"]},
                                    ["identity", "speech", "prop-contact", "continuity"]):
                return "WAITING_FOR_PILOT_REVIEW"
            return "GENERATING_KEYFRAMES"
        original = result["story_operation_id"]
        cut = self.finishes.cuts.save(SaveCut.model_validate_json(json.dumps({
            "operation_id": result["cut_operation_id"], "story_operation_id": original, "replaces": None,
            "selected": [{key: item[key] for key in ("shot", "operation_id", "provider_job_id")} for item in result["shots"]],
        })))
        if cut["status"] != "SAVED" or cut["preflight"]["status"] != "CUT_READY":
            raise ValueError("新作品的原片未通過選片核對")
        finish = self.finishes.submit(FinishRequest.model_validate_json(json.dumps({
            "operation_id": finish_id, "cut_operation_id": cut["operation_id"],
            "audio_dir": (folder / "audio").relative_to(self.data).as_posix(),
            "audio_receipt_sha256": result["audio_receipt_sha256"],
            "checks": (request["quality_checks"] if automatic else
                       [item.model_dump(mode="json") for item in source.checks]),
            **({"automatic_review": True} if automatic else
               {"requires_human": True} if source.quality is not None else {}),
        })))
        if finish["operation_id"] != finish_id:
            raise ValueError("交付收據識別與原製片不符")
        return "FINISHING"

