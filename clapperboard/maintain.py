"""Local maintenance sessions backed by the existing Qwen4 Strata endpoint.

Layer A plans only whitelisted clapperboard commands and executes them after
approval. Layer B runs Qwen Code headless in a fresh Git worktree, runs the full
test suite and leaves an approved commit for the authorized integrator.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request
from uuid import uuid4

from clapperboard import ai_review, gpu, mesh, strata_runtime, tool_paths
from clapperboard.produce import ProduceError, sha256, write_json

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "runs" / "maintain"
SCHEMA = "clapperboard-maintain-session/1"
RECEIPT_SCHEMA = "clapperboard-maintain-receipt/1"
AGENT_RECEIPT_SCHEMA = "clapperboard-maintain-agent/1"
DEFAULT_PORT = 18089
LAYERS = ("A", "B")
MAX_PROBLEM = 4000
SESSION_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{6}\Z")
ALLOWED_TOOLS = ("read_file", "write_file", "replace", "glob", "grep_search",
                 "list_directory", "read_many_files")
TESTS_TIMEOUT = 1800
QWEN_TIMEOUT = 1800

_running_lock = threading.Lock()
_running: dict[str, threading.Thread] = {}
_action_lock = threading.Lock()
_actions: set[str] = set()


class MaintainError(ProduceError):
    """A maintenance session cannot continue."""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def session_root() -> Path:
    return RUNS


def server_state_path() -> Path:
    return RUNS / "server.json"


def configured_port() -> int:
    value = tool_paths.settings().get("maintain_port", DEFAULT_PORT)
    if type(value) is not int or not 0 <= value <= 65535:
        raise MaintainError("maintain_port 必須是 0 到 65535 的整數")
    return value


def _valid_id(session_id: str) -> str:
    if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
        raise ValueError("維護工作識別碼格式不正確")
    return session_id


def _session_path(session_id: str) -> Path:
    path = session_root() / _valid_id(session_id)
    if not path.resolve().is_relative_to(session_root().resolve()):
        raise ValueError("維護工作路徑超出 runs/maintain")
    return path


def _read_json(path: Path):
    return json.loads(path.read_bytes())


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, value, final_lf=True)


def _update(session: dict, **fields) -> dict:
    session.update(fields)
    session["updated_at"] = _now()
    _write_json(_session_path(session["id"]) / "session.json", session)
    return session


def create_session(layer: str, problem: str) -> dict:
    layer = (layer or "").upper()
    if layer not in LAYERS:
        raise ValueError("維護層級必須是 A 或 B")
    problem = (problem or "").strip()
    if not 0 < len(problem) <= MAX_PROBLEM:
        raise ValueError(f"請輸入 1 到 {MAX_PROBLEM} 字的問題描述")
    session_id = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + uuid4().hex[:6]
    session = {"schema": SCHEMA, "id": session_id, "layer": layer, "problem": problem,
               "state": "created", "created_at": _now(), "updated_at": _now(),
               "model": None, "endpoint": None, "max_context": None,
               "plan": None, "usage": None, "steps": [], "diff": None, "tests": None,
               "commit": None, "worktree": None, "error": None, "receipt": None,
               "approved_by": None, "approved_at": None}
    _session_path(session_id).mkdir(parents=True, exist_ok=False)
    _write_json(_session_path(session_id) / "session.json", session)
    return session


def load_session(session_id: str) -> dict:
    path = _session_path(session_id) / "session.json"
    if not path.is_file():
        raise ValueError(f"找不到維護工作：{session_id}")
    return _read_json(path)


def list_sessions(limit: int = 20) -> list[dict]:
    root = session_root()
    if not root.is_dir():
        return []
    rows = []
    for path in root.iterdir():
        if not path.is_dir() or not SESSION_ID.fullmatch(path.name):
            continue
        try:
            session = _read_json(path / "session.json")
        except (OSError, ValueError):
            continue
        rows.append({"id": session["id"], "layer": session["layer"], "state": session["state"],
                     "problem": session["problem"][:160], "updated_at": session["updated_at"]})
    rows.sort(key=lambda row: row["updated_at"], reverse=True)
    return rows[:limit]


def _public_session(session: dict) -> dict:
    return {key: session.get(key) for key in (
        "schema", "id", "layer", "problem", "state", "created_at", "updated_at",
        "model", "endpoint", "max_context", "plan", "usage", "steps", "diff", "tests",
        "commit", "worktree", "error", "receipt", "approved_by", "approved_at")}


def public_session(session_id: str) -> dict:
    session = load_session(session_id)
    return _public_session(session) | {"step_receipts": _session_public_steps(session)}


def artifact(session_id: str, name: str) -> bytes:
    if name not in {"diff.patch", "tests.log", "qwen.log", "plan.json", "context.json"}:
        raise ValueError("未知的維護產物")
    path = _session_path(session_id) / name
    if not path.is_file():
        raise ValueError(f"維護產物不存在：{name}")
    return path.read_bytes()


def _session_public_steps(session: dict) -> list[dict]:
    directory = _session_path(session["id"]) / "steps"
    rows = []
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            rows.append(_read_json(path))
        except (OSError, ValueError):
            continue
    return rows


# --- GPU/Strata endpoint -------------------------------------------------

def endpoint_base(endpoint: str) -> str:
    """Return the server root used for the authenticated health check."""
    suffix = "/v1/chat/completions"
    return endpoint[:-len(suffix)] if endpoint.endswith(suffix) else endpoint.rstrip("/")


def qwen_base(endpoint: str) -> str:
    """Return the OpenAI base URL Qwen Code appends /chat/completions to."""
    suffix = "/chat/completions"
    return endpoint[:-len(suffix)] if endpoint.endswith(suffix) else endpoint.rstrip("/")


def _health(endpoint: str, token: str, timeout: float = 2.0) -> dict:
    opener = build_opener(ProxyHandler({}), ai_review._NoRedirect())
    request = Request(endpoint_base(endpoint) + "/health",
                      headers={"Authorization": f"Bearer {token}"})
    try:
        with opener.open(request, timeout=timeout) as response:
            body = json.load(response)
    except HTTPError as exc:
        exc.close()
        return {"reachable": True, "loaded": False, "detail": f"HTTP {exc.code}"}
    except (OSError, ValueError) as exc:
        return {"reachable": False, "loaded": False, "detail": str(exc)}
    return {"reachable": True, "loaded": bool(body.get("loaded")), "health": body}


def _port_busy(port: int) -> bool:
    if port == 0:
        return False
    with socket.socket() as sock:
        sock.settimeout(0.2)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _server_state() -> dict | None:
    try:
        state = _read_json(server_state_path())
    except (OSError, ValueError):
        return None
    return state if isinstance(state, dict) and state.get("token") else None


def _write_server(state: dict) -> None:
    _write_json(server_state_path(), state)


def _remove_server(owner: str) -> None:
    state = _server_state()
    if state and state.get("owner") == owner:
        try:
            server_state_path().unlink()
        except OSError:
            pass


@contextmanager
def model_server(directory: Path, *, port: int | None = None, engine: str = "llm"):
    """Reuse a healthy local endpoint or start one inside the shared GPU lease."""
    port = configured_port() if port is None else port
    state = _server_state()
    if state:
        health = _health(state["endpoint"], state["token"])
        if health["loaded"] and state.get("port") != port:
            raise MaintainError(f"本地模型已在 127.0.0.1:{state.get('port')} 執行；請沿用該端點或先停止")
        if state.get("port") == port:
            if health["loaded"]:
                yield {"endpoint": state["endpoint"], "token": state["token"],
                       "model": state.get("model"), "max_context": state.get("max_context"),
                       "started": False}
                return
            if health["reachable"]:
                raise MaintainError("本地模型端點已開啟但未就緒；請先停止舊的 maintain serve 再重試")
    if _port_busy(port):
        raise MaintainError(f"127.0.0.1:{port} 已被其他程序占用，無法啟動本地維護模型")

    provenance = {}
    provider = strata_runtime.selected_provider()
    if provider == strata_runtime.NAME:
        with strata_runtime.server(directory, provenance, port=port, engine=engine) as token:
            info = {"endpoint": provenance["endpoint"], "token": token,
                    "model": strata_runtime.MODEL, "max_context": provenance.get("max_context")}
            owner = "maintain-" + uuid4().hex[:12]
            _write_server({"schema": "clapperboard-maintain-server/1", "owner": owner,
                           "pid": os.getpid(), "port": port, "endpoint": info["endpoint"],
                           "token": token, "model": info["model"],
                           "max_context": info["max_context"], "started_at": _now()})
            try:
                yield info | {"started": True, "provenance": provenance}
            finally:
                _remove_server(owner)
    else:
        from clapperboard import local_art_review

        with local_art_review._basalt(directory, provenance, max_context=32768) as token:
            info = {"endpoint": provenance["endpoint"], "token": token,
                    "model": ai_review.DEFAULT_MODEL_ALIAS,
                    "max_context": provenance.get("max_context")}
            owner = "maintain-" + uuid4().hex[:12]
            _write_server({"schema": "clapperboard-maintain-server/1", "owner": owner,
                           "pid": os.getpid(), "port": port, "endpoint": info["endpoint"],
                           "token": token, "model": info["model"],
                           "max_context": info["max_context"], "started_at": _now()})
            try:
                yield info | {"started": True, "provenance": provenance}
            finally:
                _remove_server(owner)


def configured_context() -> int | None:
    try:
        root = strata_runtime.runtime_root()
        _, _, config, _ = strata_runtime.staged_paths(root)
        profile = _read_json(config)
        args = profile.get("args") or []
        return int(args[args.index("--max-context") + 1])
    except (OSError, ValueError, KeyError, IndexError, TypeError, ProduceError):
        return None


def gpu_state() -> dict:
    try:
        with mesh.system_guard() as guard:
            owner = gpu._busy_owner(guard)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ProduceError):
        return {"state": "unknown"}
    if not owner:
        return {"state": "free"}
    safe = {key: owner.get(key) for key in ("engine", "pid", "process_name", "acquired_at", "state")
            if owner.get(key) is not None}
    return {"state": "busy", "holder": safe}


def status() -> dict:
    state = _server_state()
    available = False
    detail = "本地模型未啟動"
    endpoint = f"http://127.0.0.1:{configured_port()}/v1/chat/completions"
    max_context = configured_context() if strata_runtime.selected_provider() == strata_runtime.NAME else None
    model = strata_runtime.MODEL if strata_runtime.selected_provider() == strata_runtime.NAME else ai_review.DEFAULT_MODEL_ALIAS
    if state:
        health = _health(state["endpoint"], state["token"])
        available = health["loaded"]
        detail = "已就緒" if available else f"端點未就緒：{health['detail']}"
        endpoint = state["endpoint"]
        max_context = state.get("max_context")
        model = state.get("model") or model
    with _running_lock:
        active = sorted(_running)
    gpu_info = gpu_state()
    if not available and not state and gpu_info.get("state") == "busy" and (
            gpu_info.get("holder") or {}).get("engine") == "llm":
        detail = "本地模型啟動中"
    return {"available": available, "detail": detail, "model": model, "endpoint": endpoint,
            "context": {"max_context": max_context, "prefill": strata_runtime.PREFILL},
            "gpu": gpu_info, "queue": {"active_sessions": len(active), "active": active},
            "start_command": "python -m clapperboard maintain serve",
            "sessions": list_sessions()}


# --- Layer A plan --------------------------------------------------------

def _json_command(argv: list[str], timeout: float = 180) -> dict:
    command = [sys.executable, "-m", "clapperboard", "--json", *argv]
    try:
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"命令逾時：{' '.join(argv)}"}
    try:
        payload = json.loads(result.stdout)
    except ValueError:
        payload = {"result": result.stdout[-4000:], "ok": result.returncode == 0}
    payload.setdefault("ok", result.returncode == 0)
    if result.returncode and "error" not in payload:
        payload["error"] = (result.stderr or result.stdout)[-1000:]
    return payload


def _recent_logs(limit: int = 3) -> list[dict]:
    rows = []
    runs = ROOT / "runs"
    if not runs.is_dir():
        return rows
    candidates = sorted((path for path in runs.rglob("*.log")
                         if path.is_file() and path.stat().st_size <= 8 * 1024 * 1024),
                        key=lambda path: path.stat().st_mtime, reverse=True)
    for path in candidates[:limit]:
        try:
            with path.open("rb") as handle:
                handle.seek(max(0, path.stat().st_size - 6000))
                tail = handle.read().decode("utf-8", errors="replace")
        except OSError:
            continue
        rows.append({"path": path.relative_to(ROOT).as_posix(), "tail": tail[-4000:]})
    return rows


def diagnostics() -> dict:
    """Collect bounded read-only evidence for a layer A plan."""
    doctor = _json_command(["doctor"])
    capabilities = _json_command(["capability", "list"])
    repairs = _json_command(["repair", "find", ""])
    dependencies = _json_command(["dependencies", "status"], timeout=300)
    caps = capabilities.get("result") if isinstance(capabilities.get("result"), list) else []
    if isinstance(caps, list):
        caps = [{"id": row.get("id"), "status": row.get("status"),
                 "stale": bool(row.get("stale_sources")),
                 "resolvers": {name: {"status": value.get("status"), "ready": value.get("ready")}
                               for name, value in (row.get("resolver") or {}).items()}}
                for row in caps]
    repair_rows = repairs.get("result") if isinstance(repairs.get("result"), list) else []
    repair_rows = [{"id": row.get("id"), "symptom": row.get("symptom"),
                    "result": row.get("result")} for row in repair_rows[:8]
                   if isinstance(row, dict)]
    dep = dependencies.get("result") if isinstance(dependencies.get("result"), dict) else {}
    if isinstance(dep, dict):
        comfy = dep.get("comfyui") if isinstance(dep.get("comfyui"), dict) else {}
        dep = {"comfyui": {"path": comfy.get("path"), "available": comfy.get("available")},
               "models_root": dep.get("models_root"),
               "model_folder_choices": (dep.get("model_folder_choices") or [])[:6],
               "hardware": dep.get("hardware"),
               "capabilities": {name: {"id": value.get("id"), "status": value.get("status"),
                                       "blockers": [item.get("code") for item in value.get("blockers") or []]}
                                for name, value in (dep.get("capabilities") or {}).items()}}
    raw = doctor.get("result") if isinstance(doctor.get("result"), dict) else {}
    comfy = raw.get("comfyui") if isinstance(raw.get("comfyui"), dict) else {}
    sound = raw.get("sound") if isinstance(raw.get("sound"), dict) else {}
    observed = raw.get("observed") if isinstance(raw.get("observed"), dict) else {}
    image = raw.get("image_analysis") if isinstance(raw.get("image_analysis"), dict) else {}
    doctor_result = {"ok": raw.get("ok"), "version": raw.get("version"),
                     "messages": (raw.get("messages") or [])[:8],
                     "missing": (raw.get("missing") or [])[:12],
                     "model_endpoint": raw.get("model_endpoint"),
                     "comfyui": {"path": comfy.get("path"), "available": comfy.get("available")},
                     "sound": {"available": sound.get("available"), "missing": (sound.get("missing") or [])[:4]},
                     "observed": {"available": observed.get("available"),
                                  "missing": (observed.get("missing") or [])[:4]},
                     "image_analysis": {"available": image.get("available"),
                                        "missing": (image.get("missing") or [])[:4]}}
    context = {"doctor": {"ok": doctor.get("ok"), "result": doctor_result, "error": doctor.get("error")},
               "capabilities": caps, "repairs": repair_rows,
               "dependencies": {"ok": dependencies.get("ok"), "result": dep, "error": dependencies.get("error")},
               "logs": _recent_logs(limit=2)}
    if len(json.dumps(context, ensure_ascii=False)) > 24000:
        context["capabilities"] = context["capabilities"][:20]
        context["repairs"] = context["repairs"][:4]
        context["logs"] = []
    return context


def _path_arg(value: str, *, comfyui: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("路徑不可為空")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError("請提供完整路徑")
    path = path.resolve()
    forbidden = (Path("D:/LS5"), Path("D:/DimensionZero"))
    if any(path == root or path.is_relative_to(root) for root in forbidden):
        raise ValueError("不可修改唯讀專案路徑")
    if not path.is_dir():
        raise ValueError(f"資料夾不存在：{path}")
    if path.parent == path:
        raise ValueError("不可使用磁碟根目錄")
    if comfyui and not (path / "main.py").is_file():
        raise ValueError(f"不是 ComfyUI 目錄（缺 main.py）：{path}")
    return str(path)


def _name_arg(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,63}", value):
        raise ValueError("名稱格式不正確")
    return value


def _query_arg(value: str) -> str:
    if not isinstance(value, str) or len(value) > 200 or value.startswith("-"):
        raise ValueError("查詢字串格式不正確")
    return value


def _work_arg(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value):
        raise ValueError("作品識別名稱格式不正確")
    return value


def _take_arg(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("take 識別名稱格式不正確")
    return value


def _argv_doctor(args):
    if args:
        raise ValueError("doctor 不接受參數")
    return ["doctor"]


def _argv_capability_show(args):
    return ["capability", "show", _name_arg(_one(args))]


def _argv_capability_ensure(args):
    return ["capability", "ensure", _name_arg(_one(args))]


def _argv_repair_find(args):
    if len(args) > 1:
        raise ValueError("repair find 最多一個查詢")
    return ["repair", "find"] + ([_query_arg(args[0])] if args else [])


def _argv_status(args):
    if not 1 <= len(args) <= 2:
        raise ValueError("status 需要作品，可再給 take")
    argv = ["status", _work_arg(args[0])]
    if len(args) == 2:
        argv += ["--take", _take_arg(args[1])]
    return argv


def _argv_dependencies_status(args):
    if args:
        raise ValueError("dependencies status 不接受參數")
    return ["dependencies", "status"]


def _argv_dependencies_comfyui(args):
    if not 1 <= len(args) <= 2:
        raise ValueError("use-comfyui 需要 ComfyUI 目錄，可再給 python.exe")
    argv = ["dependencies", "use-comfyui", _path_arg(args[0], comfyui=True)]
    if len(args) == 2:
        python = Path(args[1]).expanduser()
        if not python.is_absolute() or not python.is_file():
            raise ValueError("python 必須是現有檔案的完整路徑")
        argv += ["--python", str(python.resolve())]
    return argv


def _argv_dependencies_models(args):
    return ["dependencies", "set-models", _path_arg(_one(args))]


def _argv_comfyui_locate(args):
    if args:
        raise ValueError("comfyui locate 不接受參數")
    return ["comfyui", "locate"]


def _one(args):
    if len(args) != 1:
        raise ValueError("此命令需要一個參數")
    return args[0]


WHITELIST = {
    "doctor": _argv_doctor,
    "capability-show": _argv_capability_show,
    "capability-ensure": _argv_capability_ensure,
    "repair-find": _argv_repair_find,
    "status": _argv_status,
    "dependencies-status": _argv_dependencies_status,
    "dependencies-use-comfyui": _argv_dependencies_comfyui,
    "dependencies-set-models": _argv_dependencies_models,
    "comfyui-locate": _argv_comfyui_locate,
}

PLAN_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["summary", "diagnosis", "steps", "verify"],
    "properties": {
        "summary": {"type": "string"},
        "diagnosis": {"type": "string"},
        "steps": {"type": "array", "minItems": 1, "maxItems": 5,
                  "items": {"type": "object", "additionalProperties": False,
                            "required": ["command", "args", "reason"],
                            "properties": {"command": {"type": "string", "enum": sorted(WHITELIST)},
                                           "args": {"type": "array", "maxItems": 2,
                                                    "items": {"type": "string"}},
                                           "reason": {"type": "string"}}}},
        "verify": {"type": "array", "maxItems": 3,
                   "items": {"type": "object", "additionalProperties": False,
                             "required": ["command", "args", "reason"],
                             "properties": {"command": {"type": "string", "enum": sorted(WHITELIST)},
                                            "args": {"type": "array", "maxItems": 2,
                                                     "items": {"type": "string"}},
                                            "reason": {"type": "string"}}}},
    },
}


def _step(value) -> dict:
    if not isinstance(value, dict) or set(value) != {"command", "args", "reason"}:
        raise ValueError("計畫步驟欄位不正確")
    command, args, reason = value["command"], value["args"], value["reason"]
    if command not in WHITELIST or not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise ValueError("計畫步驟不在白名單")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("計畫步驟缺少理由")
    argv = WHITELIST[command](args)
    return {"command": command, "args": args, "reason": reason.strip()[:300], "argv": argv}


def validate_plan(plan) -> dict:
    if not isinstance(plan, dict) or set(plan) != {"summary", "diagnosis", "steps", "verify"}:
        raise ValueError("維護計畫欄位不正確")
    for key in ("summary", "diagnosis"):
        if not isinstance(plan[key], str) or not plan[key].strip():
            raise ValueError("維護計畫缺少摘要或診斷")
    if not isinstance(plan["steps"], list) or not 1 <= len(plan["steps"]) <= 5:
        raise ValueError("維護計畫需要 1 到 5 個步驟")
    if not isinstance(plan["verify"], list) or len(plan["verify"]) > 3:
        raise ValueError("維護計畫的驗證步驟過多")
    return {"summary": plan["summary"].strip()[:300], "diagnosis": plan["diagnosis"].strip()[:2000],
            "steps": [_step(step) for step in plan["steps"]],
            "verify": [_step(step) for step in plan["verify"]]}


def _request_plan(problem: str, context: dict, info: dict) -> tuple[dict, dict]:
    messages = [
        {"role": "system", "content": (
            "你是拍板 Clapperboard 的本機維護者。只能提出下列白名單命令："
            + "、".join(sorted(WHITELIST))
            + "。先依證據診斷，再給最少步驟。不得提出安裝、下載、刪除、外部網路或 GPU 指令。"
              "不清楚時只提出讀取檢查，不要臆測修復。只輸出 JSON。")},
        {"role": "user", "content": (
            f"使用者問題：{problem}\n\n目前證據：\n"
            + json.dumps(context, ensure_ascii=False)
            + "\n\n請回傳 summary、diagnosis、steps、verify。每個步驟含 command、args、reason。")},
    ]
    body = {"model": info["model"], "messages": messages, "temperature": 0, "max_tokens": 2048,
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "maintain_plan", "strict": True, "schema": PLAN_SCHEMA}},
            "chat_template_kwargs": {"enable_thinking": False}}
    if info["model"] == strata_runtime.MODEL:
        body["reasoning_effort"] = "none"
    response = ai_review.post_chat(info["endpoint"], body, timeout_s=900, api_key=info["token"])
    choice = ai_review.chat_choice(response)
    text = choice["message"]["content"].strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL | re.IGNORECASE)
    raw = fenced.group(1) if fenced else text
    return validate_plan(json.loads(raw)), response.get("usage", {})


def _plan_layer_a(session: dict) -> None:
    directory = _session_path(session["id"])
    _update(session, state="planning")
    context = diagnostics()
    _write_json(directory / "context.json", context)
    with model_server(directory) as info:
        _update(session, model=info["model"], endpoint=info["endpoint"],
                max_context=info.get("max_context"))
        plan, usage = _request_plan(session["problem"], context, info)
    _write_json(directory / "plan.json", plan)
    _update(session, state="planned", plan=plan, usage=usage)


# --- Layer A execution ---------------------------------------------------

def _run_cli(argv: list[str], *, cwd: Path, timeout: float = 600) -> dict:
    started = time.monotonic()
    try:
        result = subprocess.run([sys.executable, "-m", "clapperboard", *argv], cwd=cwd,
                                capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=timeout)
        return {"argv": argv, "returncode": result.returncode, "seconds": round(time.monotonic() - started, 3),
                "stdout": result.stdout[-12000:], "stderr": result.stderr[-6000:]}
    except subprocess.TimeoutExpired:
        return {"argv": argv, "returncode": None, "seconds": round(time.monotonic() - started, 3),
                "stdout": "", "stderr": f"命令逾時（{timeout:g} 秒）"}


def execute_steps(session: dict, steps: list[dict], kind: str) -> list[dict]:
    directory = _session_path(session["id"]) / "steps"
    directory.mkdir(parents=True, exist_ok=True)
    rows = []
    for index, step in enumerate(steps, 1):
        if "argv" not in step:
            step = _step({key: step[key] for key in ("command", "args", "reason")})
        result = _run_cli(step["argv"], cwd=ROOT)
        row = {"kind": kind, "index": index, "command": step["command"], "args": step["args"],
               "reason": step["reason"], **result, "ok": result["returncode"] == 0}
        _write_json(directory / f"{kind}-{index:02d}.json", row)
        rows.append(row)
        if not row["ok"]:
            break
    return rows


def _execute_layer_a(session: dict, *, actor: str) -> dict:
    if session["state"] != "planned":
        raise MaintainError("維護工作不在待核准狀態")
    _update(session, state="executing", approved_by=actor, approved_at=_now())
    steps = execute_steps(session, session["plan"]["steps"], "step")
    session["steps"] = steps
    ok = all(row["ok"] for row in steps)
    verify = []
    if ok:
        verify = execute_steps(session, session["plan"]["verify"], "verify")
        ok = all(row["ok"] for row in verify)
    session["steps"] = steps + verify
    if not ok:
        failed = next(row for row in steps + verify if not row["ok"])
        _update(session, state="failed", error=f"步驟失敗：{failed['command']}（exit {failed['returncode']}）")
    else:
        _update(session, state="done", error=None)
    return write_receipt(session)


# --- Layer B patch -------------------------------------------------------

def _git(*args, cwd: Path = ROOT, check: bool = True, timeout: float = 120) -> subprocess.CompletedProcess:
    result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=timeout)
    if check and result.returncode:
        raise MaintainError((result.stderr or result.stdout).strip()[:2000] or "Git 命令失敗")
    return result


def _require_source_checkout() -> None:
    if not (ROOT / ".git").exists():
        raise MaintainError("層 B 需要 Git 原始碼 checkout；安裝版請使用層 A")
    result = _git("rev-parse", "--show-toplevel", check=False)
    if result.returncode or Path(result.stdout.strip()).resolve() != ROOT.resolve():
        raise MaintainError("層 B 需要在 checkout 根目錄執行")


def _worktrees_root() -> Path:
    return ROOT.parent / (ROOT.name + "-wt")


def _create_worktree(session: dict) -> dict:
    _require_source_checkout()
    base = _git("rev-parse", "HEAD").stdout.strip()
    root = _worktrees_root()
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"maintain-{session['id']}"
    branch = f"maintain/{session['id']}"
    if path.exists():
        raise MaintainError(f"維護工作樹已存在：{path}")
    _git("worktree", "add", "-b", branch, str(path), base)
    runtime = path / "runtime"
    shared = mesh.shared_root() / "runtime"
    if shared.is_dir() and not runtime.exists():
        if os.name == "nt":
            created = subprocess.run(["cmd", "/c", "mklink", "/J", str(runtime), str(shared)],
                                     capture_output=True, text=True, encoding="utf-8", errors="replace")
            if created.returncode:
                _git("worktree", "remove", "--force", str(path), check=False)
                _git("branch", "-D", branch, check=False)
                raise MaintainError("無法建立 runtime junction：" + (created.stderr or created.stdout).strip())
        else:
            os.symlink(shared, runtime, target_is_directory=True)
    return {"path": str(path), "branch": branch, "base": base}


def _remove_worktree(worktree: dict) -> None:
    path = Path(worktree["path"])
    root = _worktrees_root().resolve()
    if not path.resolve().is_relative_to(root) or not path.name.startswith("maintain-"):
        raise MaintainError("維護工作樹路徑不正確，拒絕移除")
    runtime = path / "runtime"
    linked = runtime.exists() and (runtime.is_symlink() or getattr(runtime, "is_junction", lambda: False)())
    if linked:
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "rmdir", str(runtime)], capture_output=True)
        else:
            runtime.unlink()
    _git("worktree", "remove", "--force", str(path), check=False)
    _git("branch", "-D", worktree["branch"], check=False)


def qwen_environment(info: dict) -> dict:
    base = qwen_base(info["endpoint"])
    return {"OPENAI_BASE_URL": base, "OPENAI_API_KEY": info["token"],
            "OPENAI_MODEL": info["model"], "OPENAI_TIMEOUT_MS": "900000"}


def run_qwen(cwd: Path, prompt: str, info: dict, log_path: Path, *,
             approval_mode: str = "default", allowed_tools: tuple[str, ...] = ALLOWED_TOOLS,
             timeout: float = QWEN_TIMEOUT) -> dict:
    binary = shutil.which("qwen")
    if not binary:
        raise MaintainError("找不到 qwen；請先安裝 Qwen Code CLI")
    argv = [binary, "--bare", "--approval-mode", approval_mode,
            "--output-format", "json"]
    if allowed_tools:
        for tool in allowed_tools:
            argv.extend(["--allowed-tools", tool])
    env = os.environ | qwen_environment(info) | {"NO_PROXY": "127.0.0.1,localhost"}
    started = time.monotonic()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as log:
        try:
            result = subprocess.run(argv, cwd=cwd, env=env, input=prompt.encode("utf-8"),
                                    stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
            returncode = result.returncode
        except subprocess.TimeoutExpired:
            returncode = None
    seconds = round(time.monotonic() - started, 3)
    usage = _qwen_usage(log_path)
    return {"returncode": returncode, "seconds": seconds, "usage": usage,
            "log": log_path, "timeout": returncode is None}


def _qwen_usage(log_path: Path) -> dict:
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    try:
        events = json.loads(text)
    except ValueError:
        events = None
    if isinstance(events, dict):
        events = [events]
    if isinstance(events, list):
        for event in reversed(events):
            if not isinstance(event, dict):
                continue
            candidates = [event.get("usage")]
            message = event.get("message")
            if isinstance(message, dict):
                candidates.append(message.get("usage"))
            for candidate in candidates:
                if isinstance(candidate, dict) and candidate:
                    return candidate
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        for candidate in (value.get("usage"), value.get("stats"), value.get("result", {}).get("usage")
                          if isinstance(value.get("result"), dict) else None):
            if isinstance(candidate, dict):
                return candidate
    return {}


def _patch_prompt(problem: str, base: str) -> str:
    return f"""你是拍板 Clapperboard 的本機維護者，在專用的 Git 工作樹內修補程式。

問題：{problem}

基準 commit：{base}

限制：
- 只修改目前工作目錄內的檔案。不要碰 runtime、models、runs、權重或 D:\\LS5。
- 不要執行 shell 命令、不要連外網路；測試由呼叫者統一執行。
- 保持最小差異，必要時補上測試。
- 修改完成後用一兩句話說明改了什麼。"""


def _collect_diff(path: Path) -> tuple[bytes, list[str]]:
    _git("add", "-A", cwd=path)
    try:
        diff = subprocess.run(["git", "-C", str(path), "diff", "--cached", "--binary", "HEAD"],
                              capture_output=True, timeout=120)
        files = _git("diff", "--cached", "--name-only", "HEAD", cwd=path).stdout.split()
    finally:
        _git("reset", cwd=path, check=False)
    return diff.stdout, files


def run_tests(path: Path, log_path: Path) -> dict:
    started = time.monotonic()
    env = os.environ | {"PYTHONPATH": str(path)}
    command = [sys.executable, "-B", "-m", "unittest", "discover", "-p", "test_*.py"]
    with log_path.open("w", encoding="utf-8", errors="replace") as log:
        try:
            result = subprocess.run(command, cwd=path / "tests", env=env, stdout=log,
                                    stderr=subprocess.STDOUT, timeout=TESTS_TIMEOUT)
            returncode = result.returncode
        except subprocess.TimeoutExpired:
            returncode = None
    text = log_path.read_text(encoding="utf-8", errors="replace")
    match = re.search(r"Ran (\d+) tests? in", text)
    failed = re.search(r"FAILED \(([^)]*)\)", text)
    return {"command": " ".join(command), "returncode": returncode,
            "seconds": round(time.monotonic() - started, 3), "passed": returncode == 0,
            "tests": int(match[1]) if match else None,
            "failed": failed[1] if failed else None, "output_tail": text[-6000:]}


def _patch_layer_b(session: dict) -> None:
    directory = _session_path(session["id"])
    _update(session, state="planning")
    worktree = _create_worktree(session)
    _update(session, state="patching", worktree=worktree)
    prompt = _patch_prompt(session["problem"], worktree["base"])
    try:
        with model_server(directory) as info:
            _update(session, model=info["model"], endpoint=info["endpoint"],
                    max_context=info.get("max_context"))
            run = run_qwen(Path(worktree["path"]), prompt, info, directory / "qwen.log")
    except Exception:
        _update(session, state="failed", worktree=worktree)
        raise
    if run["returncode"] is None:
        _update(session, state="failed", worktree=worktree, error="Qwen Code 執行逾時")
        return
    if run["returncode"] != 0:
        _update(session, state="failed", worktree=worktree,
                error=f"Qwen Code 結束碼 {run['returncode']}，詳見 qwen.log")
        return
    patch, files = _collect_diff(Path(worktree["path"]))
    if not patch.strip():
        _update(session, state="failed", worktree=worktree, error="Qwen Code 沒有修改任何檔案")
        return
    (directory / "diff.patch").write_bytes(patch)
    tests = run_tests(Path(worktree["path"]), directory / "tests.log")
    _write_json(directory / "tests.json", tests)
    diff = {"sha256": sha256(directory / "diff.patch"), "files": files,
            "bytes": len(patch), "patch": "diff.patch"}
    session_diff = diff | {"stat": _git("diff", "--stat", "HEAD", cwd=Path(worktree["path"]),
                                        check=False).stdout[-2000:]}
    _update(session, diff=session_diff, tests=tests, usage=run.get("usage"),
            state="awaiting_approval" if tests["passed"] else "failed",
            error=None if tests["passed"] else "全套測試未通過")
    if tests["passed"]:
        write_receipt(session)


def _approve_layer_b(session: dict, *, actor: str) -> dict:
    if session["state"] != "awaiting_approval" or not session["diff"] or not session["tests"]["passed"]:
        raise MaintainError("這項程式修補尚未通過全套測試，不能核准")
    path = Path(session["worktree"]["path"])
    _git("add", "-A", cwd=path)
    message = f"Local maintain {session['id']}: {session['problem'].splitlines()[0][:100]}"
    identity = []
    for key, value in (("user.name", "Clapperboard Maintainer"),
                       ("user.email", "maintainer@local")):
        if not _git("config", key, cwd=path, check=False).stdout.strip():
            identity.extend(["-c", f"{key}={value}"])
    _git(*identity, "commit", "-m", message, cwd=path)
    commit = _git("rev-parse", "HEAD", cwd=path).stdout.strip()
    _update(session, state="approved", commit=commit, approved_by=actor, approved_at=_now())
    session["merge_command"] = f"git -C {ROOT} merge --ff-only {commit}"
    return write_receipt(session)


# --- Receipts and approvals ---------------------------------------------

def write_receipt(session: dict) -> dict:
    directory = _session_path(session["id"])
    receipt = {"schema": RECEIPT_SCHEMA, "generated_at": _now(),
               "session": _public_session(session),
               "steps": _session_public_steps(session),
               "merge_command": session.get("merge_command")}
    path = directory / "receipt.json"
    _write_json(path, receipt)
    digest = sha256(path)
    session["receipt"] = {"path": path.relative_to(ROOT).as_posix(), "sha256": digest}
    _update(session, receipt=session["receipt"])
    return session


def approve(session_id: str, *, actor: str = "user") -> dict:
    session = load_session(session_id)
    if session["layer"] == "A":
        return _execute_layer_a(session, actor=actor)
    return _approve_layer_b(session, actor=actor)


def reject(session_id: str, *, actor: str = "user") -> dict:
    session = load_session(session_id)
    if session["state"] in ("approved", "rejected"):
        raise MaintainError("維護工作已結束，不能拒絕")
    if session["layer"] == "B" and session.get("worktree"):
        _remove_worktree(session["worktree"])
    _update(session, state="rejected", approved_by=actor, approved_at=_now())
    return write_receipt(session)


def _run_session(session_id: str) -> None:
    try:
        session = load_session(session_id)
        if session["layer"] == "A":
            _plan_layer_a(session)
        else:
            _patch_layer_b(session)
    except Exception as exc:
        try:
            session = load_session(session_id)
            _update(session, state="failed", error=str(exc)[:2000])
            write_receipt(session)
        except Exception:
            pass
        raise
    finally:
        with _running_lock:
            _running.pop(session_id, None)


def start_session(layer: str, problem: str) -> dict:
    with _running_lock:
        if _running:
            raise MaintainError("已有本地維護工作進行中，請先等待或拒絕")
        session = create_session(layer, problem)
        thread = threading.Thread(target=_run_session, args=(session["id"],), daemon=True,
                                  name=f"maintain-{session['id']}")
        _running[session["id"]] = thread
        thread.start()
    return session


def wait_session(session_id: str, timeout: float | None = None) -> dict:
    with _running_lock:
        thread = _running.get(_valid_id(session_id))
    if thread:
        thread.join(timeout)
    return load_session(session_id)


def _start_action(name: str, action, *args, **kwargs) -> None:
    key = f"{name}:{args[0]}"
    with _action_lock:
        if key in _actions:
            raise MaintainError("這項維護動作已在執行")
        _actions.add(key)

    def run():
        try:
            action(*args, **kwargs)
        finally:
            with _action_lock:
                _actions.discard(key)

    threading.Thread(target=run, daemon=True, name=key).start()


def approve_async(session_id: str, *, actor: str = "user") -> None:
    load_session(session_id)
    _start_action("approve", approve, session_id, actor=actor)


def reject_async(session_id: str, *, actor: str = "user") -> None:
    load_session(session_id)
    _start_action("reject", reject, session_id, actor=actor)


# --- Agent bridge (M1) ---------------------------------------------------

def agent(cwd: Path, prompt: str, *, approval_mode: str = "yolo",
          allowed_tools: tuple[str, ...] = ()) -> dict:
    """Run Qwen Code against Strata with injected environment and record the run."""
    cwd = Path(cwd).resolve()
    if not cwd.is_dir():
        raise MaintainError(f"工作目錄不存在：{cwd}")
    run_id = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + uuid4().hex[:6]
    directory = RUNS / "agent" / run_id
    directory.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    success = False
    error = None
    usage = {}
    try:
        with model_server(directory) as info:
            _write_json(directory / "endpoint.json", {
                "model": info["model"], "max_context": info.get("max_context"),
                "endpoint": info["endpoint"], "started": info["started"]})
            run = run_qwen(cwd, prompt, info, directory / "qwen.log",
                           approval_mode=approval_mode, allowed_tools=allowed_tools)
            usage = run.get("usage") or {}
            success = run["returncode"] == 0
            if not success:
                error = f"Qwen Code 結束碼 {run['returncode']}"
    except Exception as exc:
        error = str(exc)[:2000]
        raise
    finally:
        receipt = {"schema": AGENT_RECEIPT_SCHEMA, "id": run_id, "cwd": str(cwd),
                   "model": strata_runtime.MODEL, "started_at": _now(),
                   "seconds": round(time.monotonic() - started, 3),
                   "success": success, "usage": usage, "error": error,
                   "log": (directory / "qwen.log").relative_to(ROOT).as_posix()}
        _write_json(directory / "receipt.json", receipt)
        record_agent_run(receipt)
    return receipt


def record_agent_run(receipt: dict) -> dict:
    """Record tokens, time and outcome in the existing operational runtime index."""
    from clapperboard import operational_knowledge as knowledge
    from clapperboard import visual

    path = RUNS / "agent" / receipt["id"] / "receipt.json"
    digest = sha256(path)
    prompt = "本機 Qwen Code 以注入的 Strata 端點在 Git 工作樹完成維護工作並回報用量與結果。"
    row = {"id": "capability:local-maintainer", "level": "OUTPUT_PRODUCED",
           "prompt": prompt, "negative": "",
           "sha256": knowledge._prompt_hash(prompt, ""),
           "prompt_fingerprint": knowledge.PROMPT_FINGERPRINT,
           "conditions": "Windows 11 / Qwen4-35B-A3B Strata，GPU 租約 kind=llm，Qwen Code 0.29.4。",
           "hardware": "RTX 5070 12 GB / SM120",
           "limits": "只代表已記錄的一次本機維護執行；不代表使用者驗收。",
           "sources": [{"kind": "file", "path": path.relative_to(ROOT).as_posix(), "sha256": digest}],
           "models": [strata_runtime.MODEL], "facets": {}, "tags": ["local-maintainer"],
           "metrics": {"seconds": receipt["seconds"], "success": receipt["success"],
                       "tokens": receipt.get("usage", {}).get("total_tokens")}}
    index = knowledge.RUNTIME_INDEX
    index.parent.mkdir(parents=True, exist_ok=True)
    with knowledge.records_guard(index):
        known = {item["id"]: item for item in visual.read_records(index)}
        known[row["id"]] = row
        knowledge._save_rows(index, known)
    return row


# --- CLI -----------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clapperboard maintain", description="本機 Qwen4 維護：層 A 作業維護、層 B 程式修補")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status", help="顯示端點、模型、GPU 租約與最近工作")
    commands.add_parser("list", help="列出維護工作")
    show = commands.add_parser("show", help="讀取一項維護工作")
    show.add_argument("id")
    run = commands.add_parser("run", help="建立並執行一項維護工作")
    run.add_argument("--layer", required=True, choices=LAYERS)
    run.add_argument("--problem")
    run.add_argument("--problem-file", type=Path)
    run.add_argument("--approve", action="store_true", help="計畫或修補完成後直接核准")
    run.add_argument("--wait", action="store_true", help="等待背景工作完成")
    approve = commands.add_parser("approve", help="核准計畫或修補")
    approve.add_argument("id")
    approve.add_argument("--actor", default="user")
    reject = commands.add_parser("reject", help="拒絕並丟棄")
    reject.add_argument("id")
    reject.add_argument("--actor", default="user")
    serve = commands.add_parser("serve", help="在既有 GPU 租約下啟動本機模型端點")
    serve.add_argument("--port", type=int, default=None)
    bridge = commands.add_parser("agent", help="以注入的 Strata 端點啟動 Qwen Code")
    bridge.add_argument("--cwd", type=Path, required=True)
    bridge.add_argument("--prompt-file", type=Path, required=True)
    bridge.add_argument("--approval-mode", default="yolo",
                        choices=("default", "auto-edit", "auto", "yolo", "plan"))
    return parser


def _problem(args) -> str:
    if args.problem_file:
        return args.problem_file.read_text(encoding="utf-8")
    return args.problem or ""


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.action == "status":
            print(json.dumps(status(), ensure_ascii=False, indent=2))
        elif args.action == "list":
            print(json.dumps(list_sessions(), ensure_ascii=False, indent=2))
        elif args.action == "show":
            print(json.dumps(_public_session(load_session(args.id)) | {
                "step_receipts": _session_public_steps(load_session(args.id))},
                ensure_ascii=False, indent=2))
        elif args.action == "run":
            session = start_session(args.layer, _problem(args))
            print(json.dumps(_public_session(session), ensure_ascii=False, indent=2))
            if args.approve or args.wait or not sys.stdout.isatty():
                session = wait_session(session["id"])
                if args.approve and session["state"] in ("planned", "awaiting_approval"):
                    session = approve(session["id"])
                print(json.dumps(_public_session(session), ensure_ascii=False, indent=2))
        elif args.action == "approve":
            print(json.dumps(_public_session(approve(args.id, actor=args.actor)),
                             ensure_ascii=False, indent=2))
        elif args.action == "reject":
            print(json.dumps(_public_session(reject(args.id, actor=args.actor)),
                             ensure_ascii=False, indent=2))
        elif args.action == "serve":
            return _serve(args.port)
        elif args.action == "agent":
            prompt = args.prompt_file.read_text(encoding="utf-8")
            receipt = agent(args.cwd, prompt, approval_mode=args.approval_mode)
            print(json.dumps(receipt, ensure_ascii=False, indent=2))
    except (MaintainError, ProduceError, OSError, ValueError, KeyError) as exc:
        print(f"maintain: {exc}", file=sys.stderr)
        return 1
    return 0


def _serve(port: int | None) -> int:
    port = configured_port() if port is None else port
    state = _server_state()
    if state and state.get("port") == port and _health(state["endpoint"], state["token"])["loaded"]:
        print(f"本地模型已在執行：{state['endpoint']}")
        return 0
    directory = RUNS / "serve"
    with model_server(directory, port=port) as info:
        print(json.dumps({"endpoint": info["endpoint"], "model": info["model"],
                          "max_context": info.get("max_context"),
                          "start_command": "python -m clapperboard maintain serve"},
                         ensure_ascii=False), flush=True)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return 0
    return 0
