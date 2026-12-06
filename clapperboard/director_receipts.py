"""Persist validated director results and retry metadata in the work's runs directory."""
from __future__ import annotations

import errno
import json
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from clapperboard import work
from clapperboard.produce import ProduceError, _lock_guard, digest, write_json

SCHEMA = "clapperboard-director-task-receipt/1"
RECENT_LIMIT = 5
REASONS = ("quota", "unavailable", "timeout", "invalid_response")


def key(work_id: str, task: str, inputs: dict) -> str:
    return digest({"schema": SCHEMA, "work": work_id, "task": task, "inputs": inputs})


def _directory(work_id: str) -> Path:
    work.manifest_path(work_id)  # Apply the same work ID validation as the CLI.
    return work.ROOT / "runs" / "works" / work_id / "director"


def _path(work_id: str, receipt_key: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{64}", receipt_key):
        raise ProduceError("Invalid director receipt key")
    return _directory(work_id) / receipt_key / "receipt.json"


def attempt_directory(work_id: str, receipt_key: str) -> Path:
    return _path(work_id, receipt_key).parent


def _command_is_bounded(command) -> bool:
    return (isinstance(command, list) and len(command) <= 32
            and all(isinstance(arg, str) and "\x00" not in arg for arg in command)
            and sum(map(len, command)) <= 16_384)


def _read(path: Path, work_id: str) -> dict | None:
    # Another process or a scanner can briefly hold a freshly written file on Windows.
    for attempt in range(5):
        try:
            value = json.loads(path.read_bytes())
            break
        except FileNotFoundError:
            return None
        except OSError:
            if attempt == 4:
                return None
            time.sleep(0.02)
        except (ValueError, RecursionError):
            return None
    if (not isinstance(value, dict) or value.get("schema") != SCHEMA
            or value.get("key") != path.parent.name or value.get("work") != work_id
            or not isinstance(value.get("task"), str) or not value["task"]
            or not isinstance(value.get("updated_at"), str)
            or type(value.get("reused")) is not int or value["reused"] < 0):
        return None
    if value.get("status") == "completed":
        plan, report = value.get("plan"), value.get("report")
        if isinstance(plan, dict) and isinstance(report, dict):
            try:
                if digest([plan, report]) == value.get("result_sha256"):
                    return value
            except (ValueError, RecursionError):
                return None
    if (value.get("status") == "pending" and value.get("reason") in REASONS
            and _command_is_bounded(value.get("retry_command"))):
        return value
    return None


@contextmanager
def _locked(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(".receipt.guard").open("a+b") as guard:
        deadline = time.monotonic() + 2
        while True:
            try:
                _lock_guard(guard)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        yield


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _write(path: Path, receipt: dict) -> dict:
    # On Windows a concurrent reader can briefly hold the old file open.
    for attempt in range(3):
        try:
            write_json(path, receipt)
            return receipt
        except PermissionError:
            if attempt == 2:
                raise
            time.sleep(0.01)


def load(work_id: str, receipt_key: str) -> dict | None:
    """Read a completed result. Callers still apply the current task validator."""
    value = _read(_path(work_id, receipt_key), work_id)
    return value if value and value["status"] == "completed" else None


def save(work_id: str, receipt_key: str, task: str, plan: dict, report: dict, *, create_only=False) -> dict:
    """Record a result after the caller has validated it."""
    path = _path(work_id, receipt_key)
    with _locked(path):
        previous = _read(path, work_id)
        if create_only and path.exists():
            if (previous and previous["status"] == "completed" and previous["task"] == task
                    and previous["plan"] == plan and previous["report"] == report):
                return previous
            raise ProduceError("此覆審項目已有收據，無法覆寫")
        called_at = _now()
        return _write(path, {"schema": SCHEMA, "work": work_id, "key": receipt_key,
                             "task": task, "status": "completed", "updated_at": called_at, "called_at": called_at,
                             "reused": previous["reused"] if previous else 0,
                             "plan": plan, "report": report, "result_sha256": digest([plan, report])})


def reuse(work_id: str, receipt_key: str) -> dict | None:
    """Count reuse after task validation and any required publication have succeeded."""
    path = _path(work_id, receipt_key)
    if not path.is_file():
        return None
    with _locked(path):
        value = _read(path, work_id)
        if value is None or value["status"] != "completed":
            return None
        value.update(reused=value["reused"] + 1, updated_at=_now())
        return _write(path, value)


def retry_receipt(work_id: str, receipt_key: str, task: str) -> dict:
    receipt = _read(_path(work_id, receipt_key), work_id)
    if not receipt or receipt["status"] != "pending" or receipt["task"] != task:
        raise ProduceError("找不到可接續的相符待辦收據")
    return receipt


def for_tasks(work_id: str, *tasks: str) -> list[dict]:
    """Read validated task receipts in newest-first order without updating them."""
    directory = _directory(work_id)
    matches = []
    for path in directory.glob("*/receipt.json"):
        if (not re.fullmatch(r"[0-9a-f]{64}", path.parent.name)
                or path.resolve() != directory.resolve() / path.parent.name / path.name):
            continue
        receipt = _read(path, work_id)
        if receipt and receipt["task"] in tasks:
            matches.append(receipt)
    return sorted(matches, key=lambda receipt: (receipt["updated_at"], receipt["key"]), reverse=True)


def pending(work_id: str, receipt_key: str, task: str, retry_command: list[str], reason: str, *,
            context=None, resumed_from=None) -> dict:
    """Record a caller-built retry command and a reason category without provider errors."""
    path = _path(work_id, receipt_key)
    with _locked(path):
        previous = _read(path, work_id)
        return _write(path, {"schema": SCHEMA, "work": work_id, "key": receipt_key,
                             "task": task, "status": "pending", "updated_at": _now(),
                             "reused": previous["reused"] if previous else 0,
                             "retry_command": retry_command if _command_is_bounded(retry_command) else [],
                             "reason": reason if reason in REASONS else "unavailable",
                             **({"resumed_from": resumed_from} if resumed_from else {}),
                             **({"context": context} if context is not None else {})})


def _public_identity(provider) -> dict:
    if not isinstance(provider, dict) or not isinstance(provider.get("name"), str) or not provider["name"]:
        return {}
    return {name: provider[name] for name in ("name", "model", "engine", "version")
            if isinstance(provider.get(name), str)}


def _count_task(tasks: dict, name: str, entry: dict) -> None:
    task = tasks.setdefault(name, {"completed": 0, "pending": 0, "reused": 0, "recent": []})
    task[entry["status"]] += 1
    task["reused"] += entry["reused"]
    recent = task["recent"]
    recent.append(entry)
    recent.sort(key=lambda row: (row.get("called_at", row["updated_at"]), row["key"]), reverse=True)
    del recent[RECENT_LIMIT:]


def _count_completed(tasks: dict, receipt: dict, entry: dict) -> None:
    director = receipt["report"].get("director")
    if not isinstance(director, dict):
        _count_task(tasks, receipt["task"], entry)
        return
    provider = _public_identity(director.get("provider"))
    delegates = director.get("delegates")
    for row in delegates if isinstance(delegates, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("task"), str) or not row["task"]:
            continue
        delegated_provider = _public_identity(row.get("provider"))
        if not delegated_provider:
            continue
        if row["task"] == receipt["task"]:
            provider = delegated_provider
        else:
            # Reusing the enclosing result also reuses each recorded delegate result.
            _count_task(tasks, row["task"], {**entry, "provider": delegated_provider, "parent_task": receipt["task"]})
    if provider:
        entry["provider"] = provider
    _count_task(tasks, receipt["task"], entry)


def statistics(work_id: str) -> dict:
    result = {"completed": 0, "pending": 0, "reused": 0, "tasks": {}}
    stages = {}
    for path in _directory(work_id).glob("*/receipt.json"):
        receipt = _read(path, work_id)
        if receipt is None:
            continue
        result[receipt["status"]] += 1
        result["reused"] += receipt["reused"]
        fields = ("key", "status", "updated_at", "reused")
        if receipt["status"] == "pending":
            fields += ("retry_command", "reason")
        entry = {name: receipt[name] for name in fields}
        detail = receipt.get("report") if receipt["status"] == "completed" else receipt.get("context")
        if isinstance(detail, dict):
            director = detail.get("director") or {}
            routes = detail.get("stage_providers") or (director.get("stage_providers") if isinstance(director, dict) else None)
            for stage, route in (routes.items() if isinstance(routes, dict) else ()):
                if not isinstance(route, dict) or not all(isinstance(route.get(key), str) for key in ("provider", "reason")):
                    continue
                at = receipt.get("called_at") or receipt["updated_at"]
                if stage not in stages or (at, receipt["key"]) > (stages[stage]["at"], stages[stage]["key"]):
                    stages[stage] = {"provider": route["provider"], "reason": route["reason"],
                                     "at": at, "key": receipt["key"], "status": receipt["status"]}
        if receipt["status"] == "completed":
            entry["called_at"] = receipt.get("called_at") or receipt["updated_at"]
            _count_completed(result["tasks"], receipt, entry)
        else:
            _count_task(result["tasks"], receipt["task"], entry)
    return result | ({"stages": stages} if stages else {})
