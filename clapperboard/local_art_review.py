"""Pinned local Qwen4 directors and their shared inline vision transport."""
from contextlib import contextmanager, ExitStack
import hashlib
import json
import math
from pathlib import Path
from secrets import token_hex
import re
import socket
import subprocess
import time
from tempfile import TemporaryDirectory
from urllib.request import Request, build_opener, ProxyHandler

from clapperboard import ai_review, context_metrics, gpu, gpu_process, headless, strata_runtime
from clapperboard.produce import FFMPEG, FFPROBE, ProduceError, digest, sha256

REVIEW_SEED = 42


def _image(label, item):
    path = Path(item["path"])
    data = path.read_bytes()
    checksum = hashlib.sha256(data).hexdigest()
    if checksum != item["sha256"]:
        raise ProduceError(f"Review image hash mismatch: {label}")
    ai_review._detect_image_mime(data, path)
    edge = 576 if "time" in item else 1152 if label == "pilot" else 768
    scaled = subprocess.run(
        [str(FFMPEG), "-v", "error", "-xerror", "-i", "pipe:0", "-vf",
         f"scale='min({edge},iw)':'min({edge},ih)':force_original_aspect_ratio=decrease:flags=lanczos",
         "-frames:v", "1", "-c:v", "png", "-threads", "1", "-f", "image2pipe", "pipe:1"],
        input=data, capture_output=True, check=True, **headless.options()).stdout
    part = ai_review.image_url_part(scaled, path)
    probe = subprocess.run(
        [str(FFPROBE), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "json", "-i", "pipe:0"],
        input=scaled, capture_output=True, check=True, **headless.options())
    stream, = json.loads(probe.stdout)["streams"]
    if stream["width"] <= 0 or stream["height"] <= 0:
        raise ProduceError(f"Review image is unreadable: {label}")
    return part, {"sha256": hashlib.sha256(scaled).hexdigest(), "source_sha256": checksum,
                  "width": stream["width"], "height": stream["height"], "bytes": len(scaled)}


def video_frames(path, times, directory, checksum):
    """Extract bounded, ordered observations from the existing clip."""
    probe = subprocess.run(
        [str(FFPROBE), "-v", "error", "-show_entries", "stream=codec_type:format=duration",
         "-of", "json", str(path)], capture_output=True, check=True, timeout=30, **headless.options())
    metadata = json.loads(probe.stdout)
    duration = float(metadata["format"]["duration"])
    if not any(item["codec_type"] == "video" for item in metadata["streams"]):
        raise ValueError("Expected a video stream")
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("Video must have a finite duration")
    times = times or [duration * fraction for fraction in (0.1, 0.5, 0.9)]
    if len(times) > 4 or any(not math.isfinite(at) or not 0 <= at < duration for at in times):
        raise ValueError("Select up to four timecodes in seconds within the clip")
    frames = {}
    for index, requested in enumerate(sorted(set(times))):
        output = directory / f"frame-{index:02d}.png"
        command = [str(FFMPEG), "-nostdin", "-y", "-loglevel", "info", "-xerror", "-ss", f"{requested:.6f}",
                   "-copyts", "-i", str(path), "-map", "0:v:0", "-an",
                   "-vf", "showinfo", "-frames:v", "1", "-threads", "1", "-update", "1", str(output)]
        result = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace",
                                check=True, timeout=45, **headless.options())
        timestamp = re.search(r"\bpts_time:([\d.eE+-]+)", result.stderr)
        if not timestamp or not output.is_file():
            raise ProduceError(f"Couldn't decode a picture at {requested:.3f}s")
        observed = float(timestamp[1])
        frames[f"Video frame {index + 1} at {observed:.3f}s"] = {
            "path": str(output), "sha256": sha256(output), "video_sha256": checksum,
            "time": {"requested_s": requested, "source_pts_s": observed}}
    if sha256(path) != checksum:
        raise ProduceError("Video changed between pinning and frame extraction")
    if not frames:
        raise ProduceError("No video frame was extracted")
    return frames


@contextmanager
def _basalt(directory, provenance, *, gpu_wait_seconds=gpu.PATIENT, prefix_cache=False, max_context=None):
    config = ai_review.preflight(verify_model_hash=True)
    if verification := config["model"].get("verification"):
        provenance["weight_verification"] = verification
    if config["status"] != "READY":
        raise ProduceError("Basalt preflight blocked: " + ", ".join(config["blockers"]))
    provenance["weight_sha256"] = config["model"]["sha256"]
    provenance["runtime"] = config["runtime"]["basalt_dir"]
    token = token_hex(24)
    opener = build_opener(ProxyHandler({}), ai_review._NoRedirect())
    if directory is None:
        raise ProduceError("Basalt review needs a receipt evidence directory")
    directory.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    resources = provenance.setdefault("resources", {})
    with gpu_process.guarded_process(engine="basalt", timeout=gpu_wait_seconds, metrics=resources) as lease:
        if verification and verification.get("identity") and not ai_review.basalt_integrity.identity_matches(
            verification["identity"]
        ):
            raise ProduceError("Basalt preflight blocked: MODEL_CHANGED_DURING_VERIFICATION")
        provenance["gpu_wait_seconds"] = lease.metrics["wait_s"]
        # Use a private server so an existing process or a Windows TIME_WAIT cannot supply the request.
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        provenance["endpoint"] = ai_review.validate_endpoint(base)
        request = Request(base + "/health", headers={"Authorization": f"Bearer {token}"})
        command = list(config["serve_command"])
        command[command.index("--port") + 1] = str(port)
        if max_context:
            command[command.index("--max-context") + 1] = str(int(max_context))
        if prefix_cache:
            command[command.index("--prompt-cache") + 1] = "2"
            command.extend(("--prompt-cache-root", "32", "--prompt-cache-every", "512"))
            provenance["prefix_cache"] = {"checkpoints": 2, "root_min_tokens": 32, "checkpoint_interval": 512}
        with (directory / "basalt.log").open("ab") as log:
            child = lease.popen(
                headless.command([*command, "--api-key", token]),
                cwd=config["serve_cwd"], stdout=log, stderr=subprocess.STDOUT, **headless.options())
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline and child.poll() is None:
                try:
                    with opener.open(request, timeout=2) as response:
                        health = json.load(response)
                except OSError:
                    time.sleep(0.5)
                    continue
                if health.get("loaded"):
                    if (health.get("service"), health.get("model"), health.get("images")) != (
                        "basalt", ai_review.DEFAULT_MODEL_ALIAS, True
                    ):
                        raise ProduceError("Basalt does not report the expected vision-enabled model")
                    provenance["max_context"] = health.get("max_context")
                    provenance["vision_enabled"] = True
                    provenance["kv"] = "int8"
                    provenance["expert_placement"] = "automatic CPU/GPU offload"
                    break
                time.sleep(0.5)
            else:
                raise ProduceError("Basalt vision startup failed. See basalt.log in the review evidence.")
            with ai_review.managed_endpoint(provenance["endpoint"]):
                yield token
    resources["wall_seconds"] = round(time.monotonic() - started, 3)
    for stage, field in (("before", "initial"), ("peak", "peak"), ("after", "final")):
        resources[stage] = {key: resources[name] for key, name in (
            ("system_ram_mib", f"{field}_ram_mib"), ("gpu0_vram_mib", f"{field}_vram_mib")
        ) if name in resources}


class LocalBatch:
    """A staged draft keeps one private local server and lease for its uncached calls."""

    def __init__(self, *, prefix_cache=True, provider=None):
        self.stack = ExitStack()
        self.server = {}
        self.prefix_cache = prefix_cache
        self.provider = provider
        self.token = None

    def __enter__(self):
        self.stack.__enter__()
        return self

    def __exit__(self, *exception):
        self.token = None
        return self.stack.__exit__(*exception)

    def connect(self, directory, provenance, wait):
        if self.token is None:
            context = (strata_runtime.server(directory, self.server, gpu_wait_seconds=wait)
                       if self.provider == strata_runtime.NAME else
                       _basalt(directory, self.server, gpu_wait_seconds=wait, prefix_cache=self.prefix_cache))
            self.token = self.stack.enter_context(context)
        provenance.update({key: value for key, value in self.server.items() if key != "resources"})
        return self.token


BasaltBatch = LocalBatch


def plan(task, context, schema, options):
    from clapperboard import director_providers

    images = context.get("review_images") or {}
    if (task == "vision" or context.get("schema_name") == "fitted_pilot_art_review") and not images:
        raise ProduceError("This local Qwen4 task requires images or sampled video frames")
    if len(images) > 8:
        raise ProduceError("Local Qwen4 accepts at most eight images in a single request")
    messages = context["messages"]
    sent = {}
    if images:
        prompt = [{"type": "text", "text": messages[-1]["content"]}]
        for label, item in images.items():
            part, sent[label] = _image(label, item)
            if "time" in item:
                sent[label]["time"] = item["time"]
                sent[label]["video_sha256"] = item["video_sha256"]
            prompt.extend(({"type": "text", "text": f"Image label: {label}"}, part))
        messages[-1] = {"role": "user", "content": prompt}
    provenance = options["provenance"]
    transmitted_schema = None if context.get("legacy_text") else schema
    if transmitted_schema and context.get("schema_name") == "fitted_pilot_art_review":
        transmitted_schema = context_metrics.compact_schema(schema)
    provenance.update(prompt_sha256=digest({"messages": messages, "schema": transmitted_schema}),
                      input_mode="video_frames" if any("time" in item for item in sent.values())
                      else "images" if sent else "text")
    provenance["request_profile"] = context_metrics.request_profile(messages, transmitted_schema, original_schema=schema)
    if transmitted_schema and provenance.get("name") == strata_runtime.NAME:
        provenance["request_profile"]["schema"].update(mode="server_prompt_and_validation", prompt_tokens=None)
    sampling = {"seed": REVIEW_SEED} if task == "art_review" else {}
    if sampling:
        provenance["sampling"] = {"temperature": 0, **sampling}
    context.setdefault("max_tokens", 4800 if task in {"direct", "revise", "scene_plan"} else 1600)
    context.setdefault("no_thinking", True)
    def invoke(token):
        started = time.monotonic()
        try:
            return director_providers.openai_plan(task, context, transmitted_schema, {
                "endpoint": provenance["endpoint"], "model": provenance["model"],
                "timeout": options["timeout"], "require_model": True,
                "response_provenance": provenance, "api_key": token,
                "strata_schema": provenance.get("name") == strata_runtime.NAME, **sampling})
        finally:
            provenance["inference_wall_seconds"] = round(time.monotonic() - started, 3)

    wait = context.get("gpu_wait_seconds", gpu.PATIENT)
    if batch := options.get("batch"):
        context["session_id"] = "clapperboard-staged"
        result = invoke(batch.connect(options["progress_dir"], provenance, wait))
    else:
        with TemporaryDirectory(prefix="clapperboard-qwen4-") as temporary:
            endpoint = strata_runtime.server if provenance.get("name") == strata_runtime.NAME else _basalt
            with endpoint(options.get("progress_dir") or Path(temporary), provenance, gpu_wait_seconds=wait) as token:
                result = invoke(token)
    provenance["sent_images"] = sent
    return result
