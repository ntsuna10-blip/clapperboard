"""Minimal production entry: job spec -> verified inputs -> MP4 + cover -> QC -> receipt.

Stages are idempotent: each stage records an input digest and output hashes in
<run>/state.json; re-running skips stages whose digest and outputs still match.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from clapperboard import headless, integrity
from clapperboard.integrity import digest, sha256
from clapperboard.tool_paths import FFMPEG_BIN_RELATIVE, FFMPEG_DIR_ENV, ROOT

FFBIN = Path(os.environ.get(FFMPEG_DIR_ENV, ROOT / FFMPEG_BIN_RELATIVE))
FFMPEG, FFPROBE = FFBIN / "ffmpeg.exe", FFBIN / "ffprobe.exe"


class ProduceError(RuntimeError):
    pass


def check_existing_delivery(directory: Path):
    receipt = directory / "receipt.json"
    if receipt.is_file():
        status = integrity.delivery_status(directory, json.loads(receipt.read_bytes()))
        if status["state"] != "COMPLETED":
            raise ProduceError(status["first_error"])


def write_bytes(path: Path, content: bytes, *, sync=False) -> None:
    handle = NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(handle.name)
    try:
        with handle:
            handle.write(content)
            if sync:
                handle.flush()
                os.fsync(handle.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def write_json(path: Path, obj, *, final_lf=False) -> None:
    text = json.dumps(obj, indent=2, ensure_ascii=False)
    # Visual receipts and ComfyUI graphs have LF bytes and a trailing newline;
    # production receipts have native line endings and no trailing newline.
    content = text + "\n" if final_lf else text.replace("\n", os.linesep)
    write_bytes(path, content.encode("utf-8"))


def _carry_receipt_acceptance(path: Path, receipt: dict) -> None:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return
    try:
        previous = json.loads(raw.decode("utf-8"))
    except ValueError:
        previous = None

    if isinstance(previous, dict) and previous.get("job_id") == receipt["job_id"]:
        acceptance = previous.get("user_acceptance")
        outputs = receipt["outputs"]
        if (
            isinstance(acceptance, dict)
            and acceptance.get("status") == "ACCEPTED"
            and all(
                kind in outputs and acceptance.get(f"{kind}_sha256") == outputs[kind]["sha256"]
                for kind in ("video", "cover")
            )
        ):
            receipt["user_acceptance"] = acceptance
            if "supersedes" in previous:
                receipt["supersedes"] = previous["supersedes"]
            return

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    archived = path.with_name(f"receipt.superseded-{timestamp}-{uuid4().hex}.json")
    write_bytes(archived, raw)
    receipt["supersedes"] = {"path": str(archived), "sha256": hashlib.sha256(raw).hexdigest()}


def run(cmd: list, log: Path) -> str:
    p = subprocess.run([str(c) for c in cmd], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", **headless.options())
    with open(log, "a", encoding="utf-8") as f:
        f.write(f"$ {' '.join(map(str, cmd))}\nheadless={headless.method()}\nexit={p.returncode}\n{p.stderr}\n")
    if p.returncode != 0:
        first = next((l for l in p.stderr.splitlines() if l.strip()), "")
        raise ProduceError(f"{Path(cmd[0]).name} exit {p.returncode}: {first} (log: {log})")
    return p.stdout


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        # Query without sending a signal. Windows os.kill(pid, 0) can terminate it.
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER: no such PID
        try:
            return kernel.WaitForSingleObject(handle, 0) != 0  # WAIT_OBJECT_0: process exited
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _lock_guard(guard) -> None:
    if os.name == "nt":
        import msvcrt

        guard.seek(0)
        msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(guard.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def production_cost(elapsed, *, qualified_seconds, reused_stages=()):
    delivery = {"elapsed_seconds": round(sum(elapsed.values()), 3), "gpu_seconds": 0,
                "peak_vram_mib": 0, "tokens": 0, "retries": 0}
    unknown = dict.fromkeys(delivery)
    return {
        "stages": {name: {"elapsed_seconds": round(duration, 3), "gpu_seconds": 0,
                           "peak_vram_mib": 0, "tokens": 0, "retries": 0,
                           "reused": name in reused_stages} for name, duration in elapsed.items()},
        "delivery": delivery,
        "qualified_seconds": qualified_seconds,
        "qualification": "delivery technical QC",
        "delivery_per_qualified_second": (
            {key: round(delivery[key] / qualified_seconds, 6)
             for key in ("elapsed_seconds", "gpu_seconds", "tokens", "retries")} if qualified_seconds else None),
        "production_per_qualified_second": unknown if qualified_seconds else None,
    }



class Run:
    def __init__(self, job_path: Path, run_dir: Path | None):
        self.job_path = job_path.resolve()
        raw_job = self.job_path.read_bytes()
        self.job = json.loads(raw_job.decode("utf-8"))
        self.job_sha256 = hashlib.sha256(raw_job).hexdigest()
        if self.job.get("schema") != "clapperboard-job/1":
            raise ProduceError(f"unsupported job schema: {self.job.get('schema')}")
        self.dir = (run_dir or ROOT / "runs" / self.job["job_id"]).resolve()
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log = self.dir / "produce.log"
        self.state_path = self.dir / "state.json"
        self.state = {"stages": {}}
        self.elapsed = {}
        self.upstream_cost = {}

    # -- stage bookkeeping -------------------------------------------------
    def done(self, name: str, key: str, output: str) -> bool:
        s = self.state["stages"].get(name)
        if not s or s["input_digest"] != key:
            return False
        expected = s.get("outputs", {}).get(output)
        path = self.dir / output
        return bool(expected) and integrity.verify_file(path, expected)["state"] == "COMPLETED"

    def mark(self, name: str, key: str, outputs: list[str], **extra) -> None:
        self.state["stages"][name] = {
            "input_digest": key,
            "outputs": {p: sha256(self.dir / p) for p in outputs},
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            **extra,
        }
        write_json(self.state_path, self.state)

    # -- stages ------------------------------------------------------------
    def frame_count(self) -> int:
        fr = self.job["frames"]
        return len(fr["files"]) * fr["hold"] if "files" in fr else fr["end"] - fr["start"]

    def verify(self) -> dict:
        job = self.job
        spec_path = Path(job["production_spec"]["path"])
        check = integrity.verify_file(spec_path, job["production_spec"]["sha256"])
        if check["reason"]:
            raise ProduceError(f"production spec hash mismatch: {check['reason']}")
        locked = json.loads(spec_path.read_text(encoding="utf-8"))["locked"]
        fr = job["frames"]
        expected = {}
        if fr.get("evidence"):
            ev = json.loads(Path(fr["evidence"]).read_text(encoding="utf-8"))
            expected = {int(x["frame"]): x["sha256"] for x in ev["frames"]}
        if "files" in fr:  # stills reel: each file held for `hold` frames
            items = [(str(p), Path(p)) for p in fr["files"]]
        else:
            items = [(n, Path(fr["dir"]) / fr["pattern"].format(n)) for n in range(fr["start"], fr["end"])]
        frames = []
        for ident, p in items:
            if not p.exists():
                raise ProduceError(f"missing frame {ident}: {p}")
            if ident in expected:
                check = integrity.verify_file(p, expected[ident])
                if check["reason"]:
                    raise ProduceError(f"frame {ident} hash differs from evidence: {check['reason']}")
                h = check["actual_sha256"]
            else:
                h = sha256(p)
            frames.append({"frame": ident, "sha256": h})
        cover = self.job.get("cover")
        cover_sha256 = sha256(self._cover_source()) if cover else None
        appr = job.get("approval")
        if appr:  # human approval must cover exactly these frames and this cover
            if "files" in fr:
                raise ProduceError("approval applies to a frame sequence only")
            m = hashlib.sha256()
            for x in frames:
                m.update(f"{x['frame']:04}:".encode())
                m.update(x["sha256"].encode())
            check = integrity.compare_sha256(fr["dir"], appr.get("frame_manifest_sha256"), m.hexdigest())
            if check["reason"]:
                raise ProduceError(f"畫面與核准時不同（frame manifest 不符），須重新審核後 approve: {check['reason']}")
            if cover and "file" in cover:
                check = integrity.compare_sha256(cover["file"], appr.get("cover_sha256"), cover_sha256)
                if check["reason"]:
                    raise ProduceError(f"封面與核准時不同，須重新審核後 approve: {check['reason']}")
        au = job.get("audio")
        if au:
            check = integrity.verify_file(Path(au["path"]), au["sha256"])
            if check["reason"]:
                raise ProduceError(f"audio hash mismatch: {check['reason']}")
        return {"locked": locked, "frames": frames, "cover_sha256": cover_sha256}

    def encode(self, v: dict) -> str:
        job, locked = self.job, v["locked"]
        fr, au = job["frames"], job.get("audio")
        out = job["outputs"]["video"]
        fps = locked["fps"]
        n = self.frame_count()
        key_src = {"stage": "encode", "frames": v["frames"], "audio": au, "locked": locked, "x264": job.get("x264", {})}
        if "hold" in fr:
            key_src.update(hold=fr["hold"], recipe="loop-trim-concat/1")
        if "plugins" in job:
            key_src["plugins"] = job["plugins"]
        key_src["locked"] = {name: value for name, value in locked.items() if name != "cover"}
        key = self.stage_key(key_src, FFMPEG)
        if self.done("encode", key, out):
            return "skipped"
        tmp = self.dir / (out + ".part.mp4")
        x = job.get("x264", {"preset": "slow", "crf": 16})
        if "files" in fr:  # exact frame counts: each still looped, trimmed to `hold` frames, concatenated
            video_in, parts = [], []
            for i, p in enumerate(fr["files"]):
                video_in += ["-loop", "1", "-framerate", fps, "-i", p]
                parts.append(f"[{i}:v]trim=end_frame={fr['hold']},setpts=PTS-STARTPTS[v{i}]")
            k = len(fr["files"])
            graph = ";".join(parts) + ";" + "".join(f"[v{i}]" for i in range(k)) + f"concat=n={k}:v=1:a=0[v]"
            vmap, amap = ["-filter_complex", graph, "-map", "[v]"], f"{k}:a:0"
        else:
            video_in = ["-framerate", fps, "-start_number", fr["start"], "-i", Path(fr["dir"]) / fr["pattern"].replace("{:04d}", "%04d")]
            vmap, amap = ["-map", "0:v:0"], "1:a:0"
        if au:
            audio_in = ["-ss", f"{au.get('start_frame', fr.get('start', 0)) / fps:.6f}", "-i", au["path"]]
        else:  # silent track keeps the locked container layout (AAC stereo)
            audio_in = ["-f", "lavfi", "-i", f"anullsrc=r={locked['audio_rate']}:cl=stereo"]
        run([FFMPEG, "-hide_banner", "-y", *video_in, *audio_in,
             *vmap, "-map", amap, "-frames:v", n, "-t", f"{n / fps:.6f}",
             "-c:v", "libx264", "-preset", x["preset"], "-crf", x["crf"], "-pix_fmt", locked["pixel_format"],
             "-s", f"{locked['width']}x{locked['height']}", "-r", fps,
             "-c:a", "aac", "-b:a", "256k", "-ar", locked["audio_rate"], "-ac", locked["audio_channels"],
             "-movflags", "+faststart", tmp], self.log)
        os.replace(tmp, self.dir / out)
        self.mark("encode", key, [out])
        return "done"

    def _cover_source(self) -> Path:
        cover, frames = self.job["cover"], self.job["frames"]
        if "file" in cover:
            return Path(cover["file"])
        return Path(frames["dir"]) / frames["pattern"].format(cover["frame"])

    @staticmethod
    def stage_key(inputs, executable, *sources):
        return digest({"inputs": inputs, "engine_sha256": sha256(Path(executable)) if executable else None,
                       "implementation": {file.name: sha256(file)
                                          for file in (Path(__file__), *map(Path, sources))}})

    def _cover_key(self, v: dict, *, legacy=False) -> str:
        key_src = {"stage": "cover", "src": v["cover_sha256"], "locked": v["locked"]["cover"]}
        if self.job["cover"].get("passthrough"):
            key_src["passthrough"] = True
        if "plugins" in self.job:
            key_src["plugins"] = self.job["plugins"]
        if legacy:
            return digest(key_src)
        return self.stage_key(key_src, None if key_src.get("passthrough") else FFMPEG)

    def cover(self, v: dict) -> str:
        c = self.job.get("cover")
        if not c:
            return "not_requested"
        locked = v["locked"]["cover"]
        out = self.job["outputs"]["cover"]
        key = self._cover_key(v)
        if self.done("cover", key, out):
            return "skipped"
        src = self._cover_source()
        w, h = locked["width"], locked["height"]
        tmp = self.dir / (out + ".part.jpg")
        if c.get("passthrough"):  # already the delivered cover (e.g. the approved one): keep its bytes
            shutil.copyfile(src, tmp)
        else:
            run([FFMPEG, "-hide_banner", "-y", "-i", src,
                 "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}",
                 "-q:v", "2", "-frames:v", "1", tmp], self.log)
        os.replace(tmp, self.dir / out)
        self.mark("cover", key, [out])
        return "done"

    def qc(self, v: dict) -> dict:
        try:
            result = self._check_outputs(v)
        except (ProduceError, OSError, ValueError, KeyError, TypeError, IndexError, StopIteration) as exc:
            write_json(self.dir / "technical_qc.json", {"pass": False, "error": str(exc) or type(exc).__name__})
            self.state["stages"].pop("encode", None)
            write_json(self.state_path, self.state)
            raise
        write_json(self.dir / "technical_qc.json", result)
        if not result["pass"]:
            # A failed output must not satisfy the encode stage on the next run.
            self.state["stages"].pop("encode", None)
            write_json(self.state_path, self.state)
            raise ProduceError(f"technical QC failed: {[k for k, ok in result['checks'].items() if not ok]}")
        return result

    def _check_outputs(self, v: dict) -> dict:
        locked, job = v["locked"], self.job
        video = self.dir / job["outputs"]["video"]
        n = self.frame_count()
        run([FFMPEG, "-hide_banner", "-v", "error", "-xerror", "-err_detect", "explode", "-i", video, "-f", "null", "-"], self.log)
        info = json.loads(run([FFPROBE, "-v", "error", "-count_frames", "-show_entries",
                               "stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate,sample_rate,channels,nb_read_frames,duration",
                               "-of", "json", video], self.log))
        vs = next(s for s in info["streams"] if s["codec_type"] == "video")
        aus = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
        checks = {
            "video_codec": vs["codec_name"] == locked["video_codec"],
            "size": (vs["width"], vs["height"]) == (locked["width"], locked["height"]),
            "pixel_format": vs["pix_fmt"] == locked["pixel_format"],
            "fps": vs["r_frame_rate"] == f"{locked['fps']}/1",
            "frames": int(vs["nb_read_frames"]) == n,
            "audio_codec": bool(aus) and aus["codec_name"] == locked["audio_codec"],
            "audio_rate": bool(aus) and int(aus["sample_rate"]) == locked["audio_rate"],
            "audio_channels": bool(aus) and aus["channels"] == locked["audio_channels"],
            "full_decode": True,
        }
        if job.get("final"):  # the delivered film must match the locked length exactly
            dur = n / locked["fps"]
            checks["locked_frames"] = n == locked["frames"]
            checks["video_duration"] = abs(float(vs["duration"]) - dur) <= 0.05
            checks["audio_duration"] = bool(aus) and abs(float(aus["duration"]) - dur) <= 0.05
        if job.get("cover"):
            cinfo = json.loads(run([FFPROBE, "-v", "error", "-show_entries", "stream=width,height,codec_name", "-of", "json",
                                    self.dir / job["outputs"]["cover"]], self.log))["streams"][0]
            checks["cover"] = (cinfo["width"], cinfo["height"], cinfo["codec_name"]) == (
                locked["cover"]["width"], locked["cover"]["height"], "mjpeg")
        return {"pass": all(checks.values()), "checks": checks, "streams": info["streams"]}

    def _output_receipts(self) -> dict:
        outputs = {}
        for kind, filename in self.job["outputs"].items():
            output = self.dir / filename
            try:
                if output.is_file():
                    outputs[kind] = {"path": str(output), "sha256": sha256(output)}
            except OSError:
                if kind not in ("video", "cover"):
                    raise
        return outputs

    def receipt(self, v: dict, stages: dict, qc: dict) -> Path:
        job = self.job
        try:
            commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, encoding="utf-8", errors="replace", **headless.options()).stdout.strip() or None
            dirty = bool(subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "clapperboard"], capture_output=True, text=True, encoding="utf-8", errors="replace", **headless.options()).stdout.strip())
        except OSError:
            commit, dirty = None, None
        rec = {
            "schema": "clapperboard-receipt/1",
            "job_id": job["job_id"],
            "job_sha256": self.job_sha256,
            "work": job.get("work"),
            "operation_id": job.get("operation_id"),
            "scope": job.get("scope"),
            "production_spec": job["production_spec"],
            "inputs": {"frames": {**{k: val for k, val in job["frames"].items() if k != "evidence"},
                                  "evidence": job["frames"].get("evidence"), "count": self.frame_count(),
                                  "digest": digest(v["frames"]), "files_sha256": v["frames"] if "files" in job["frames"] else None},
                       "audio": job.get("audio") or "silent (anullsrc)",
                       "cover_sha256": v.get("cover_sha256")},
            "tools": {"ffmpeg": run([FFMPEG, "-hide_banner", "-version"], self.log).splitlines()[0],
                      "clapperboard_commit": commit, "clapperboard_dirty": dirty},
            "stages": stages,
            "outputs": self._output_receipts(),
            "technical_qc": {"pass": qc["pass"], "checks": qc["checks"]},
            "approval": job.get("approval"),
            "art_review": (f"PASS by {job['approval'].get('reviewer')} (levels: {len(job['approval'].get('status_by_level', {}))})"
                           if job.get("approval") else "PENDING"),
            "user_acceptance": "PENDING",
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        if self.elapsed:
            qualified = (self.frame_count() / v["locked"]["fps"]
                         if job.get("final") and qc["pass"] else None)
            rec["cost"] = production_cost(self.elapsed, qualified_seconds=qualified,
                                          reused_stages=[key for key, state in stages.items() if state == "skipped"])
            if self.upstream_cost:
                rec["cost"]["upstream"] = self.upstream_cost
                measured = [rec["cost"]["delivery"], *self.upstream_cost.values()]
                if qualified:
                    rec["cost"]["measured_per_qualified_second"] = {
                        key: round(sum(row[key] for row in measured) / qualified, 6)
                        for key in ("elapsed_seconds", "gpu_seconds", "tokens", "retries")
                        if all(type(row.get(key)) in (int, float) for row in measured)
                    }
        if "plugins" in job:
            rec["plugins"] = job["plugins"]
        if "director" in job:
            rec["director"] = job["director"]
        if "visual_reference" in job:
            rec["inputs"]["visual_reference"] = job["visual_reference"]
        path = self.dir / "receipt.json"
        _carry_receipt_acceptance(path, rec)
        write_json(path, rec)
        if type(self).receipt is Run.receipt:
            self._archive_receipt(path)
        return path

    @staticmethod
    def _archive_receipt(path: Path) -> None:
        try:
            from clapperboard import delivery
            delivery.archive_receipt(path)
        except Exception:
            pass

    @staticmethod
    def _index_delivery(path: Path, evidence=None, *, take=None) -> None:
        if os.getenv("CLAPPERBOARD_AUTO_KNOWLEDGE") == "0":
            return
        import logging
        from clapperboard import operational_knowledge

        try:
            if take is not None:
                from clapperboard import work

                evidence = {}
                for name in ("render.launch.json", "render_config.json", "image-first.receipt.json"):
                    source = work.external_path(take, name)
                    if source.is_file():
                        evidence[source] = sha256(source)
            operational_knowledge.index_delivery(path, evidence=evidence)
        except (OSError, ValueError, KeyError, TypeError, ProduceError, subprocess.SubprocessError) as exc:
            logging.getLogger(__name__).warning("Could not index the published delivery: %s", exc)

    def _reusable_receipt(self, path: Path, v: dict) -> bool:
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return False
        if not isinstance(saved, dict):
            return False
        inputs = saved.get("inputs") or {}
        acceptance = saved.get("user_acceptance")
        accepted = isinstance(acceptance, dict) and acceptance.get("status") == "ACCEPTED"
        same_inputs = (
            saved.get("job_id") == self.job["job_id"]
            and saved.get("job_sha256") == self.job_sha256
            and isinstance(inputs, dict)
            and isinstance(inputs.get("frames"), dict)
            and inputs["frames"].get("digest") == digest(v["frames"])
        )
        if same_inputs and "cover_sha256" in inputs:
            same_inputs = inputs["cover_sha256"] == v["cover_sha256"]
        elif same_inputs and self.job.get("cover"):
            # Older receipts record the cover input only in the completed cover stage.
            stage = self.state["stages"].get("cover", {})
            same_inputs = stage.get("input_digest") in (self._cover_key(v, legacy=True), self._cover_key(v))
        if not same_inputs:
            if accepted:
                raise ProduceError(f"accepted delivery has different job or inputs: {path}; use a new --run")
            return False

        qc = saved.get("technical_qc")
        if (saved.get("schema") != "clapperboard-receipt/1" or not isinstance(qc, dict)
                or qc.get("pass") is not True or "encode" not in self.state["stages"]):
            return False
        outputs = saved.get("outputs") or {}
        required = {"video", "cover"} if self.job.get("cover") or accepted else {"video"}
        # Bind receipt entries to the outputs of this job before considering reuse.
        present = {k for k, name in self.job["outputs"].items() if (self.dir / name).is_file()}
        paths_match = (isinstance(outputs, dict) and present == outputs.keys() and all(
            isinstance(outputs[k], dict) and outputs[k].get("path") == str(self.dir / self.job["outputs"][k])
            for k in present))
        status = integrity.delivery_status(self.dir, saved)
        if accepted and status["state"] != "COMPLETED":
            raise ProduceError(status["first_error"])
        return (paths_match and required <= outputs.keys() and status["state"] == "COMPLETED"
                and (not accepted or all(acceptance.get(f"{kind}_sha256") == outputs[kind]["sha256"]
                                         for kind in required)))

    def _claim_lock(self, lock: Path) -> None:
        try:
            pid = int(lock.read_text(encoding="ascii"))
        except FileNotFoundError:
            pass
        except ValueError as exc:
            raise ProduceError(f"run lock has an unreadable PID: {lock}") from exc
        else:
            if not 0 < pid < 2**31:
                raise ProduceError(f"run lock has an invalid PID: {lock}")
            if _pid_alive(pid):
                raise ProduceError(f"run is locked by another process (PID {pid}): {lock}")
            with self.log.open("a", encoding="utf-8") as log:
                log.write(f"Recovered stale lock for PID {pid}\n")
        write_json(lock, os.getpid())

    def produce(self) -> Path:
        lock = self.dir / ".lock"
        # Keep the guard file so concurrent callers always lock the same file.
        with (self.dir / ".lock.guard").open("a+b") as guard:
            try:
                _lock_guard(guard)
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                raise ProduceError(f"run is locked by another process: {lock}") from exc
            self._claim_lock(lock)
            try:
                self.state = (json.loads(self.state_path.read_bytes())
                              if self.state_path.exists() else {"stages": {}})
                started = time.monotonic()
                v = self.verify()
                self.elapsed = {"verify": time.monotonic() - started}
                path = self.dir / "receipt.json"
                if self._reusable_receipt(path, v):
                    return path
                stages = {"verify": "done"}
                for stage in ("encode", "cover"):
                    started = time.monotonic()
                    stages[stage] = getattr(self, stage)(v)
                    self.elapsed[stage] = time.monotonic() - started
                started = time.monotonic()
                qc = self.qc(v)
                self.elapsed["qc"] = time.monotonic() - started
                path = self.receipt(v, stages, qc)
                if type(self).receipt is not Run.receipt:
                    self._archive_receipt(path)
                return path
            except (ProduceError, OSError, ValueError, subprocess.SubprocessError) as exc:
                from clapperboard import operational_knowledge

                operational_knowledge.note_failure("produce", exc, work_id=self.job.get("work"))
                raise
            finally:
                lock.unlink(missing_ok=True)


WORK_STAGES = ("direct", "pilot", "review", "render", "deliver")


def produce_work(work_id, take, stage, update, *, music=None):
    """Run the existing production stages for a Studio or CLI take."""
    from clapperboard import assemble, diagnose, director, director_receipts, image_first, pilot_visibility, plugins, shot_review, work

    def review_pilot():
        spec = work.manifest(work_id)
        run = work.run_dir(work_id, take)
        config = work.renderer_config(run, spec)
        renderer = config["plugins"]["renderer"]
        needs_gate = pilot_visibility.required(pilot_visibility.pinned_plan(renderer))
        if needs_gate and not diagnose.probe_image_analysis()["available"]:
            raise ProduceError("試拍審查需要 NumPy 與 Pillow。請使用含影像分析元件的安裝包，或安裝拍板的 [analysis] 選配。")
        verdicts = pilot_visibility.review(work_id, take) if needs_gate else {}
        for shot in renderer["shots"]:
            name = shot["id"]
            if needs_gate and not verdicts.get(name, {}).get("accepted"):
                reason = verdicts.get(name, {}).get("vision", {}).get("reason", "主體可見度未達要求")
                raise ProduceError(f"鏡頭 {name} 需要修改：{reason}")
            if shot_review.accepted(run, config, work_id, take, name):
                continue
            evidence = verdicts.get(name, {}).get("receipt")
            decision = director_receipts.load(work_id, evidence) if evidence else None
            provider = (decision or {}).get("report", {}).get("provenance", {}).get("name")
            if not provider:
                raise ProduceError(f"鏡頭 {name} 尚未採納，請在 Studio 審閱試拍。")
            shot_review.review(work_id, take, name, provider, "adopt",
                               note=f"試拍覆審收據 {evidence}", respect_lock=True)

    start = WORK_STAGES.index(stage)
    if start == 0:
        update("direct")
        spec = work.manifest(work_id)
        if work.renderer_name(spec) != plugins.STORYBOARD:
            result = director.direct(work_id, timeout=180)
            if work.renderer_name(work.manifest(work_id)) != plugins.STORYBOARD:
                raise ProduceError(result.get("error") or "AI 導演尚未完成分鏡。")
    if start <= 2:
        spec = work.manifest(work_id)
        if spec.get("continuity_review_required"):
            from clapperboard import theater_semantics

            theater_semantics.prepare_props(work_id)
            theater_semantics.generation_props(work_id, spec=spec)
        update("pilot" if start <= 1 else "review")
        image_first_take = image_first.prepare_production(work_id, take)
        if start <= 1 and not image_first_take:
            work.pilot(work_id, take)
        update("review")
        if not image_first_take:
            review_pilot()
    if start <= 3:
        update("render")
        current = work.status(work_id, take)
        if current["state"] != "REVIEW_REQUIRED" and not current.get("pid"):
            work.render(work_id, take)
        while True:
            current = work.status(work_id, take)
            if current["state"] == "REVIEW_REQUIRED":
                break
            if current["state"] not in {"RUNNING", "QUEUED"} or not current.get("pid"):
                raise ProduceError(current.get("first_error") or f"渲染已停止（{current['state']}）")
            update("render", frames=current.get("progress", {}).get("frames"), queued=current["state"] == "QUEUED")
            time.sleep(2)
    update("deliver")
    motion_reviews = image_first.review_production(work_id, take)
    report, cut, pins = assemble.prepare_shots(work_id, take, music, None)
    if not report["ready"]:
        pending = [f"{row['id']}：{row.get('issue') or row['status']}" for row in report["shots"]
                   if row["status"] != "APPROVED"]
        raise ProduceError("有鏡頭尚未通過交付檢查：" + "、".join(pending))
    if motion_reviews:
        evidence = cut.setdefault("director", {}).setdefault("motion_reviews", {})
        for shot, key in motion_reviews.items():
            path = director_receipts.attempt_directory(work_id, key) / "receipt.json"
            checksum = sha256(path)
            if not director_receipts.load(work_id, key) or sha256(path) != checksum:
                raise ProduceError(f"鏡頭 {shot} 的動態覆審收據已變更。請重新審閱後交付。")
            evidence[shot] = {"key": key, "sha256": checksum}
            pins[path] = checksum
    return assemble.deliver(work_id, cut, pins)


def main(argv=None, *, delegated_commands=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(
        prog="clapperboard", description="拍板製片命令",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="以 clapperboard COMMAND --help 查詢用法。也可用 python -m clapperboard 呼叫。",
    )
    if delegated_commands:
        ap.epilog += (
            "\n自動化輸出：clapperboard --json COMMAND [ARGS]，沿用原退出碼。"
            "\nJSON 結果寫到 stdout，失敗時附 trace_id 與本機追溯收據路徑。"
            "\nStudio 在 stderr 即時送出 ready 事件。audit 與 diagnose 的既有 --json 格式保留。"
            "\n用 -V 或 --version 查版本及 Git commit。"
            "\n\n本機安裝、更新與回滾（Python 3.10 以上）"
            "\n  開發安裝    python -m pip install -e ."
            "\n  建 wheel    python -m pip wheel . --no-deps -w dist/"
            "\n  建環境      python -m venv .release-venv"
            "\n  首次安裝    .release-venv/Scripts/python.exe -m pip install <wheel>"
            "\n  更新或回滾  .release-venv/Scripts/python.exe -m pip install --force-reinstall <新或舊 wheel>"
            "\n  校驗        比對 dist/SHA256SUMS.txt，安裝後用 clapperboard doctor 驗證。"
        )
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")
    p = sub.add_parser(
        "produce", help="依工作規格產出影片、封面與收據",
        description="驗證輸入、編碼、製作封面並執行技術 QC。已驗證的階段可接續，收據寫入輸出目錄。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "production_spec 提供 path 和 sha256，規格中的 locked 定義成片參數。\n"
            "frames 用 {dir,pattern,start,end} 指定連續序列（不含 end，可附 evidence），\n"
            "或用 {files,hold} 依序播放靜幀，每張停留 hold 幀。\n"
            "audio 用 {path,sha256,start_frame} 指定音軌（start_frame 可省略），省略 audio 時產生靜音 AAC。\n"
            "outputs.video 指定輸出檔名，cover 可指定 frame 或 file，並在 outputs.cover 給檔名。\n"
            "final=true 會檢查鎖定片長；QC 寫入 technical_qc.json，失敗會使編碼階段失效。\n"
            "成功收據為 receipt.json（clapperboard-receipt/1）。"
        ),
    )
    p.add_argument("job", type=Path, help="clapperboard-job/1 的 JSON 規格，例如 jobs/ 下的工作規格")
    p.add_argument("--run", type=Path, default=None, help="輸出目錄（預設 runs/<job_id>）")
    q = sub.add_parser(
        "new", help="建立作品規格與空分鏡",
        description="建立 works/<work>/work.json 與 storyboard.json。作品識別名稱的連字號會映射為目錄底線。",
        epilog='例：clapperboard new second-film --premise "一座城在午夜失去影子" --duration 2 --size 320x180 --fps 24',
    )
    q.add_argument("work", help="新作品識別名稱")
    q.add_argument("--premise", required=True, help="一句話題材")
    q.add_argument("--duration", required=True, help="片長（秒）")
    q.add_argument("--size", required=True, help="畫幅像素（WIDTHxHEIGHT）")
    q.add_argument("--fps", type=int, required=True, help="每秒影格數")
    q.add_argument("--director", help="主導演供應者（省略時採用新作品預設路由）")
    q.add_argument("--local-files", action="store_true", help="將作品源碼寫到 runs/works 目錄")
    direct_parser = sub.add_parser(
        "direct", help="將題材建成可試拍的 Blender 場景",
        description="建景後用 pilot WORK --take TAKE 試拍。省略題材時沿用作品設定。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "用 director use WORK PROVIDER 切換導演。\n"
            "首次建景時，作品目錄的 scene-assets.json 可依物件 ID 替換素材，例如\n"
            '  {"subject":{"path":"assets/prop.blend","collection":"Prop","source":"自製","license":"自有"}}\n'
            "以 object 代替 collection 可只載入一件物件。先封裝貼圖並將連結資料本地化。"
        ),
    )
    direct_parser.set_defaults(cmd="direct")
    direct_parser.add_argument("work")
    direct_parser.add_argument("text", nargs="?", help="一句話題材，或搭配 --shot 的修改指示")
    direct_parser.add_argument("--endpoint", nargs="?", const="default", help="使用本機 Basalt，僅接受 loopback")
    direct_parser.add_argument("--timeout", type=int, default=30, choices=range(1, 181), metavar="1～180",
                               help="每次模型請求逾時秒數（預設 %(default)s）")
    direct_parser.add_argument("--library", type=Path, help="視覺知識索引目錄")
    direct_parser.add_argument("--shot", help="只重寫指定的未鎖定鏡頭")
    direct_parser.add_argument("--evidence-take", help="單鏡修訂時沿用指定試拍的已驗證幾何證據")
    direct_parser.add_argument("--note", default="", help="單鏡修改指示")
    direct_parser.add_argument("--adopted-plan", type=Path, help="用已核准的場景計畫建景，略過導演供應者")
    direct_parser.add_argument("--art-recovery", type=Path, help="依已採納的回收收據請主導演合併設計分鏡與定錨")
    direct_parser.add_argument("--fit-director-evidence", type=Path, help="離線擬合既存導演分鏡，保留藝術語義")
    direct_parser.add_argument("--fit-visibility", type=Path, help="依指定試拍、具名主體與量測門檻擬合未鎖定鏡頭")
    direct_parser.add_argument("--refresh-art", action="store_true", help="更新已建場景的藝術方向，保留鏡頭構圖")
    direct_parser.add_argument("--allow-fallback", action="store_true", help="明確允許此次使用離線模板")
    take_commands = (
        ("pilot", "建立或接續試拍 take，輸出接觸表與審閱片收據"),
        ("render", "背景啟動完整渲染，重跑同一命令即可接續"),
        ("status", "查看 take 階段、渲染進度、首個錯誤與可用的 Cycles 剩餘估計"),
        ("cancel", "停止背景渲染，可用 render 接續"),
        ("review", "輸出 AI 預審所需的逐級接觸表清單"),
        ("approve", "人工審閱後綁定畫面與封面雜湊"),
        ("deliver", "核准後交付成片 MP4、封面、技術 QC 與收據"),
    )
    for name, description in take_commands:
        epilog = {
            "pilot": "修訂後可另開 take，並以 --assets-from 沿用已驗證素材。",
            "render": (
                "無製片腳本的 Blender 作品在 work.json 設定\n"
                '  "production":{"renderer":"blender-storyboard","scene":"scene.blend"}\n'
                "分鏡 shots 依成片順序填 id、camera 或 marker，以及含首尾的 start_frame、end_frame。\n"
                "合計幀數須符合鎖定片長。Blender 路徑取自 config/tools.json。\n"
                '可設 "render_quality":{"samples":32,"denoise":true,"device":"AUTO"}。場景計畫優先，\n'
                "Cycles AUTO 依序試 RTX OptiX、CUDA、CPU。作品腳本可讀 CLAPPERBOARD_BLENDER_BACKGROUND_ARG。\n"
                "外部 renderer 的交付契約見 python -m pydoc clapperboard.plugins。"
            ),
            "review": "將輸出的 JSON 傳給 ai-review run --inputs INPUTS.json 執行 AI 預審。",
            "approve": (
                "先在 take 的 review/visual_review.json 逐級填寫 PASS 並署名。\n"
                '分鏡及外部 renderer 填 {"reviewer":"姓名","status_by_level":{"film":"PASS"}}。'
            ),
            "deliver": "畫面或封面若不符合核准的雜湊，交付會拒絕。",
        }.get(name)
        q = sub.add_parser(name, help=description, description=description, epilog=epilog,
                           formatter_class=argparse.RawDescriptionHelpFormatter)
        if name == "status":
            q.add_argument("work", nargs="?", help="作品識別名稱")
            q.add_argument("--run", type=Path, help="直接指定 run 收據目錄")
        else:
            q.add_argument("work", help="作品識別名稱")
        q.add_argument("--take", required=name != "status", help="take 識別名稱，例如 take-002")
        if name == "pilot":
            q.add_argument("--image-first", action="store_true", help="依已採納的錨點與場景計畫渲染控制畫面及 Klein 候選")
            q.add_argument("--assets-from", default=None, help="沿用哪個 take 的素材（預設最新一個）")
            q.add_argument("--retain-from", help="保留指定鏡頭的來源試拍 take")
            q.add_argument("--retain-shot", action="append", default=[], help="保留此鏡頭的原場景與試拍，可重複指定")
            q.add_argument("--visual-receipt", type=Path, help="已採納的視覺參考收據")
            q.add_argument("--visual-receipt-sha256", help="核對視覺收據原檔的 SHA-256")
        if name == "render":
            q.add_argument("--from-take", help="沿用其他 take 的已驗證影格")
            q.add_argument("--frames", help="搭配 --from-take 局部重算成片影格 a-b（含首尾）")
        if name == "review":
            q.add_argument("--prepare", action="store_true", required=True, help="只讀取輸入並輸出 JSON 清單")
    for name, (_, _, description) in (delegated_commands or {}).items():
        sub.add_parser(name, help=description)
    args = sys.argv[1:] if argv is None else list(argv)
    # Allow the optional text after --shot as well as before the options.
    a = (direct_parser.parse_intermixed_args(args[1:]) if args[:1] == ["direct"]
         else ap.parse_args(args))
    if delegated_commands and a.cmd in delegated_commands:
        ap.error(f"Place {a.cmd!r} before its arguments")
    from clapperboard.cli_output import identify_command

    identify_command(a.cmd)
    try:
        if a.cmd == "produce":
            path = Run(a.job, a.run).produce()
            rec = json.loads(path.read_text(encoding="utf-8"))
            out = {"receipt": str(path), "stages": rec["stages"], "outputs": rec["outputs"]}
        elif a.cmd == "direct":
            from clapperboard import director

            endpoint = a.endpoint
            if a.text is not None and a.note:
                raise ProduceError("Use either positional text or --note")
            premise = a.text if not a.shot else None
            note = a.text if a.shot and a.text is not None else a.note
            options = {key: True for key in ("refresh_art", "allow_fallback") if getattr(a, key)}
            if a.adopted_plan:
                options["adopted_plan"] = a.adopted_plan
            if a.art_recovery:
                options["art_recovery"] = a.art_recovery
            if a.fit_director_evidence:
                options["fit_director_evidence"] = a.fit_director_evidence
            if a.fit_visibility:
                options["fit_visibility"] = a.fit_visibility
            if a.evidence_take:
                options["evidence_take"] = a.evidence_take
            out = director.direct(a.work, endpoint, a.timeout, a.library, shot=a.shot, note=note, premise=premise,
                                  **options)
        else:
            from clapperboard import work
            if a.cmd == "new":
                out = work.new(a.work, a.premise, a.duration, a.size, a.fps, provider=a.director, local=a.local_files)
            elif a.cmd == "status" and a.run is not None:
                if a.work or a.take:
                    raise ProduceError("請選擇 --run 或 WORK --take TAKE")
                out = work.run_status(a.run)
            elif a.cmd == "status" and not (a.work and a.take):
                raise ProduceError("請指定 --run 或 WORK --take TAKE")
            elif a.cmd == "pilot" and a.image_first:
                from clapperboard import image_first
                if a.assets_from or a.visual_receipt or a.visual_receipt_sha256 or a.retain_from or a.retain_shot:
                    raise ProduceError("--image-first reads the adopted work anchors and scene plan")
                out = image_first.pilot_batch(a.work, a.take)
            else:
                out = (work.pilot(a.work, a.take, a.assets_from, a.visual_receipt, a.visual_receipt_sha256,
                                  retain_from=a.retain_from, retain_shots=a.retain_shot)
                       if a.cmd == "pilot" else
                       work.render(a.work, a.take, a.from_take, a.frames) if a.cmd == "render" else
                       getattr(work, a.cmd)(a.work, a.take))
    except (ProduceError, OSError, KeyError, ValueError, subprocess.SubprocessError) as e:
        if a.cmd != "status":
            from clapperboard import operational_knowledge

            operational_knowledge.note_failure("produce", e, work_id=getattr(a, "work", None))
        print(f"FAILED: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0
