"""Local model profiles and receipt-level decisions for Studio vision."""

from hashlib import sha256
from http.client import HTTPException
from fractions import Fraction
import json
import logging
import re
import socket
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from pathlib import Path
from time import monotonic

from image_node_evidence import read_image_for_use
from gpu_guard import RESERVE_MIB, read_gpu
from local_vision_review import ModelAdmissionDeferred, ModelExitUnknown, PROVENANCE, infer, local_model, request, review_pixels


GEMMA = "gemma-4-12b-it-q4-k-m"
QWEN = "Qwen3.8-27B-Q4_K_M"
GPU_BUDGET_MIB = 8700
GPU_WAIT = {"GPU_BUSY", "VRAM_LIMIT", "GPU_UNKNOWN", "QUIET_HOURS"}
INFERENCE_ERRORS = (OSError, RuntimeError, HTTPException, ValueError, KeyError,
                    IndexError, TypeError, subprocess.SubprocessError, sqlite3.Error)

GEMMA_FILES = {
    "gemma-4-12b-it-Q4_K_M.gguf": "0a270ec9fe6b34f4a0d33992b6135117b484ebc4766ab76b51d4ae8c457e4c42",
    "mmproj-F32.gguf": "630307d3d5e036d40d16e7c6252a2095efdf396d4168ad0cc85a752e0c21ce6e",
}
QWEN_FILES = {
    "Qwen3.8-27B-Q4_K_M.gguf": "d15d4b6de55f662ac40e867702d31afe738d032fa06b829b2b1a21a49d4a48ee",
    "mmproj-Qwen3.8-27B-BF16.gguf": "de2a49866988ea272c43dc2a43ee2662c25725a717ca5b9059ea420a97f53fe8",
}


class RefinementUnavailable(RuntimeError):
    pass


def comfy_available():
    for port in (8188, 18716, 18717, 18718):
        try:
            status, body = request(port, "", "/queue", timeout=4)
        except ConnectionRefusedError:
            continue
        except (OSError, HTTPException, ValueError):
            return False
        if status != 200 or body.get("queue_running") != [] or body.get("queue_pending") != []:
            return False
    return True


def check_before_cuda():
    try:
        with socket.create_connection(("127.0.0.1", 18646), timeout=0.25):
            raise RefinementUnavailable("The separate LS4 service still owns production admission")
    except ConnectionRefusedError:
        pass
    except TimeoutError as error:
        # Windows can time out on a closed loopback port. A successful OS
        # listener inventory distinguishes that from an unknown service state.
        command = (
            "$ErrorActionPreference='Stop'; "
            "$listeners=@(Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq 18646); "
            "if ($listeners.Count -gt 0) {'LISTENING'} else {'CLOSED'}"
        )
        try:
            status = subprocess.check_output(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                timeout=6, encoding="ascii", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).strip()
        except (OSError, ValueError, subprocess.SubprocessError) as inventory_error:
            raise RefinementUnavailable("Could not confirm LS4 production admission is stopped") from inventory_error
        if status == "LISTENING":
            raise RefinementUnavailable("The separate LS4 service still owns production admission") from error
        if status != "CLOSED":
            raise RefinementUnavailable("Could not confirm LS4 production admission is stopped") from error
    except OSError as error:
        raise RefinementUnavailable("Could not confirm LS4 production admission is stopped") from error
    reading = read_gpu()
    if reading is None or reading.free_mib < GPU_BUDGET_MIB + RESERVE_MIB or not comfy_available():
        raise RefinementUnavailable("Resources changed before CUDA model startup")


def refinement_alias(operation):
    return f"{QWEN}-{operation}-qwen"


def gpu_model_has_exited(operation):
    # Called with the vision worker lock held. No other worker can spawn this alias.
    command = (
        "$ErrorActionPreference='Stop'; "
        "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
        "$p=@(Get-CimInstance Win32_Process -Filter \"Name='llama-server.exe'\"); "
        "ConvertTo-Json -Compress -InputObject @($p | Select-Object ProcessId,CommandLine)"
    )
    try:
        result = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            timeout=12, encoding="utf-8", errors="strict", creationflags=subprocess.CREATE_NO_WINDOW,
        )
        processes = json.loads(result)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    marker = re.compile(r"\s--alias\s+\"?" + re.escape(refinement_alias(operation)) + r"\"?(?:\s|$)", re.I)
    if not isinstance(processes, list):
        return False
    for process in processes:
        if not isinstance(process, dict) or not isinstance(process.get("ProcessId"), int):
            return False
        command_line = process.get("CommandLine")
        if not isinstance(command_line, str) or not command_line or marker.search(command_line):
            return False
    return True


def profile(runtime, alias, *, cpu):
    gemma = alias == GEMMA
    directory = runtime / ("gemma-4-12b" if gemma else "qwen3.8-27b")
    files = GEMMA_FILES if gemma else QWEN_FILES
    model, projector = (directory / name for name in files)
    dll_key = "llama-b12532-dll-set"
    dll_hash = PROVENANCE[dll_key]
    engine = runtime / "llama-b12532"
    if not cpu:
        engine = runtime.parent / "llm-bench-b12532" / "cuda"
        dll_hash = "a029364e43c3cfefa3e4846c48527677564542f561048536862a24d4435a09e4"
    fingerprints = {**files, dll_key: dll_hash, "llama-server.exe": PROVENANCE["llama-server.exe"]}
    return (engine / "llama-server.exe", model, projector, alias, fingerprints,
            dll_key, 0 if cpu else 22, 4 if cpu else 8, 4096)


def image_inputs(data_dir, items):
    for index, item in enumerate(items, 1):
        row, png = read_image_for_use(data_dir, item)
        row["check_index"] = index
        pixels = review_pixels(png, item.crop_percent) if row["status"] == "VERIFIED" else None
        if item.crop_percent:
            row["crop_percent"] = list(item.crop_percent)
        yield row, pixels, item


def frame_inputs(data_dir, plan):
    from local_media_review import extract_frames, model_image, verified_source

    media, digest, count, rate = verified_source(data_dir, plan.source, include_rate=True)
    indices = sorted({item.frame for item in plan.checks})
    if indices[-1] >= count:
        raise ValueError("Frame outside the verified source")
    if plan.source.kind == "asset":
        frames = {0: media}
    else:
        with TemporaryDirectory(prefix="ls4-vision-") as folder:
            frames = extract_frames(media, indices, Path(folder))
    for index, item in enumerate(plan.checks, 1):
        frame = frames[item.frame]
        row = {"check_index": index, "status": "VERIFIED", "frame": item.frame,
               "source": plan.source.model_dump(mode="json"), "media_sha256": digest,
               "frame_sha256": sha256(frame).hexdigest(), "max_edge": item.max_edge}
        if item.crop_percent:
            row["crop_percent"] = list(item.crop_percent)
        if rate:
            row["timecode_ms"] = round(item.frame * 1000 / Fraction(rate))
        yield row, model_image(frame, item), item


def prepare(data_dir, spec):
    return list(frame_inputs(data_dir, spec.media_plan()) if spec.media else image_inputs(data_dir, spec.items))


def predict(runtime, log, alias, inputs, *, cpu):
    if not inputs:
        return [], None
    config = profile(runtime, alias, cpu=cpu)
    engine_alias = f"{alias}-{log.stem}" if not cpu else alias
    config = (*config[:3], engine_alias, *config[4:])
    answers = []
    try:
        with local_model(runtime, log, profile=config, data_dir=log.parent.parent,
                         parent=log.stem.removesuffix("-qwen") if cpu else None,
                         before_spawn=None if cpu else check_before_cuda) as model:
            for pixels, question in inputs:
                started = monotonic()
                reading = read_gpu() if not cpu else None
                try:
                    if not cpu and (reading is None or reading.free_mib < RESERVE_MIB or not comfy_available()):
                        raise RuntimeError("GPU resources changed during refinement")
                    answer = infer(*model, pixels, question, alias=engine_alias)
                except INFERENCE_ERRORS:
                    answer = None
                result = {"answer": answer, "seconds": round(monotonic() - started, 2)}
                if reading:
                    result["free_vram_before_mib"] = reading.free_mib
                answers.append(result)
    except (ModelAdmissionDeferred, ModelExitUnknown, RefinementUnavailable):
        raise
    except FileNotFoundError as error:
        logging.getLogger(__name__).warning(
            "Vision inference for %s could not open %s. Check LS5_VISION_DIR and restore "
            "the pinned runtime, model and projector listed in LS5.md.", alias, error.filename)
        return [{"answer": None} for _ in inputs], None
    except INFERENCE_ERRORS:
        # No successful receipt may depend on an uncertain model shutdown.
        return [{"answer": None} for _ in inputs], None
    return answers, config[4]


def initial(runtime, log, prepared, *, manual, cpu):
    inputs = [(pixels, item.check) for _, pixels, item in prepared if pixels is not None]
    answers, fingerprints = predict(runtime, log, GEMMA, inputs, cpu=True)
    found = iter(answers)
    rows = []
    for row, pixels, item in prepared:
        rows.append(row)
        if pixels is None:
            continue
        result = next(found)
        answer = result["answer"]
        row.update(input_sha256=sha256(pixels).hexdigest(), expect=item.expect)
        row["vision"] = {**result, "status": (
            "INCONCLUSIVE" if answer in {None, "unclear"} else
            "NO_FLAG" if answer == item.expect else "REVIEW_REQUIRED")}
        if manual or answer is not None and answer != item.expect:
            reason = "MANUAL" if manual else "UNCLEAR" if answer == "unclear" else "MISMATCH"
            row["refinement"] = {"reason": reason, "status": "WAITING_REFINEMENT"}
    return {"model": GEMMA, "runtime_sha256": fingerprints, "items": rows,
            "refinement_model": QWEN, "refinement_device": "CPU" if cpu else "CUDA0",
            "disposition": disposition(rows)}


def disposition(rows):
    statuses = [row.get("refinement", row.get("vision", {})).get("status") for row in rows]
    if "WAITING_REFINEMENT" in statuses:
        return "WAITING_REFINEMENT"
    if any(state not in {"NO_FLAG", "CONFIRMED_ISSUE"} for state in statuses):
        return "REVIEW_REQUIRED"
    return "CONFIRMED_ISSUE" if "CONFIRMED_ISSUE" in statuses else "NO_FLAG"


def refine(runtime, log, prepared, summary, *, cpu):
    inputs = []
    matching = []
    for row, (source, pixels, item) in zip(summary["items"], prepared, strict=True):
        second = row.get("refinement")
        if second is None:
            continue
        identities = ("media_sha256", "frame_sha256", "png_sha256", "receipt_sha256")
        if (pixels is None or sha256(pixels).hexdigest() != row["input_sha256"]
                or any(source.get(key) != row.get(key) for key in identities)):
            second.update(answer=None, status="REVIEW_REQUIRED", error="SOURCE_CHANGED")
            continue
        inputs.append((pixels, item.check))
        matching.append(row)
    answers, fingerprints = predict(runtime, log, QWEN, inputs, cpu=cpu)
    for row, result in zip(matching, answers, strict=True):
        initial_answer = row["vision"]["answer"]
        answer = result["answer"]
        status = "REVIEW_REQUIRED"
        if answer in {"yes", "no"} and initial_answer == answer:
            status = "NO_FLAG" if answer == row["expect"] else "CONFIRMED_ISSUE"
        row["refinement"].update(result, status=status)
    summary["refinement_runtime_sha256"] = fingerprints
    summary["disposition"] = disposition(summary["items"])
    return summary
