"""Standalone AI pre-review runner and Basalt supply-chain preflight for Clapperboard.

Reads ``clapperboard.review-inputs.v1`` manifests (or a finished take directory),
enforces model supply-chain and loopback rules, queries an OpenAI-compatible vision
endpoint such as Basalt + Qwen4-35B-A3B, and writes advisory output to
``review/ai_review.json`` without ever modifying ``visual_review.json``.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import http.client
import ipaddress
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from clapperboard import basalt_integrity
from clapperboard.produce import ProduceError, ROOT, sha256, write_json
from clapperboard.tool_paths import models_root

SCHEMA_INPUTS = "clapperboard.review-inputs.v1"
SCHEMA_REPORT = "clapperboard.ai-review.v1"
SCHEMA_PREFLIGHT = "clapperboard.ai-review-preflight.v1"

DEFAULT_BASALT_DIR = ROOT / "runtime" / "basalt-640211b"
EXPECTED_TEMPLATE_SHA256 = "fb7aff579df9c55054a711362ee155ac939fe869ed85f6d30731ee78bb3be91b"
MODEL_RELATIVE_PATH = Path("Qwen/Qwen4-35B-A3B-Basalt/Qwen4-35B-A3B-NVFP4.basalt")
DEFAULT_MODEL_REPO = "kaushikvira/Qwen4-35B-A3B-nvfp4-basalt"
DEFAULT_MODEL_REVISION = "82f9c4ad6810cf1fea32dc97f7853e3412e8e187"
DEFAULT_MODEL_SIZE = 45371275429
DEFAULT_MODEL_SHA256 = "48b940416767872aa20e604afdbbb42eab41c8ad4381d96a36045d8ebc98410a"
DEFAULT_MODEL_ALIAS = "qwen4-35b-a3b-nvfp4"
DEFAULT_BASALT_ENDPOINT = "http://127.0.0.1:8089"

BASALT_ENGINE_ARGS = (
    "--expert-cache", "auto", "--resident-experts", "--resident-budget-gib", "16",
    "--ple-io", "direct", "--vram-reserve-mib", "1024", "--ram-reserve-mib", "12288",
    "--pool-workers", "6", "--max-context", "8192", "--kv", "int8", "--spec", "0",
    # Qwen4's minimum resident budget exceeds this context, so the full slot is mapped at startup.
    "--kv-resident", "20480",
    "--prompt-cache", "0", "--conversation-cache-mib", "1024",
)

BLOCKED_OWNERS = frozenset({"mir2k", "timdedid"})
BLOCKED_REPOS = frozenset({
    "mir2k/huihui-qwen3.5-9b-abliterated-gguf",
    "mir2k/inkling-2-mini-uncensored-gguf",
    "timdedid/qwen3.8-cyber-uncensored",
    "timdedid/qwen3-cyber-uncensored-2",
    "timdedid/qwen3-cyber-uncensored",
    "timdedid/qwen3-1.7b-cyber",
})
BLOCKED_NAME_MARKERS = (
    "huihui-qwen3.5-9b-abliterated",
    "inkling-2-mini-uncensored",
    "qwen3.8-cyber-uncensored",
    "qwen3-cyber-uncensored",
    "qwen3-1.7b-cyber",
)
BLOCKED_IOC_MARKERS = (
    "technoarteng.com",
    "ollie-rx0-seed-2026-paris-intakelight",
    "\\appdata\\roaming\\ollie\\rat.log",
    "/.config/ollie/rat.conf",
    "software\\classes\\ms-settings\\shell\\open\\command",
    "softwareclassesms-settingsshellopencommand",
    "c:/users/moh/socks.txt",
    "ollie_cam.bmp",
    "rat_plugin_command",
)

LEVEL_RUBRICS = {
    "motion-reference": ("左側是同段影片的中間灰階幀，右側亮黃色代表同位置較頻繁變化。"
                         "請描述能在兩幅圖對應的區域與適用限制；差分也可能來自運鏡、光線或遮擋。"
                         "單張熱圖無法提供方向、物體身份或速度；結果僅作技術參考。"),
}
DEFAULT_RUBRIC = "檢查接觸表內所有縮圖是否完整清晰、構圖與色彩連續，並指出任何壞幀、破圖、裁切錯誤或銜接突兀問題。"

LEVEL_RESPONSE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "summary", "issues", "confidence"],
    "properties": {
        "verdict": {"type": "string", "enum": ["PASS", "WARN", "FAIL"]},
        "summary": {"type": "string"},
        "issues": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
    },
}

_VERDICT_SEVERITY = {"PASS": 0, "WARN": 1, "FAIL": 2}
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_LEVEL_NAME_RE = re.compile(r"^[a-z0-9_]+$")
_FENCED_JSON_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?\s*```$", re.DOTALL | re.IGNORECASE)


def check_model_supply_chain(
    model_path: Path,
    source_repo: str | None = None,
    template_path: Path | None = None,
) -> dict:
    """Check model provenance, path markers, and template text against the supply-chain blocklist."""
    model_path = Path(model_path)
    violations: list[str] = []

    def add_violation(code: str) -> None:
        if code not in violations:
            violations.append(code)

    repo_norm = source_repo.strip().strip("/").lower() if source_repo else ""
    if repo_norm:
        owner = repo_norm.split("/", 1)[0] if "/" in repo_norm else repo_norm
        if owner in BLOCKED_OWNERS:
            add_violation(f"blocked_owner:{owner}")
        if repo_norm in BLOCKED_REPOS:
            add_violation(f"blocked_repo:{repo_norm}")

    path_candidates = [model_path.name.lower(), model_path.as_posix().lower(), str(model_path).lower()]
    if repo_norm:
        path_candidates.append(repo_norm)

    for marker in BLOCKED_NAME_MARKERS:
        if any(marker in candidate for candidate in path_candidates):
            add_violation(f"blocked_name_marker:{marker}")

    ioc_surfaces = list(path_candidates)
    if template_path is not None:
        template_path = Path(template_path)
        if template_path.is_file():
            ioc_surfaces.append(template_path.read_text(encoding="utf-8", errors="replace").lower())

    for ioc in BLOCKED_IOC_MARKERS:
        if any(ioc in surface for surface in ioc_surfaces):
            add_violation(f"blocked_ioc:{ioc}")

    return {"pass": not violations, "violations": violations}


def default_model_path(tools: Path | None = None, root: Path = ROOT) -> Path:
    from clapperboard import dependencies

    return dependencies.installed_model(MODEL_RELATIVE_PATH, primary=models_root(tools, root),
                                        runtime=dependencies.comfy_locate.configured(root)[0],check_source=False)


def _weight_cache():
    from clapperboard.operational_knowledge import evidence_roots

    return evidence_roots()[-1] / "runs" / "basalt-preflight"


def preflight(
    basalt_dir: Path = DEFAULT_BASALT_DIR,
    model_path: Path | None = None,
    source_repo: str | None = DEFAULT_MODEL_REPO,
    expected_model_sha256: str | None = DEFAULT_MODEL_SHA256,
    expected_model_size: int | None = DEFAULT_MODEL_SIZE,
    expected_template_sha256: str | None = EXPECTED_TEMPLATE_SHA256,
    verify_model_hash: bool = False,
    port: int = 8089,
    alias: str = DEFAULT_MODEL_ALIAS,
) -> dict:
    """Inspect local Basalt runtime integrity, supply-chain safety, and Qwen4 model readiness."""
    basalt_dir = Path(basalt_dir).resolve()
    model_path = Path(model_path or default_model_path()).resolve()
    blockers: list[str] = []

    exe_path = basalt_dir / "bin" / "basalt.exe"
    exe_sha_path = basalt_dir / "bin" / "basalt.exe.sha256"
    server_py = basalt_dir / "serve" / "server.py"
    template_path = basalt_dir / "serve" / "chat_template.jinja"

    binary_exists = exe_path.is_file()
    binary_sha256_ok = False
    if not binary_exists:
        blockers.append("RUNTIME_BINARY_MISSING")
    elif not exe_sha_path.is_file():
        blockers.append("RUNTIME_BINARY_SHA256_MISSING")
    else:
        expected_exe_sha = exe_sha_path.read_text(encoding="ascii", errors="replace").strip().lower()
        if not _HEX64_RE.fullmatch(expected_exe_sha):
            blockers.append("RUNTIME_BINARY_SHA256_INVALID")
        elif sha256(exe_path) != expected_exe_sha:
            blockers.append("RUNTIME_BINARY_SHA256_MISMATCH")
        else:
            binary_sha256_ok = True

    server_exists = server_py.is_file()
    if not server_exists:
        blockers.append("RUNTIME_SERVER_MISSING")

    template_exists = template_path.is_file()
    template_sha256_ok = False
    actual_template_sha = None
    if not template_exists:
        blockers.append("RUNTIME_TEMPLATE_MISSING")
    else:
        actual_template_sha = sha256(template_path)
        if expected_template_sha256:
            if actual_template_sha != expected_template_sha256.lower():
                blockers.append("RUNTIME_TEMPLATE_SHA256_MISMATCH")
            else:
                template_sha256_ok = True
        else:
            template_sha256_ok = True

    supply_chain = check_model_supply_chain(
        model_path,
        source_repo=source_repo,
        template_path=template_path if template_exists else None,
    )
    if not supply_chain["pass"]:
        blockers.append("SUPPLY_CHAIN_BLOCKED")

    download_path = Path(f"{model_path}.download")
    part_path = Path(f"{model_path}.part")
    download_bytes = download_path.stat().st_size if download_path.is_file() else None
    part_bytes = part_path.stat().st_size if part_path.is_file() else None

    model_exists = model_path.is_file()
    actual_size = model_path.stat().st_size if model_exists else None
    size_ok: bool | None = None
    sha256_ok: bool | None = None
    actual_model_sha: str | None = None
    verification = None

    if not model_exists:
        blockers.append("MODEL_MISSING")
    else:
        if expected_model_size is not None:
            size_ok = actual_size == expected_model_size
            if not size_ok:
                blockers.append("MODEL_SIZE_MISMATCH")
        if verify_model_hash and expected_model_sha256:
            verification = basalt_integrity.verify(model_path, expected_model_sha256, _weight_cache())
            actual_model_sha = verification["sha256"]
            sha256_ok = verification["blocker"] is None
            if not sha256_ok:
                blockers.append(verification["blocker"])

    venv_python = basalt_dir / ".venv" / "Scripts" / "python.exe"
    python_bin = str(venv_python) if venv_python.is_file() else sys.executable
    serve_command = [
        python_bin, "-B", "-E", "-m", "serve.server",
        "--engine-bin", str(exe_path),
        "--model", str(model_path),
        "--alias", alias,
        "--host", "127.0.0.1",
        "--port", str(port),
        "--vision", "dynamic",
        "--kv-pool", "--max-running", "1",
        "--fit-max-tokens", "--reasoning-effort", "none",
        "--min-free-vram-mib", "1024",
        *BASALT_ENGINE_ARGS,
    ]

    return {
        "schema": SCHEMA_PREFLIGHT,
        "status": "READY" if not blockers else "BLOCKED",
        "blockers": blockers,
        "runtime": {
            "basalt_dir": str(basalt_dir),
            "binary_path": str(exe_path),
            "binary_exists": binary_exists,
            "binary_sha256_ok": binary_sha256_ok,
            "server_exists": server_exists,
            "template_path": str(template_path),
            "template_exists": template_exists,
            "template_sha256": actual_template_sha,
            "template_sha256_ok": template_sha256_ok,
        },
        "supply_chain": supply_chain,
        "model": {
            "path": str(model_path),
            "source_repo": source_repo,
            "alias": alias,
            "exists": model_exists,
            "size_bytes": actual_size,
            "expected_size_bytes": expected_model_size,
            "size_ok": size_ok,
            "hash_verified": sha256_ok is True,
            "verification": verification,
            "sha256": actual_model_sha,
            "expected_sha256": expected_model_sha256.lower() if expected_model_sha256 else None,
            "sha256_ok": sha256_ok,
            "download_in_progress_path": str(download_path) if download_bytes is not None else None,
            "download_in_progress_bytes": download_bytes,
            "part_path": str(part_path) if part_bytes is not None else None,
            "part_bytes": part_bytes,
        },
        "serve_cwd": str(basalt_dir),
        "serve_command": serve_command,
    }


def _infer_work_and_take(run_dir: Path) -> tuple[str, str]:
    for name in ("image-first.receipt.json", "pilot-reel.job.json", "delivery.job.json", "run.json"):
        path = run_dir / name
        if not path.is_file():
            continue
        record = json.loads(path.read_bytes())
        work = record.get("work")
        if isinstance(work, str) and work.strip():
            take = record.get("take")
            if not take:
                take = run_dir.parent.name if run_dir.name == "render" else run_dir.name.removeprefix(f"{work}-")
            return work, take
    if "-take-" in run_dir.name:
        work, _, suffix = run_dir.name.partition("-take-")
        if work and suffix:
            return work, f"take-{suffix}"
    return run_dir.name, "local"


def _inputs_from_run_dir(run_dir: Path) -> dict:
    run_dir = run_dir.resolve()
    timeline_path = run_dir / "timeline.json"
    if not timeline_path.is_file():
        raise ProduceError(f"找不到時間線設定檔: {timeline_path}")
    try:
        timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProduceError(f"無法解析時間線 {timeline_path}: {exc}") from exc
    if not isinstance(timeline, dict):
        raise ProduceError(f"{timeline_path} 必須為 JSON 物件")

    fps = timeline.get("fps")
    count = timeline.get("count")
    raw_levels = timeline.get("levels")
    if isinstance(fps, bool) or not isinstance(fps, (int, float)) or fps <= 0:
        raise ProduceError(f"{run_dir.name} 的 fps 無效: {fps!r}")
    if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        raise ProduceError(f"{run_dir.name} 的總幀數 count 無效: {count!r}")
    if not isinstance(raw_levels, list) or not raw_levels:
        raise ProduceError(f"{run_dir.name} 的審片級別清單為空")

    from clapperboard import plugins, work as production

    config = run_dir / "render_config.json"
    renderer = json.loads(config.read_bytes()).get("plugins", {}).get("renderer", {}) if config.is_file() else {}
    output = production.renderer_work_dir(run_dir) if renderer.get("name") not in (None, plugins.BUILTIN) else run_dir
    levels = []
    seen: set[str] = set()
    next_frame = 0
    for level in raw_levels:
        if not isinstance(level, dict):
            raise ProduceError(f"{run_dir.name} 的時間線級別格式無效")
        name = level.get("name")
        start = level.get("start")
        end = level.get("end")
        if not isinstance(name, str) or not _LEVEL_NAME_RE.fullmatch(name) or name in seen:
            raise ProduceError(f"{run_dir.name} 的時間線有無效或重複的級別名稱: {name!r}")
        if (
            isinstance(start, bool) or isinstance(end, bool)
            or not isinstance(start, int) or not isinstance(end, int)
            or start != next_frame or end <= start
        ):
            raise ProduceError(f"{run_dir.name} 的 {name} 幀範圍不連續或為空")
        sheet = output / "review" / f"{name}.jpg"
        if not sheet.is_file():
            raise ProduceError(f"缺少 {name} 接觸表: {sheet}")
        levels.append({
            "name": name,
            "start_frame": start,
            "end_frame_exclusive": end,
            "contact_sheet": str(sheet),
            "sha256": sha256(sheet),
        })
        seen.add(name)
        next_frame = end

    if not levels or next_frame != count:
        raise ProduceError(f"{run_dir.name} 的審片範圍未涵蓋完整時間線")

    work, take = _infer_work_and_take(run_dir)
    return {"schema": SCHEMA_INPUTS, "work": work, "take": take, "fps": fps, "levels": levels}


def _validate_inputs_manifest(data: object) -> dict:
    if not isinstance(data, dict) or data.get("schema") != SCHEMA_INPUTS:
        raise ProduceError(f"不支援的審片輸入格式，預期 {SCHEMA_INPUTS}")
    work = data.get("work")
    take = data.get("take")
    fps = data.get("fps")
    raw_levels = data.get("levels")
    if not isinstance(work, str) or not work.strip():
        raise ProduceError("審片輸入缺少有效的 work 名稱")
    if not isinstance(take, str) or not take.strip():
        raise ProduceError("審片輸入缺少有效的 take 名稱")
    if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not math.isfinite(fps) or fps <= 0:
        raise ProduceError(f"審片輸入的 fps 無效: {fps!r}")
    if not isinstance(raw_levels, list) or not raw_levels:
        raise ProduceError("審片輸入缺少審片級別清單 levels")

    levels = []
    seen: set[str] = set()
    next_frame = 0
    for level in raw_levels:
        if not isinstance(level, dict):
            raise ProduceError("審片級別項目必須為 JSON 物件")
        name = level.get("name")
        start = level.get("start_frame")
        end = level.get("end_frame_exclusive")
        sheet_str = level.get("contact_sheet")
        expected_sha = level.get("sha256")
        if not isinstance(name, str) or not _LEVEL_NAME_RE.fullmatch(name) or name in seen:
            raise ProduceError(f"審片輸入有無效或重複的級別名稱: {name!r}")
        if (
            isinstance(start, bool) or isinstance(end, bool)
            or not isinstance(start, int) or not isinstance(end, int)
            or start != next_frame or end <= start
        ):
            raise ProduceError(f"審片級別 {name} 幀範圍不連續或為空")
        if not isinstance(sheet_str, str) or not sheet_str.strip():
            raise ProduceError(f"審片級別 {name} 缺少接觸表路徑")
        if not isinstance(expected_sha, str) or not _HEX64_RE.fullmatch(expected_sha):
            raise ProduceError(f"審片級別 {name} 缺少有效的 SHA-256")
        sheet_path = Path(sheet_str)
        if not sheet_path.is_file():
            raise ProduceError(f"缺少 {name} 接觸表: {sheet_path}")
        actual_sha = sha256(sheet_path)
        expected_lower = expected_sha.lower()
        if actual_sha != expected_lower:
            raise ProduceError(f"接觸表 {name} 雜湊不符（{sheet_path}）：預期 {expected_lower}，實際 {actual_sha}")
        levels.append({
            "name": name,
            "start_frame": start,
            "end_frame_exclusive": end,
            "contact_sheet": str(sheet_path),
            "sha256": expected_lower,
        })
        seen.add(name)
        next_frame = end

    return {"schema": SCHEMA_INPUTS, "work": work.strip(), "take": take.strip(), "fps": fps, "levels": levels}


def load_review_inputs(
    *,
    inputs_path: Path | None = None,
    run_dir: Path | None = None,
    raw_json: str | None = None,
) -> dict:
    """Load and verify a ``clapperboard.review-inputs.v1`` manifest or build one read-only from ``run_dir``."""
    provided = sum(x is not None for x in (inputs_path, run_dir, raw_json))
    if provided != 1:
        raise ProduceError("請只指定一種輸入來源：inputs_path、run_dir 或 raw_json")

    if raw_json is not None:
        try:
            data = json.loads(raw_json)
        except ValueError as exc:
            raise ProduceError(f"審片輸入 JSON 解析失敗: {exc}") from exc
    elif inputs_path is not None:
        try:
            text = sys.stdin.read() if str(inputs_path) == "-" else Path(inputs_path).read_text(encoding="utf-8")
            data = json.loads(text)
        except (OSError, ValueError) as exc:
            raise ProduceError(f"讀取審片輸入失敗: {exc}") from exc
    else:
        assert run_dir is not None
        data = _inputs_from_run_dir(Path(run_dir))

    return _validate_inputs_manifest(data)


def _is_loopback_host(hostname: str) -> bool:
    host = hostname.strip().lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_endpoint(endpoint: str, allow_remote: bool = False) -> str:
    """Validate and normalize an OpenAI-compatible chat completions endpoint URL."""
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise ProduceError("端點 URL 不可為空")
    raw = endpoint.strip()
    parsed = urllib.parse.urlsplit(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ProduceError(f"不支援的端點協定 {parsed.scheme!r}（僅限 http/https）")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ProduceError(f"端點連接埠無效: {exc}") from exc
    if not parsed.hostname:
        raise ProduceError(f"端點缺少主機名稱: {endpoint}")
    if parsed.username is not None:
        raise ProduceError("端點 URL 不可包含帳號或密碼")
    if parsed.query or parsed.fragment:
        raise ProduceError("端點 URL 不可包含查詢參數或片段")
    if not allow_remote and not _is_loopback_host(parsed.hostname):
        raise ProduceError(f"預設禁止將私人作品畫面傳送至非本機端點 {parsed.hostname}（若已獲授權請加 --allow-remote）")

    path = parsed.path.rstrip("/")
    if path.endswith("/v1/chat/completions"):
        new_path = path
    elif path.endswith("/v1"):
        new_path = f"{path}/chat/completions"
    elif path:
        new_path = f"{path}/v1/chat/completions"
    else:
        new_path = "/v1/chat/completions"

    return urllib.parse.urlunsplit((scheme, parsed.netloc, new_path, "", ""))


def _detect_image_mime(data: bytes, path: Path) -> str:
    if not data:
        raise ProduceError(f"接觸表檔案為空: {path}")
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    raise ProduceError(f"接觸表非有效的 JPEG/PNG/WebP 影像: {path}")


def image_url_part(data: bytes, path: Path) -> dict:
    mime = _detect_image_mime(data, path)
    data_uri = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
    return {"type": "image_url", "image_url": {"url": data_uri}}


def review_rubric(work_id: str, level: str) -> str:
    from clapperboard import work

    if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", work_id) and work.manifest_path(work_id).is_file():
        rubrics = work.manifest(work_id).get("review_rubrics", {})
        if level in rubrics:
            return rubrics[level]
    return LEVEL_RUBRICS.get(level, DEFAULT_RUBRIC)


def build_level_request(
    work: str,
    take: str,
    fps: int | float,
    level: dict,
    model: str,
    *,
    max_tokens: int = 512,
    enable_thinking: bool = False,
) -> tuple[dict, str]:
    """Build an OpenAI-compatible vision chat-completion payload and its prompt SHA-256."""
    sheet_path = Path(level["contact_sheet"])
    data = sheet_path.read_bytes()
    image_part = image_url_part(data, sheet_path)

    name = level["name"]
    start = level["start_frame"]
    end = level["end_frame_exclusive"]
    duration_s = (end - start) / float(fps)
    rubric = review_rubric(work, name)

    system_prompt = (
        "你是拍板（Clapperboard）的技術與連戲預審助手。"
        "你的輸出僅供人類創作者參考（advisory only），最終藝術採納權歸使用者。"
        "請依據接觸表畫面與該級檢核標準，嚴格只回傳符合 JSON schema 的物件："
        "verdict 僅可為 PASS、WARN 或 FAIL；summary 用繁體中文簡明說明觀察結果；"
        "issues 列出具體瑕疵（無異常則為空陣列）；confidence 為 0.0 到 1.0 的信心值。"
    )
    user_text = (
        f"作品：{work}\n"
        f"Take：{take}\n"
        f"級別：{name}\n"
        f"幀範圍：[{start}, {end})（共 {end - start} 幀，{fps} fps，約 {duration_s:.2f} 秒）\n"
        f"檢核重點：{rubric}"
    )

    prompt_digest_src = {
        "system": system_prompt,
        "user": user_text,
        "rubric": rubric,
        "schema": LEVEL_RESPONSE_SCHEMA,
    }
    prompt_sha256 = hashlib.sha256(
        json.dumps(prompt_digest_src, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    payload = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_text},
                    image_part,
                ],
            },
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "clapperboard_level_review",
                "strict": True,
                "schema": LEVEL_RESPONSE_SCHEMA,
            },
        },
        "chat_template_kwargs": {"enable_thinking": bool(enable_thinking)},
    }
    return payload, prompt_sha256


def chat_choice(response_obj: dict) -> dict:
    if not isinstance(response_obj, dict):
        raise ProduceError("模型回應格式無效：必須為 JSON 物件")
    choices = response_obj.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ProduceError("模型回應缺少有效的 choices[0]")
    choice = choices[0]
    finish_reason = choice.get("finish_reason")
    if finish_reason == "length":
        raise ProduceError("模型輸出因達到 max_tokens 上限而被截斷 (finish_reason=length)")
    message = choice.get("message")
    if not isinstance(message, dict):
        raise ProduceError("模型回應缺少 message 物件")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ProduceError("模型回應的 message.content 為空")
    return choice


def parse_level_verdict(response_obj: dict) -> dict:
    """Strictly parse and validate an OpenAI-compatible level-review response."""
    choice = chat_choice(response_obj)
    text = choice["message"]["content"].strip()
    fenced = _FENCED_JSON_RE.fullmatch(text)
    if fenced:
        text = fenced.group(1).strip()

    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise ProduceError(f"模型回傳內容不是有效 JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ProduceError("模型回傳的 JSON 頂層必須為物件")

    expected_keys = {"verdict", "summary", "issues", "confidence"}
    if set(parsed.keys()) != expected_keys:
        raise ProduceError(f"模型回傳欄位不符合 schema: {sorted(parsed.keys())}")

    verdict = parsed["verdict"]
    summary = parsed["summary"]
    issues = parsed["issues"]
    confidence = parsed["confidence"]

    if not isinstance(verdict, str) or verdict not in _VERDICT_SEVERITY:
        raise ProduceError(f"無效的審片 verdict: {verdict!r}")
    if not isinstance(summary, str) or not summary.strip():
        raise ProduceError("審片摘要 summary 不可為空")
    if not isinstance(issues, list) or any(not isinstance(item, str) for item in issues):
        raise ProduceError("審片問題清單 issues 必須為字串陣列")
    if (
        isinstance(confidence, bool)
        or not isinstance(confidence, (int, float))
        or not math.isfinite(confidence)
        or not (0.0 <= float(confidence) <= 1.0)
    ):
        raise ProduceError(f"信心分數 confidence 超出 [0.0, 1.0]: {confidence!r}")

    response_id = response_obj.get("id")
    usage = response_obj.get("usage")
    return {
        "verdict": verdict,
        "summary": summary.strip(),
        "issues": [item.strip() for item in issues],
        "confidence": float(confidence),
        "finish_reason": choice.get("finish_reason"),
        "response_id": response_id if isinstance(response_id, str) else None,
        "usage": usage if isinstance(usage, dict) else None,
        **({"resources": response_obj["clapperboard_resources"]} if "clapperboard_resources" in response_obj else {}),
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class BasaltKVCapacity(ProduceError):
    """The local engine refused KV admission for this request."""


_managed_endpoint = ContextVar("basalt_managed_endpoint", default=None)


@contextmanager
def managed_endpoint(url):
    token = _managed_endpoint.set(url)
    try:
        yield
    finally:
        _managed_endpoint.reset(token)


def post_chat(url: str, payload: dict, *, timeout_s: float, api_key: str | None = None) -> dict:
    body = json.dumps(payload, ensure_ascii=False)
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    from clapperboard import gpu_process
    from clapperboard.gpu import requirements
    local = _is_loopback_host(urllib.parse.urlsplit(url).hostname or "")
    resources = {}
    if local and url != _managed_endpoint.get():
        deadline = time.monotonic() + timeout_s
        with gpu_process.guarded_process(engine="basalt-endpoint", timeout=timeout_s, metrics=resources) as lease:
            status = _basalt_status(url, headers, timeout_s)
            model = payload.get("model")
            cold = status and (not status.get("loaded") or status.get("asleep") or status.get("loading")
                               or (model and model != status.get("model")))
            if not cold:
                reply = lease.loopback_chat(url, body, headers, timeout_s)
        if cold:
            # A request can wake or swap an externally hosted model. Readmit at startup limits.
            prior_wait = resources["wait_s"]
            vram, ram = requirements("basalt")
            with gpu_process.guarded_process(engine="basalt-endpoint", timeout=max(0, deadline - time.monotonic()),
                                             vram_mib=vram, ram_mib=ram, metrics=resources) as lease:
                reply = lease.loopback_chat(url, body, headers, timeout_s)
            resources["wait_s"] = round(resources["wait_s"] + prior_wait, 3)
        if "failure" in reply:
            cause = None
            if "http_status" in reply:
                cause = urllib.error.HTTPError(url, reply["http_status"], "", {}, None)
                cause.close()
            elif "transport_failure" in reply:
                cause = TimeoutError() if reply["transport_failure"] == "timeout" else OSError()
            error = BasaltKVCapacity if reply.get("kv_capacity") else ProduceError
            raise error(reply["failure"]) from cause
        response = reply["response"]
    else:
        response = _send_chat(url, body.encode("utf-8"), headers, timeout_s)
    response.pop("clapperboard_resources", None)
    if resources:
        response["clapperboard_resources"] = resources
    return response


def _basalt_status(url, headers, timeout_s):
    """Read the native Basalt status when offered by this loopback OpenAI endpoint."""
    endpoint = urllib.parse.urlsplit(url)
    path = endpoint.path.removesuffix("/v1/chat/completions").rstrip("/") + "/v1/status"
    target = endpoint._replace(path=path, query="", fragment="").geturl()
    request = urllib.request.Request(target, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        with opener.open(request, timeout=min(timeout_s, 2)) as response:
            status = json.load(response)
    except urllib.error.HTTPError as exc:
        exc.close()
        return None
    except (ValueError, OSError, http.client.HTTPException):
        return None
    return status if isinstance(status, dict) and status.get("service") == "basalt" else None


def _loopback_reply(url, body, headers, timeout_s, stopped):
    endpoint = urllib.parse.urlsplit(url)
    if endpoint.scheme not in {"http", "https"} or not _is_loopback_host(endpoint.hostname or ""):
        raise ValueError("GPU lease transport requires a loopback HTTP endpoint")
    try:
        return {"response": _send_chat(url, body.encode("utf-8"), headers, timeout_s, stopped)}
    except ProduceError as exc:
        failure = {"failure": str(exc)}
        cause = exc.__cause__
        if isinstance(exc, BasaltKVCapacity):
            failure["kv_capacity"] = True
        elif isinstance(cause, urllib.error.HTTPError):
            failure["http_status"] = cause.code
        elif isinstance(cause, (OSError, http.client.HTTPException)):
            failure["transport_failure"] = "timeout" if isinstance(cause, TimeoutError) else "connection"
            # A socket timeout can precede native inference completion.
            while (status := _basalt_status(url, headers, 2)) and (
                    status.get("activity", {}).get("in_flight") or status.get("loading") or status.get("swap")):
                time.sleep(0.25)
        return failure


def _send_chat(url, body, headers, timeout_s, stopped=None):
    try:
        return _post_chat_once(url, body, headers, timeout_s)
    except BasaltKVCapacity:
        if stopped is not None and stopped.is_set():
            raise
        # A fresh connection carries exactly the same prompt, schema and sampling settings.
        try:
            return _post_chat_once(url, body, headers, timeout_s)
        except ProduceError as exc:
            raise BasaltKVCapacity(f"Basalt KV admission failed after one retry. Resume this request on the same endpoint. {exc}") from exc


def _post_chat_once(url: str, body: bytes, headers: dict, timeout_s: float) -> dict:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
        with opener.open(req, timeout=timeout_s) as resp:
            status = getattr(resp, "status", 200)
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
        except (OSError, http.client.HTTPException):
            detail = str(exc.reason)
        finally:
            exc.close()
        host = urllib.parse.urlsplit(url).hostname
        if exc.code == 500 and host and _is_loopback_host(host) and "KV pool has no room for this prompt" in detail:
            raise BasaltKVCapacity(detail) from exc
        raise ProduceError(f"模型端點回傳 HTTP {exc.code}: {detail}") from exc
    except TimeoutError as exc:
        raise ProduceError(f"模型推論回應逾時（{timeout_s:g} 秒）: {exc}") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise ProduceError(f"模型端點連線失敗: {exc}") from exc
    if status != 200:
        raise ProduceError(f"模型端點回傳非 200 狀態碼: {status}")
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise ProduceError(f"模型端點回應不是有效 JSON: {exc}") from exc


def run_ai_review(
    inputs: dict,
    *,
    endpoint: str | None = None,
    model: str = DEFAULT_MODEL_ALIAS,
    out_path: Path | None = None,
    api_key: str | None = None,
    allow_remote: bool = False,
    dry_run: bool = False,
    timeout_s: float = 180.0,
    max_tokens: int = 512,
    enable_thinking: bool = False,
) -> dict:
    """Run AI pre-review across all validated levels and write ``ai_review.json`` (never ``visual_review.json``)."""
    validated = _validate_inputs_manifest(inputs)
    if not isinstance(model, str) or not model.strip():
        raise ProduceError("模型名稱 model 不可為空")
    if (isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float))
            or not math.isfinite(timeout_s) or timeout_s <= 0):
        raise ProduceError(f"逾時秒數 timeout 無效: {timeout_s!r}")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
        raise ProduceError(f"max_tokens 無效: {max_tokens!r}")

    out = (
        Path(out_path).resolve()
        if out_path is not None
        else Path(validated["levels"][0]["contact_sheet"]).resolve().parent / "ai_review.json"
    )
    if out.name.lower() == "visual_review.json":
        raise ProduceError("拒絕寫入 visual_review.json：人工審核檔僅能由使用者修改")

    from clapperboard import director_providers, director_receipts, strata_runtime, work

    try:
        manifest = work.manifest_path(validated["work"])
    except ProduceError:
        manifest = None  # An unregistered legacy input may use its explicit standalone endpoint.
    spec = work.manifest(validated["work"]) if endpoint is None and manifest is not None and manifest.is_file() else None
    if (spec is None and endpoint is None and model == DEFAULT_MODEL_ALIAS
            and strata_runtime.selected_provider() == strata_runtime.NAME):
        spec = {"work_id": validated["work"], "director": {"provider": strata_runtime.NAME}}
    selected = (director_providers.Session(spec).route("shot_review") if spec is not None
                else {"provider": director_providers.HTTP, "reason": "explicit_review_endpoint" if endpoint
                      else "standalone_review_endpoint"})
    session = None
    normalized_endpoint: str | None = None
    if spec is not None and not dry_run:
        session = director_providers.Session(spec, endpoint, timeout_s, progress_dir=out.parent)
    elif endpoint is not None:
        normalized_endpoint = validate_endpoint(endpoint, allow_remote=allow_remote)
    elif not dry_run:
        normalized_endpoint = validate_endpoint(DEFAULT_BASALT_ENDPOINT)

    prepared: list[tuple[dict, dict, str]] = []
    for level in validated["levels"]:
        payload, prompt_sha256 = build_level_request(
            validated["work"],
            validated["take"],
            validated["fps"],
            level,
            model.strip(),
            max_tokens=max_tokens,
            enable_thinking=enable_thinking,
        )
        prepared.append((level, payload, prompt_sha256))

    if dry_run:
        return {
            "schema": SCHEMA_REPORT,
            "dry_run": True,
            "output": str(out),
            "endpoint": normalized_endpoint,
            "model": model.strip(),
            "work": validated["work"],
            "take": validated["take"],
            "fps": validated["fps"],
            "advisory_only": True,
            "human_approval_required": True,
            "visual_review_modified": False,
            "levels": [
                {
                    "name": level["name"],
                    "start_frame": level["start_frame"],
                    "end_frame_exclusive": level["end_frame_exclusive"],
                    "contact_sheet": level["contact_sheet"],
                    "contact_sheet_sha256": level["sha256"],
                    "prompt_sha256": prompt_sha,
                    "payload_bytes": len(json.dumps(payload, ensure_ascii=False).encode("utf-8")),
                }
                for level, payload, prompt_sha in prepared
            ],
            "stage_providers": {"shot_review": selected},
        }

    assert session is not None or normalized_endpoint is not None
    evidence = [
        {
            "name": level["name"],
            "start_frame": level["start_frame"],
            "end_frame_exclusive": level["end_frame_exclusive"],
            "contact_sheet": level["contact_sheet"],
            "contact_sheet_sha256": level["sha256"],
            "prompt_sha256": prompt_sha,
        }
        for level, _, prompt_sha in prepared
    ]
    level_reports = []
    fallback = None
    for row, (_, payload, _) in zip(evidence, prepared):
        try:
            if session is None:
                response = post_chat(normalized_endpoint, payload, api_key=api_key, timeout_s=float(timeout_s))
            else:
                context = {"messages": [payload["messages"][0], {"role": "user", "content":
                            payload["messages"][1]["content"][0]["text"]}],
                           "review_images": {"contact_sheet": {"path": row["contact_sheet"],
                                                                "sha256": row["contact_sheet_sha256"]}},
                           "schema_name": "clapperboard_level_review", "max_tokens": max_tokens,
                           "no_thinking": not enable_thinking}
                result = session.perform("vision", context, LEVEL_RESPONSE_SCHEMA, stage="shot_review")
                response = {"choices": [{"message": {"content": json.dumps(result)}}],
                            "usage": session.last_provider.get("usage")}
            verdict = parse_level_verdict(response)
        except (ProduceError, ValueError) as exc:
            fallback = {"level": row["name"], "error": str(exc)}
            break
        level_reports.append({**row, **verdict})

    identity = session.last_provider if session is not None else None
    report = {
        "schema": SCHEMA_REPORT,
        "work": validated["work"],
        "take": validated["take"],
        "fps": validated["fps"],
        "model": identity.get("model") if identity else model.strip(),
        "endpoint": identity.get("endpoint") if identity else normalized_endpoint,
        "stage_providers": session.stage_routes if session is not None else {"shot_review": selected},
        **({"director": session.receipt()} if session is not None else {}),
        "advisory_only": True,
        "human_approval_required": True,
        "visual_review_modified": False,
        "mode": "model",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "levels": level_reports,
    }
    if fallback:
        report.update(
            mode="retrieval", fallback=fallback, overall_recommendation="UNREVIEWED",
            levels=[{**row, "rubric": review_rubric(validated["work"], row["name"])} for row in evidence],
        )
    else:
        report["overall_recommendation"] = max(
            (row["verdict"] for row in level_reports), key=_VERDICT_SEVERITY.__getitem__,
        )
    if session is not None:
        key = director_receipts.key(validated["work"], "ai_pre_review", {"evidence": evidence,
                                    "take": validated["take"], "director": session.receipt_selection(),
                                    "max_tokens": max_tokens, "enable_thinking": enable_thinking})
        if fallback:
            director_receipts.pending(validated["work"], key, "ai_pre_review", [], "unavailable",
                                      context={"stage_providers": session.stage_routes})
        else:
            director_receipts.save(validated["work"], key, "ai_pre_review", {"levels": level_reports}, report)
    out.parent.mkdir(parents=True, exist_ok=True)
    write_json(out, report)
    return {"output": str(out), "report": report}


def _build_parser(prog="python -m clapperboard.ai_review") -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog=prog,
        description="拍板 AI 預審執行與 Basalt 供應鏈前置檢查（不修改人工 visual_review.json）",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    pf = sub.add_parser(
        "preflight", help="檢查本機 Basalt 執行環境、模型檔狀態與供應鏈規則",
        description="唯讀輸出 Basalt 啟動檢查結果。狀態為 READY 時可從 serve_cwd 執行 serve_command 提供的 argv。",
        epilog="使用終端啟動伺服器並等候 /health 回報 loaded=true。完成後可按 Ctrl+C 停止。",
    )
    pf.add_argument("--basalt-dir", type=Path, default=DEFAULT_BASALT_DIR, help="Basalt 執行環境目錄")
    pf.add_argument("--model-path", type=Path, help="模型檔路徑（預設從 CLAPPERBOARD_MODELS 或 config/tools.json 取得）")
    pf.add_argument("--source-repo", default=DEFAULT_MODEL_REPO, help="來源 Hugging Face repo（owner/name）")
    pf.add_argument("--expected-model-sha256", default=DEFAULT_MODEL_SHA256, help="預期模型 SHA-256")
    pf.add_argument("--expected-model-size", type=int, default=DEFAULT_MODEL_SIZE, help="預期模型位元組大小")
    pf.add_argument("--expected-template-sha256", default=EXPECTED_TEMPLATE_SHA256, help="預期 chat_template.jinja SHA-256")
    pf.add_argument("--verify-model-hash", action="store_true", help="完整計算模型檔 SHA-256（大檔耗時）")
    pf.add_argument("--port", type=int, default=8089, help="建議 Basalt 伺服器監聽埠號")
    pf.add_argument("--alias", default=DEFAULT_MODEL_ALIAS, help="模型別名")

    rn = sub.add_parser("run", help="依審片輸入執行各級接觸表 AI 預審並寫入 ai_review.json")
    src = rn.add_mutually_exclusive_group(required=True)
    src.add_argument("--inputs", type=Path, help="clapperboard.review-inputs.v1 JSON 路徑（'-' 表標準輸入）")
    src.add_argument("--run", dest="run_dir", type=Path, help="已完工的 take 目錄（唯讀讀取 timeline.json 與接觸表）")
    rn.add_argument("--endpoint", default=None, help=f"OpenAI 相容端點 URL（預設 {DEFAULT_BASALT_ENDPOINT}）")
    rn.add_argument("--model", default=DEFAULT_MODEL_ALIAS, help="請求使用的模型名稱")
    rn.add_argument("--api-key-env", default=None, help="存放 API 金鑰的環境變數名稱")
    rn.add_argument("--out", type=Path, default=None, help="輸出 JSON 路徑（預設與接觸表同目錄的 ai_review.json）")
    rn.add_argument("--allow-remote", action="store_true", help="明確允許非本機端點（僅在獲授權時使用）")
    rn.add_argument("--dry-run", action="store_true", help="僅驗證輸入與圖片並組裝請求負載，不發出 HTTP 或寫檔")
    rn.add_argument("--timeout", type=float, default=180.0, help="單級 HTTP 逾時秒數（預設 %(default)s）")
    rn.add_argument("--max-tokens", type=int, default=512, help="單級最大輸出 token 數")
    rn.add_argument("--enable-thinking", action="store_true", help="啟用模型 thinking 模式")
    return ap


def main(argv=None) -> int:
    from clapperboard import utf8_stdio

    if argv is None:
        utf8_stdio()
    parser = _build_parser() if argv is None else _build_parser(prog="clapperboard ai-review")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "preflight":
            result = preflight(
                basalt_dir=args.basalt_dir,
                model_path=args.model_path,
                source_repo=args.source_repo or None,
                expected_model_sha256=args.expected_model_sha256 or None,
                expected_model_size=args.expected_model_size,
                expected_template_sha256=args.expected_template_sha256 or None,
                verify_model_hash=args.verify_model_hash,
                port=args.port,
                alias=args.alias,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["status"] == "READY" else 1

        api_key = None
        if args.api_key_env:
            api_key = os.environ.get(args.api_key_env, "")
            if not api_key:
                raise ProduceError(f"環境變數 {args.api_key_env} 未設定或為空")

        inputs = load_review_inputs(inputs_path=args.inputs, run_dir=args.run_dir)
        result = run_ai_review(
            inputs,
            endpoint=args.endpoint,
            model=args.model,
            out_path=args.out,
            api_key=api_key,
            allow_remote=args.allow_remote,
            dry_run=args.dry_run,
            timeout_s=args.timeout,
            max_tokens=args.max_tokens,
            enable_thinking=args.enable_thinking,
        )
    except (ProduceError, OSError, ValueError) as exc:
        print(f"AI 預審失敗：{exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
