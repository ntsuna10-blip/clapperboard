import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


TRACE_DIR = Path(__file__).resolve().parents[1] / "runs" / "cli-errors"
NATIVE_JSON_COMMANDS = frozenset({"audit", "diagnose"})
_invocation = ContextVar("cli_invocation", default=None)


def machine_args(args):
    if args[:1] == ["--json"]:
        requested = args[1:]
        if requested and requested[0] in NATIVE_JSON_COMMANDS and "--json" not in requested[1:]:
            return [requested[0], "--json", *requested[1:]]
        return requested
    if (args[-1:] == ["--json"] and "--" not in args
            and args[0] not in NATIVE_JSON_COMMANDS):
        return args[:-1]
    return None


def identify_command(command):
    invocation = _invocation.get()
    if invocation is not None:
        invocation["command"] = command


def ready(url):
    invocation = _invocation.get()
    if invocation is None:
        print(url, flush=True)
    else:
        print(json.dumps({"event": "ready", "url": url}), file=invocation["stderr"], flush=True)


def _result(stdout):
    output = stdout.strip()
    if not output:
        return None, []
    if output.startswith(("{", "[")):
        try:
            value, end = json.JSONDecoder().raw_decode(output)
            return value, output[end:].strip().splitlines()
        except ValueError:
            pass
    return stdout, []


def _trace(command, status, kind):
    from clapperboard.produce import write_json

    trace_id = uuid4().hex
    path = TRACE_DIR / f"{trace_id}.json"
    try:
        TRACE_DIR.mkdir(parents=True, exist_ok=True)
        write_json(path, {
            "trace_id": trace_id,
            "command": command,
            "exit_code": status,
            "kind": kind,
            "time": datetime.now(timezone.utc).isoformat(),
        })
    except OSError:
        return trace_id, None
    return trace_id, str(path)


def run_json(dispatch, args):
    stdout, stderr = io.StringIO(), io.StringIO()
    invocation = {"command": None, "stderr": sys.stderr}
    token = _invocation.set(invocation)
    kind = "command"
    try:
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                status = dispatch(args)
            except SystemExit as exc:
                status = exc.code if isinstance(exc.code, int) else int(exc.code is not None)
                kind = "usage" if status == 2 else "command"
                if exc.code is not None and not isinstance(exc.code, int):
                    print(exc.code, file=sys.stderr)
            except KeyboardInterrupt:
                status, kind = 130, "interrupted"
            except Exception as exc:
                status, kind = 1, type(exc).__name__
                print(str(exc), file=sys.stderr)
    finally:
        _invocation.reset(token)

    result, messages = _result(stdout.getvalue())
    diagnostics = stderr.getvalue().strip()
    payload = {"schema": "clapperboard-cli/1", "ok": status == 0,
               "exit_code": status, "result": result}
    if messages:
        payload["messages"] = messages
    if status != 0:
        payload["error"] = {"kind": kind, "message": diagnostics or f"Command exited with status {status}"}
        payload["trace_id"], payload["trace_receipt"] = _trace(invocation["command"], status, kind)
    elif diagnostics:
        payload["diagnostics"] = diagnostics
    print(json.dumps(payload, ensure_ascii=False))
    return status
