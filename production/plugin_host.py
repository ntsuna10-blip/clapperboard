"""Isolated host for executable plugin adapters (stdin-json/1).

Rules from the 2026-11-29 order:
- the core never imports plugin code; an adapter is a separate process;
- the host sends one JSON request on stdin and reads one JSON response on stdout;
- timeouts, non-zero exits, malformed output and oversized output are classified,
  and the child tree is killed;
- stdout is counted while it is read and never buffered past MAX_RESPONSE_BYTES;
  stderr is streamed into a size-capped temporary file, so a noisy adapter cannot
  exhaust core memory before the failure is classified;
- the child gets a minimal environment (no credentials, no database handles);
- results are returned to the core, which alone commits formal outcomes.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

PROTOCOL = "stdin-json/1"
DEFAULT_TIMEOUT = 60.0
MAX_RESPONSE_BYTES = 1_000_000
MAX_STDERR_BYTES = 64 * 1024
STDERR_TAIL_CHARS = 500
STDERR_TEMP_PREFIX = "ls5-plugin-host-stderr-"
ENV_ALLOWLIST = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "PYTHONIOENCODING", "PYTHONUTF8")
FAILURES = ("timeout", "nonzero_exit", "protocol_error", "oversized_response", "spawn_error")

_READ_CHUNK = 64 * 1024
_JOIN_TIMEOUT = 5.0
_THREAD_NAMES = ("plugin-host-stdout", "plugin-host-stderr", "plugin-host-stdin")


class HostError(ValueError):
    """Adapter could not be executed under the contract."""

    def __init__(self, message: str, failure: str):
        super().__init__(message)
        self.failure = failure if failure in FAILURES else "protocol_error"


def _env() -> dict[str, str]:
    return {key: os.environ[key] for key in ENV_ALLOWLIST if key in os.environ}


def _kill_tree(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        # Never send CTRL_BREAK_EVENT here: the child shares our process group, so
        # the event would reach the host process itself. taskkill /T ends the tree.
        try:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                           capture_output=True, check=False)
        except OSError:
            pass
    else:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except (OSError, ValueError):
            pass
    try:
        process.kill()
    except OSError:
        pass


def _read_stdout(stream: Any, process: subprocess.Popen, state: dict[str, Any]) -> None:
    """Count stdout while reading; kill the tree the moment the cap is exceeded."""
    read = getattr(stream, "read1", stream.read)
    buffer = bytearray()
    total = 0
    try:
        while True:
            chunk = read(_READ_CHUNK)
            if not chunk:
                break
            if state["oversized"]:
                continue  # past the cap: drain and discard, never retain
            total += len(chunk)
            if total > MAX_RESPONSE_BYTES:
                buffer.clear()
                state["oversized"] = True
                _kill_tree(process)
                continue
            buffer.extend(chunk)
    except (OSError, ValueError):
        pass
    finally:
        state["stdout"] = bytes(buffer)


def _retain_stderr_tail(sink: Any, cap: int) -> None:
    """Keep only the most recent cap bytes so the sink stays bounded on disk."""
    sink.flush()
    size = sink.tell()
    if size <= cap:
        return
    sink.seek(size - cap)
    tail = sink.read(cap)
    sink.seek(0)
    sink.truncate(0)
    sink.write(tail)
    sink.flush()


def _read_stderr(stream: Any, sink: Any, lock: threading.Lock) -> None:
    """Stream stderr into the sink; discard everything beyond the retained tail."""
    read = getattr(stream, "read1", stream.read)
    try:
        while True:
            chunk = read(_READ_CHUNK)
            if not chunk:
                break
            with lock:
                sink.write(chunk)
                if sink.tell() > MAX_STDERR_BYTES:
                    _retain_stderr_tail(sink, MAX_STDERR_BYTES)
    except (OSError, ValueError):
        pass


def _stderr_tail(sink: Any, lock: threading.Lock) -> str:
    try:
        with lock:
            sink.flush()
            size = sink.seek(0, os.SEEK_END)
            start = max(0, size - 4 * STDERR_TAIL_CHARS)
            sink.seek(start)
            data = sink.read(size - start)
    except (OSError, ValueError):
        return ""
    return data.decode("utf-8", "replace").strip()[-STDERR_TAIL_CHARS:]


def _send_request(process: subprocess.Popen, payload: bytes) -> None:
    try:
        process.stdin.write(payload)
        process.stdin.close()
    except (OSError, ValueError):
        pass


def _wait_for_process(process: subprocess.Popen, timeout: float) -> bool:
    """Return True when the adapter timed out; kill the tree in that case."""
    try:
        process.wait(timeout=timeout)
        return False
    except subprocess.TimeoutExpired:
        _kill_tree(process)
        try:
            process.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            pass
        return True


def _start_thread(target: Any, args: tuple[Any, ...], name: str) -> threading.Thread:
    thread = threading.Thread(target=target, args=args, name=name, daemon=True)
    thread.start()
    return thread


def _join_threads(threads: list[threading.Thread]) -> list[threading.Thread]:
    deadline = time.monotonic() + _JOIN_TIMEOUT
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    return [thread for thread in threads if thread.is_alive()]


def _close_pipes(process: subprocess.Popen) -> None:
    for stream in (process.stdin, process.stdout, process.stderr):
        if stream is None:
            continue
        try:
            stream.close()
        except (OSError, ValueError):
            pass


def describe_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """Validate the executable-adapter fields; data plugins skip this."""
    if manifest.get("kind") != "capability-adapter":
        return {"executable": False}
    entry = manifest.get("entry")
    if not isinstance(entry, str) or not entry.strip():
        raise HostError("capability-adapter requires entry", "protocol_error")
    relative = Path(entry)
    if relative.is_absolute() or ".." in relative.parts or relative.suffix.lower() not in {".py"}:
        raise HostError("entry must be a relative .py path inside the plugin", "protocol_error")
    protocol = manifest.get("protocol", PROTOCOL)
    if protocol != PROTOCOL:
        raise HostError(f"unsupported protocol: {protocol}", "protocol_error")
    return {"executable": True, "entry": relative.as_posix(), "protocol": PROTOCOL}


def call(plugin_dir: Path, request: dict[str, Any], *, timeout: float = DEFAULT_TIMEOUT,
         manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run one request against a capability-adapter plugin and return its response."""
    plugin_dir = Path(plugin_dir).resolve()
    manifest = manifest if manifest is not None else json.loads(
        (plugin_dir / "manifest.json").read_text(encoding="utf-8"))
    info = describe_manifest(manifest)
    if not info.get("executable"):
        raise HostError("plugin is not executable", "protocol_error")
    entry = (plugin_dir / info["entry"]).resolve()
    if plugin_dir not in entry.parents and entry != plugin_dir:
        raise HostError("entry escapes the plugin directory", "protocol_error")
    if not entry.is_file():
        raise HostError("entry file is missing", "spawn_error")

    started = time.monotonic()
    try:
        process = subprocess.Popen(
            [sys.executable, "-B", "-X", "utf8", str(entry)],
            cwd=str(plugin_dir), env=_env(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
    except OSError as exc:
        raise HostError(f"spawn failed: {type(exc).__name__}", "spawn_error") from exc
    payload = json.dumps({"protocol": PROTOCOL, **request}, ensure_ascii=False).encode("utf-8")
    state: dict[str, Any] = {"stdout": b"", "oversized": False}
    stderr_lock = threading.Lock()
    threads: list[threading.Thread] = []
    stderr_sink = None
    stderr_path: Path | None = None
    try:
        try:
            stderr_sink = tempfile.NamedTemporaryFile(
                prefix=STDERR_TEMP_PREFIX, suffix=".log", delete=False)
        except OSError as exc:
            raise HostError(f"stderr sink unavailable: {type(exc).__name__}",
                            "spawn_error") from exc
        stderr_path = Path(stderr_sink.name)
        threads.append(_start_thread(_read_stdout, (process.stdout, process, state),
                                     _THREAD_NAMES[0]))
        threads.append(_start_thread(_read_stderr, (process.stderr, stderr_sink, stderr_lock),
                                     _THREAD_NAMES[1]))
        threads.append(_start_thread(_send_request, (process, payload), _THREAD_NAMES[2]))
        timed_out = _wait_for_process(process, timeout)
        _join_threads(threads)
        elapsed = round(time.monotonic() - started, 3)
        if timed_out:
            raise HostError(f"adapter timed out after {timeout:.1f}s", "timeout")
        if state["oversized"]:
            raise HostError("adapter response exceeded the size limit", "oversized_response")
        if process.returncode != 0:
            raise HostError(
                f"adapter exited {process.returncode}: {_stderr_tail(stderr_sink, stderr_lock)}",
                "nonzero_exit")
        try:
            reply = json.loads(state["stdout"].decode("utf-8", "replace"))
        except ValueError as exc:
            raise HostError("adapter returned invalid JSON", "protocol_error") from exc
        if not isinstance(reply, dict):
            raise HostError("adapter response must be a JSON object", "protocol_error")
        reply.setdefault("ok", True)
        reply["elapsed_s"] = elapsed
        return reply
    finally:
        _kill_tree(process)
        if not _join_threads(threads):
            _close_pipes(process)
        if stderr_sink is not None:
            try:
                stderr_sink.close()
            except (OSError, ValueError):
                pass
        if stderr_path is not None:
            try:
                stderr_path.unlink()
            except OSError:
                pass


def health(plugin_dir: Path, *, timeout: float = 10.0) -> dict[str, Any]:
    try:
        reply = call(plugin_dir, {"op": "health"}, timeout=timeout)
    except HostError as exc:
        return {"ok": False, "failure": exc.failure, "error": str(exc)}
    return {"ok": bool(reply.get("ok", True)), "reply": reply}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="拍板 isolated plugin host (stdin-json/1)")
    parser.add_argument("--plugin", required=True, type=Path)
    parser.add_argument("--request", default="{}", help="JSON request object")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    args = parser.parse_args(argv)
    try:
        request = json.loads(args.request)
        if not isinstance(request, dict):
            raise ValueError("request must be an object")
        reply = call(args.plugin, request, timeout=args.timeout)
    except (HostError, ValueError) as exc:
        print(json.dumps({"ok": False, "failure": getattr(exc, "failure", "protocol_error"),
                          "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(reply, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
