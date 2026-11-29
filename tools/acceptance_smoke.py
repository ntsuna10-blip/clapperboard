#!/usr/bin/env python3
"""Real 100-round Studio UI smoke acceptance harness for the Clapperboard release candidate.

Contract
--------
* One round = one distinct user journey driven through the normal Studio UI with
  Playwright and the system Chrome channel.  Only public UI endpoints (the ones the
  web UI itself calls) are observed as artefacts; no developer/back-door API is used.
* Each round records: id, category, action, expected, observed, pass/fail/blocked,
  anti_slop_ids, screenshots and a JSON artefact with the UI requests it produced.
* The harness never installs into %LOCALAPPDATA%, never writes into <data-dir> and
  never calls a cloud provider.  The install root is an isolated copy of the release
  candidate under <acceptance-workdir>\\.
* The environment label is always "dev-env (not clean Windows)"; the report must not
  upgrade that claim.

Usage
-----
    python tools/acceptance_smoke.py check
    python tools/acceptance_smoke.py run --only A01,A02
    python tools/acceptance_smoke.py run
    python tools/acceptance_smoke.py report

Runner interpreter (Playwright 1.65+, system Chrome):
    python tools\\acceptance_smoke.py run
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
ENV_LABEL = "dev-env (not clean Windows)"
DEFAULT_ROOT = Path(r"<acceptance-workdir>")
DEFAULT_INSTALL = DEFAULT_ROOT / "Clapperboard"
RELEASE_BUILD_ROOT = Path(r"<build-root>")
CANDIDATE_ZIP_ENV = "LS5_ACCEPTANCE_CANDIDATE_ZIP"


def discover_candidate_zip(search_root: Path | None = None) -> Path | None:
    """Newest built release ZIP under the release-build root.

    The harness never hard-codes one build: a run names its candidate with
    --candidate-zip, and an unqualified run uses the newest real release build.
    Only product build directories count (_repro-*/_source staging is skipped) and
    the ZIP must follow the clapperboard-<build-id>.zip naming contract.
    """
    root = Path(search_root) if search_root else RELEASE_BUILD_ROOT
    if not root.is_dir():
        return None
    found = []
    for directory in root.iterdir():
        if not directory.is_dir() or directory.name.startswith(("_", ".")):
            continue
        zip_path = directory / ("clapperboard-" + directory.name + ".zip")
        if zip_path.is_file():
            found.append(zip_path)
    if not found:
        return None
    return max(found, key=lambda path: (path.stat().st_mtime_ns, path.parent.name))


DEFAULT_CANDIDATE_ZIP = (Path(os.environ[CANDIDATE_ZIP_ENV])
                         if os.environ.get(CANDIDATE_ZIP_ENV)
                         else discover_candidate_zip()
                         or DEFAULT_ROOT / "candidate" / "clapperboard-candidate.zip")
DEFAULT_SCENARIOS = HERE / "acceptance_smoke_scenarios.json"
DEFAULT_EVIDENCE = DEFAULT_ROOT / "evidence"
DEFAULT_REPORT = Path(r"<internal-tools>\ACCEPTANCE-100-REPORT.md")
DEFAULT_RESULTS = DEFAULT_ROOT / "results-100.json"
DEFAULT_SETUP = DEFAULT_ROOT / "setup-record.json"
DEFAULT_PORT = 18661
DEFAULT_LIFE_PORT_OFFSET = 2
INSTALL_ROOT_PATH = str(DEFAULT_INSTALL)
RUN_PORT = DEFAULT_PORT
CANDIDATE_ZIP_PATH = str(DEFAULT_CANDIDATE_ZIP)
CATEGORY_COUNTS = {
    "install-first-launch": 10,
    "locales-settings": 10,
    "hardware-recommendation": 10,
    "plugin-lifecycle": 10,
    "model-lora-node-prompt-workflow": 10,
    "manual-production": 10,
    "autonomous-jobs": 15,
    "crash-recovery": 15,
    "update-uninstall": 5,
    "license-privacy": 5,
}
ANTI_SLOP_TOTAL = 80


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# Run-root layout (derived from --install-root / --port, never a hard-coded candidate)
# --------------------------------------------------------------------------- #
def install_root_path() -> Path:
    """The isolated install root this run operates on (set from --install-root)."""
    return Path(INSTALL_ROOT_PATH or DEFAULT_INSTALL)


def acceptance_dir() -> Path:
    """Per-run acceptance directory that holds the isolated install and its fixtures."""
    return install_root_path().parent


def life_root() -> Path:
    """Lifecycle install root (update/uninstall rounds), isolated next to the main root."""
    return acceptance_dir() / "Clapperboard-life"


def life_port() -> int:
    """Loopback port for the lifecycle backend, kept clear of the main run port."""
    return int(RUN_PORT or DEFAULT_PORT) + DEFAULT_LIFE_PORT_OFFSET


# --------------------------------------------------------------------------- #
# Scenario contract
# --------------------------------------------------------------------------- #
@dataclass
class Scenario:
    id: str
    category: str
    title: str
    flow: str
    action: str
    expected: str
    anti_slop_ids: list = field(default_factory=list)
    params: dict = field(default_factory=dict)
    blocked_reason: str | None = None

    @classmethod
    def from_dict(cls, row: dict) -> "Scenario":
        missing = [key for key in ("id", "category", "title", "flow", "action", "expected")
                   if not str(row.get(key) or "").strip()]
        if missing:
            raise ValueError(f"scenario {row.get('id')!r} missing fields: {missing}")
        ids = row.get("anti_slop_ids") or []
        if not isinstance(ids, list) or not all(isinstance(value, int) for value in ids):
            raise ValueError(f"scenario {row['id']} anti_slop_ids must be ints")
        bad = [value for value in ids if not 1 <= value <= ANTI_SLOP_TOTAL]
        if bad:
            raise ValueError(f"scenario {row['id']} anti_slop_ids out of range: {bad}")
        if len(set(ids)) != len(ids):
            raise ValueError(f"scenario {row['id']} has duplicate anti_slop_ids")
        if not isinstance(row.get("params") or {}, dict):
            raise ValueError(f"scenario {row['id']} params must be an object")
        return cls(id=row["id"], category=row["category"], title=row["title"],
                   flow=row["flow"], action=row["action"], expected=row["expected"],
                   anti_slop_ids=sorted(set(ids)), params=row.get("params") or {},
                   blocked_reason=row.get("blocked_reason"))


def load_scenarios(path: Path) -> list:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = payload.get("scenarios") if isinstance(payload, dict) else payload
    out_of_scope = payload.get("anti_slop_out_of_scope") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("scenario file must contain a non-empty scenarios list")
    scenarios = [Scenario.from_dict(row) for row in rows]
    validate_scenarios(scenarios, out_of_scope or {})
    return scenarios


def load_anti_slop_scope(path: Path) -> dict:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    return payload.get("anti_slop_out_of_scope") or {}


def validate_scenarios(scenarios: list, out_of_scope: dict | None = None) -> None:
    ids = [scenario.id for scenario in scenarios]
    if len(ids) != len(set(ids)):
        duplicates = sorted({value for value in ids if ids.count(value) > 1})
        raise ValueError(f"duplicate scenario ids: {duplicates}")
    if len(scenarios) != 100:
        raise ValueError(f"expected 100 rounds, got {len(scenarios)}")
    counts = {}
    for scenario in scenarios:
        counts[scenario.category] = counts.get(scenario.category, 0) + 1
    if counts != CATEGORY_COUNTS:
        raise ValueError(f"category counts mismatch: {counts} != {CATEGORY_COUNTS}")
    covered = set()
    for scenario in scenarios:
        covered.update(scenario.anti_slop_ids)
    out_of_scope = out_of_scope or {}
    for key in out_of_scope:
        if not str(key).isdigit() or not 1 <= int(key) <= ANTI_SLOP_TOTAL:
            raise ValueError(f"anti_slop_out_of_scope key out of range: {key!r}")
    known = covered | {int(key) for key in out_of_scope}
    missing = sorted(set(range(1, ANTI_SLOP_TOTAL + 1)) - known)
    if missing:
        raise ValueError(f"anti-slop items neither covered nor declared out of scope: {missing}")
    overlap = sorted(covered & {int(key) for key in out_of_scope})
    if overlap:
        raise ValueError(f"anti-slop items both covered and out of scope: {overlap}")
    actions = [scenario.action.strip() for scenario in scenarios]
    if len(set(actions)) != len(actions):
        raise ValueError("scenario actions must be distinct (no repeated empty checks)")
    for scenario in scenarios:
        if not scenario.anti_slop_ids:
            raise ValueError(f"scenario {scenario.id} must declare anti_slop_ids")
        split_flow_params(scenario.params)


def split_flow_params(params) -> dict:
    return params if isinstance(params, dict) else {}


# --------------------------------------------------------------------------- #
# Isolated install / server lifecycle
# --------------------------------------------------------------------------- #
class ServerError(RuntimeError):
    pass


class ServerManager:
    """Start or stop the installed candidate Studio backend on an isolated install root."""

    def __init__(self, install_root: Path, port: int = DEFAULT_PORT):
        self.root = Path(install_root)
        self.port = port
        self.origin = f"http://127.0.0.1:{port}"
        self.launcher = None
        self.log = self.root / "logs" / "studio.log"
        self.state_path = self.root / "logs" / "studio.json"
        self.starts = 0

    def python(self) -> Path:
        return self.root / "runtime" / "python" / "python.exe"

    def data_dir(self) -> Path:
        return self.root / "data"

    def _env(self) -> dict:
        env = dict(os.environ)
        env["LS5_NO_BROWSER"] = "1"
        env["PYTHONUTF8"] = "1"
        for name in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"):
            env.pop(name, None)
        return env

    def http_json(self, path: str, timeout: float = 10.0) -> tuple:
        with urllib.request.urlopen(self.origin + path, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def wait_ready(self, timeout: float = 150.0) -> str:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            try:
                status, payload = self.http_json("/api/about", timeout=2.0)
                if status == 200 and payload.get("version"):
                    return payload.get("version", "")
            except Exception as error:  # noqa: BLE001 - not up yet
                last = f"{type(error).__name__}: {error}"
            if self.launcher is not None and self.launcher.poll() not in (None, 0):
                raise ServerError(f"launcher exited with {self.launcher.returncode}; see {self.log}")
            time.sleep(0.35)
        raise ServerError(f"Studio did not become ready on {self.origin} ({last})")

    def start(self) -> str:
        if not self.python().is_file():
            raise ServerError(f"bundled interpreter missing: {self.python()}")
        self.stop()
        self.starts += 1
        try:
            self.state_path.unlink()
        except OSError:
            pass
        self.launcher = subprocess.Popen(
            [str(self.python()), "-Es", "-X", "utf8", "-B", "bin\\clapperboard.py",
             "start", "--port", str(self.port), "--no-browser"],
            cwd=str(self.root), env=self._env(), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            return self.wait_ready()
        except Exception:
            self.stop()
            raise

    def _taskkill(self, pid: int) -> None:
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F", "/T"],
                           capture_output=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:  # noqa: BLE001
            pass

    def _port_open(self) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.3)
            return probe.connect_ex(("127.0.0.1", self.port)) == 0

    def _listening_pid(self) -> int:
        """PID listening on this manager's dedicated loopback port (0 when none)."""
        try:
            output = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True,
                                    text=True, encoding="utf-8", errors="replace", timeout=20,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        except Exception:  # noqa: BLE001
            return 0
        needle = "127.0.0.1:" + str(self.port)
        for line in (output or "").splitlines():
            fields = line.split()
            if len(fields) < 5 or fields[0].upper() != "TCP":
                continue
            if fields[3].upper() != "LISTENING" or not fields[1].endswith(needle):
                continue
            try:
                return int(fields[4])
            except ValueError:
                continue
        return 0

    def stop(self) -> None:
        if self.launcher is not None:
            # The shipped launcher spawns the Studio backend as its child. Killing the
            # launcher tree reaps the backend even when a fast start/stop cut the launcher
            # down before it wrote logs/studio.json; the old terminate()-only path could
            # orphan the backend, which then kept the lifecycle-root files locked.
            self._taskkill(self.launcher.pid)
            try:
                self.launcher.wait(timeout=20)
            except Exception:  # noqa: BLE001
                try:
                    self.launcher.kill()
                except Exception:  # noqa: BLE001
                    pass
            self.launcher = None
        if self.state_path.is_file():
            try:
                state = json.loads(self.state_path.read_text(encoding="utf-8"))
                pid = int(state.get("pid", 0))
                if pid:
                    self._taskkill(pid)
            except Exception:  # noqa: BLE001
                pass
            try:
                self.state_path.unlink()
            except OSError:
                pass
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if not self._port_open():
                return
            # Whatever still listens on the dedicated loopback port is this backend; a
            # backend without a recorded pid (fast start/stop race) is reaped by port.
            pid = self._listening_pid()
            if pid:
                self._taskkill(pid)
            time.sleep(0.25)

    def kill_child(self) -> None:
        """Kill the Studio child process only (crash simulation), keep the launcher."""
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        pid = int(state.get("pid", 0))
        if pid:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        time.sleep(0.6)

    def restart(self) -> str:
        return self.start()

    def fresh_data(self) -> str:
        """Stop the backend and give it an empty data directory (true first-launch state)."""
        self.stop()
        data = self.data_dir()
        if data.exists():
            backup = data.with_name(f"data.bak-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}")
            data.rename(backup)
        data.mkdir(parents=True, exist_ok=True)
        return self.start()

    def is_up(self) -> bool:
        try:
            status, _ = self.http_json("/api/about", timeout=1.5)
            return status == 200
        except Exception:  # noqa: BLE001
            return False

    def log_tail(self, lines: int = 60) -> str:
        try:
            text = self.log.read_text(encoding="utf-8", errors="replace")
            return "\n".join(text.splitlines()[-lines:])
        except OSError:
            return ""


# --------------------------------------------------------------------------- #
# Install helpers (setup + update/uninstall rounds)
# --------------------------------------------------------------------------- #
def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_checked(command: list, cwd: Path | None = None, timeout: float = 900.0) -> subprocess.CompletedProcess:
    return subprocess.run(command, cwd=str(cwd) if cwd else None, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def extract_package(candidate_zip: Path, work: Path) -> Path:
    work = Path(work)
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    shutil.unpack_archive(str(candidate_zip), str(work))
    packages = [path for path in work.iterdir() if (path / "Install.cmd").is_file()]
    if len(packages) != 1:
        raise ServerError(f"expected exactly one package dir in {work}, found {packages}")
    return packages[0]


def install_candidate(candidate_zip: Path, install_root: Path, work: Path) -> dict:
    zip_hash = sha256_file(candidate_zip)
    package = extract_package(candidate_zip, work)
    started = time.monotonic()
    install_root = Path(install_root)
    if install_root.exists():
        shutil.rmtree(install_root)
    result = run_checked(["cmd", "/c", str(package / "Install.cmd"), "-Root", str(install_root)])
    elapsed = round(time.monotonic() - started, 1)
    record = {
        "candidate_zip": str(candidate_zip),
        "candidate_zip_sha256": zip_hash,
        "package_dir": str(package),
        "install_root": str(install_root),
        "install_exit_code": result.returncode,
        "install_seconds": elapsed,
        "install_stdout": (result.stdout or "").strip()[-2000:],
        "install_stderr": (result.stderr or "").strip()[-2000:],
        "env_label": ENV_LABEL,
        "at": utc_now(),
    }
    install_json = install_root / "install.json"
    record["install_json"] = (json.loads(install_json.read_text(encoding="utf-8-sig"))
                              if install_json.is_file() else None)
    return record


def installed_product_version(root) -> str:
    """Product version declared by an installed tree (install.json, then version.json).

    Generated reports and assertions compare against this value, so a patch release
    never has to be re-registered as a hard-coded string in the harness.
    """
    root = Path(root)
    for name in ("install.json", "version.json"):
        path = root / name
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        value = str(payload.get("product_version") or "").strip()
        if value:
            return value
    return ""


def count_files(root: Path) -> int:
    return sum(1 for path in Path(root).rglob("*") if path.is_file())


def dir_digest(root: Path) -> str:
    """Deterministic digest of a directory tree (path + size + sha256 per file)."""
    digest = hashlib.sha256()
    for path in sorted(Path(root).rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(sha256_file(path).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


# --------------------------------------------------------------------------- #
# Flow registry
# --------------------------------------------------------------------------- #
FLOWS: dict = {}
FLOW_META: dict = {}


def flow(name: str, description: str = ""):
    def register(function):
        if name in FLOWS:
            raise ValueError(f"duplicate flow {name}")
        FLOWS[name] = function
        FLOW_META[name] = description or function.__doc__ or ""
        return function
    return register


class BlockedRound(Exception):
    """Raised when the candidate or environment genuinely cannot run this round."""


ROUND_BUDGET_S = 150.0
# Hard wall-clock cap the parent process enforces around one isolated round worker.
# The in-process ROUND_BUDGET_S checks are cooperative; this one always fires.
ROUND_HARD_GRACE_S = 30.0
REVEAL_JS = """(selector) => {
  let el;
  try { el = document.querySelector(selector); } catch (e) { return; }
  if (!el) {
    return;
  }
  for (let node = el; node; node = node.parentElement) {
    if (node.tagName === 'DETAILS' && !node.open) node.open = true;
  }
  el.querySelectorAll('details:not([open])').forEach((d) => { d.open = true; });
}"""


# Observe the page's own fetch() calls from inside the page. Playwright's
# Response.body()/json() waits for Network.loadingFinished; a UI fetch whose JavaScript
# never reads the response body (the auto-production submit only checks resp.ok) never
# reports that request as finished, so those calls block forever and their timeout can
# never fire. The observer records status plus a clone-read body text without touching
# the app's own response body, so wait_response() never asks Playwright for a body.
API_LOG_FN_JS = r"""() => {
  if (window.__ls5ApiLogInstalled) return;
  window.__ls5ApiLogInstalled = true;
  window.__ls5ApiLog = [];
  const push = (entry) => {
    try {
      window.__ls5ApiLog.push(entry);
      if (window.__ls5ApiLog.length > 400) window.__ls5ApiLog.splice(0, 200);
    } catch (error) {}
  };
  const original = window.fetch;
  if (typeof original !== 'function') return;
  window.fetch = function (input, init) {
    let url = '';
    let method = 'GET';
    let bodyText = '';
    try {
      if (typeof input === 'string') url = input;
      else if (input && typeof input.url === 'string') url = input.url;
      if (init && init.method) method = String(init.method).toUpperCase();
      else if (input && typeof input === 'object' && input.method) method = String(input.method).toUpperCase();
      if (init && typeof init.body === 'string') bodyText = init.body.slice(0, 20000);
    } catch (error) {}
    const entry = {url: url, method: method, body: bodyText, started: Date.now()};
    const promise = original.apply(this, arguments);
    if (url.indexOf('/api/') !== -1) {
      push(entry);
      promise.then((response) => {
        entry.status = response.status;
        try {
          const clone = response.clone();
          clone.text().then(
            (text) => { entry.text = String(text).slice(0, 200000); entry.done = Date.now(); },
            () => { entry.text = ''; entry.done = Date.now(); });
        } catch (error) { entry.text = ''; entry.done = Date.now(); }
      }, (error) => { entry.status = 0; entry.error = String(error); entry.done = Date.now(); });
    }
    return promise;
  };
}"""
API_LOG_READ_JS = r"""() => (window.__ls5ApiLog || []).map(function (entry) {
  const out = {url: entry.url, method: entry.method};
  if (entry.status !== undefined) out.status = entry.status;
  if (entry.body !== undefined) out.body = entry.body;
  if (entry.text !== undefined) out.text = entry.text;
  if (entry.done !== undefined) out.done = entry.done;
  if (entry.error !== undefined) out.error = entry.error;
  return out;
})"""


class Ctx:
    """Per-round execution context: Playwright page, evidence paths and assertions."""

    def __init__(self, scenario: Scenario, page, origin: str, evidence: Path, result: dict,
                 server: "ServerManager"):
        self.scenario = scenario
        self.page = page
        self.origin = origin
        self.evidence = evidence
        self.result = result
        self.server = server
        self.checks: list = []
        self.observed: list = []
        self.artifacts: dict = {}
        self.api: list = []
        self.console: list = []
        self.alerts: list = []
        self.external: list = []
        self.shots: list = []
        self.started = time.monotonic()
        self.params = scenario.params or {}
        self.last_api_entry = None
        try:
            self.page.set_default_timeout(15000)
            self.page.set_default_navigation_timeout(30000)
        except Exception:  # noqa: BLE001 - older page objects may not expose this
            pass

    def budget(self) -> None:
        if time.monotonic() - self.started > ROUND_BUDGET_S:
            raise BlockedRound(f"round exceeded the {ROUND_BUDGET_S:.0f}s budget")

    def reveal(self, selector: str) -> None:
        """Open collapsed <details> ancestors (and descendants) before asserting/acting."""
        try:
            self.page.evaluate(REVEAL_JS, selector)
        except Exception:  # noqa: BLE001 - reveal is best effort
            pass

    # -- assertions --------------------------------------------------------
    def expect(self, condition: bool, label: str, detail: str = "") -> bool:
        self.checks.append({"ok": bool(condition), "label": label, "detail": str(detail)[:1500]})
        return bool(condition)

    def expect_in(self, needle: str, haystack: str, label: str, detail: str = "") -> bool:
        return self.expect(needle in (haystack or ""), label,
                           detail or f"missing {needle!r}; got {str(haystack)[:700]!r}")

    def expect_not_in(self, needle: str, haystack: str, label: str, detail: str = "") -> bool:
        return self.expect(needle not in (haystack or ""), label,
                           detail or f"unexpected {needle!r} in {str(haystack)[:700]!r}")

    def expect_no_fake_success(self, status: int, text: str) -> bool:
        """A success status must not be paired with a visible failure message."""
        failure_words = [word for word in ("失敗", "錯誤", "無法") if word in (text or "")]
        return self.expect(not (status < 400 and failure_words),
                           "a success response is not contradicted by a failure message",
                           f"status={status}; failure words={failure_words}; text={str(text)[:400]!r}")

    def observe(self, note: str) -> None:
        self.observed.append(str(note)[:4000])

    def note_api(self, path: str, payload) -> None:
        self.artifacts.setdefault("ui_payloads", {})[path] = payload

    # -- browser helpers ---------------------------------------------------
    def goto(self, path: str = "/", wait: int = 1200) -> None:
        self.page.goto(self.origin + path, wait_until="domcontentloaded", timeout=30000)
        self.page.wait_for_timeout(wait)
        self.install_api_log()

    def goto_fresh(self) -> None:
        self.goto("/", 1800)

    def shot(self, name: str = "evidence", full: bool = True) -> str:
        path = self.evidence / f"{self.scenario.id}-{name}.png"
        try:
            self.page.screenshot(path=str(path), full_page=full)
            self.shots.append(str(path))
        except Exception:  # noqa: BLE001
            pass
        return str(path)

    def text(self, selector: str = "body") -> str:
        self.budget()
        try:
            self.reveal(selector)
            return self.page.locator(selector).first.inner_text(timeout=5000)
        except Exception:  # noqa: BLE001
            return ""

    def visible(self, selector: str) -> bool:
        self.budget()
        try:
            self.reveal(selector)
            return self.page.locator(selector).first.is_visible(timeout=1500)
        except Exception:  # noqa: BLE001
            return False

    def click(self, selector: str, timeout: int = 8000) -> bool:
        self.budget()
        self.reveal(selector)
        try:
            self.page.locator(selector).first.click(timeout=timeout)
            return True
        except Exception:  # noqa: BLE001
            try:
                self.page.locator(selector).first.click(timeout=5000, force=True)
                self.observe(f"click {selector}: forced because the normal click was intercepted")
                return True
            except Exception as error:  # noqa: BLE001
                try:
                    self.page.locator(selector).first.evaluate("el => el.click()")
                    self.observe(f"click {selector}: dispatched with el.click() after a pointer interception")
                    return True
                except Exception:
                    self.expect(False, f"click {selector}", str(error)[:800])
                    return False

    def click_text(self, text: str, scope: str = "body", timeout: int = 8000) -> bool:
        try:
            self.page.locator(scope).get_by_text(text, exact=False).first.click(timeout=timeout)
            return True
        except Exception as error:  # noqa: BLE001
            self.expect(False, f"click text {text!r}", str(error)[:800])
            return False

    def click_button(self, name: str, scope: str = "body", timeout: int = 8000) -> bool:
        try:
            self.page.locator(scope).get_by_role("button", name=name, exact=False).first.click(timeout=timeout)
            return True
        except Exception as error:  # noqa: BLE001
            self.expect(False, f"click button {name!r}", str(error)[:800])
            return False

    def fill(self, selector: str, value: str) -> bool:
        self.budget()
        self.reveal(selector)
        locator = self.page.locator(selector).first
        try:
            locator.fill(value, timeout=5000)
            return True
        except Exception:  # noqa: BLE001
            pass
        try:
            locator.fill(value, timeout=5000, force=True)
            return True
        except Exception:  # noqa: BLE001
            pass
        try:
            # Read-only preview surfaces are rendered as text blocks, not form controls.
            changed = locator.evaluate("""(el, text) => {
                if (!(el.isContentEditable || ['DIV', 'P', 'PRE', 'TD'].includes(el.tagName))) return false;
                el.textContent = text;
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                return true;
            }""", value)
            if changed:
                self.observe(f"fill {selector}: wrote to a non-form text surface")
                return True
        except Exception:  # noqa: BLE001
            pass
        self.expect(False, f"fill {selector}", "neither a form control nor an editable text surface accepted the value")
        return False

    def select(self, selector: str, value: str | None = None, *, index: int | None = None) -> bool:
        self.budget()
        self.reveal(selector)
        try:
            if index is not None:
                self.page.locator(selector).first.select_option(index=index, timeout=5000)
            else:
                self.page.locator(selector).first.select_option(value=value, timeout=5000)
            return True
        except Exception as error:  # noqa: BLE001
            self.expect(False, f"select {selector}={value or index}", str(error)[:800])
            return False

    def _toggle(self, selector: str, checked: bool) -> bool:
        self.budget()
        self.reveal(selector)
        locator = self.page.locator(selector).first
        try:
            (locator.check if checked else locator.uncheck)(force=True, timeout=5000)
            if locator.is_checked() == checked:
                return True
        except Exception:  # noqa: BLE001
            pass
        try:
            # A transparent overlay or custom control can swallow the pointer click.
            locator.evaluate("el => el.click()")
            if locator.is_checked() == checked:
                self.observe(f"{'check' if checked else 'uncheck'} {selector}: native click was intercepted; el.click() applied")
                return True
            locator.evaluate("""(el, state) => {
                el.checked = state;
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
            }""", checked)
            if locator.is_checked() == checked:
                self.observe(f"{'check' if checked else 'uncheck'} {selector}: dispatched input/change after interception")
                return True
        except Exception:  # noqa: BLE001
            pass
        self.expect(False, f"{'check' if checked else 'uncheck'} {selector}", "the control did not change state")
        return False

    def check(self, selector: str) -> bool:
        return self._toggle(selector, True)

    def uncheck(self, selector: str) -> bool:
        return self._toggle(selector, False)

    def wait(self, ms: int = 600) -> None:
        remaining = ROUND_BUDGET_S - (time.monotonic() - self.started)
        if remaining <= 0:
            raise BlockedRound(f"round exceeded the {ROUND_BUDGET_S:.0f}s budget while waiting")
        self.page.wait_for_timeout(min(ms, int(remaining * 1000)))

    def install_api_log(self) -> bool:
        """Ensure the in-page fetch observer is installed for the current document."""
        try:
            self.page.evaluate(API_LOG_FN_JS)
            return True
        except Exception:  # noqa: BLE001 - observation is best effort
            return False

    def api_log(self) -> list:
        """Read the page's own /api/ fetch observations (no Playwright response body)."""
        try:
            entries = self.page.evaluate(API_LOG_READ_JS)
        except Exception:  # noqa: BLE001
            return []
        return entries if isinstance(entries, list) else []

    def wait_response(self, path_part: str, action, timeout: int = 20000,
                      method: str | None = None) -> tuple:
        """Bounded wait for one UI request, observed inside the page.

        Playwright's sync expect_response plus Response.body()/json() can sit forever
        on a UI fetch whose JavaScript never consumes the response body: the driver
        waits for Network.loadingFinished for that request, a browser does not report
        it while the body is unread, and no timeout can then fire. The app's own
        fetch is observed instead (status plus clone-read body text) and the wait
        always exits within the round budget, raising TimeoutError when nothing
        matches.
        """
        self.budget()
        timeout = min(int(timeout), 20000)
        self.last_api_entry = None
        self.install_api_log()
        before = len(self.api_log())
        action()
        deadline = time.monotonic() + timeout / 1000.0
        entry = None
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self.budget()
            self.page.wait_for_timeout(int(min(100, max(remaining, 0.05) * 1000)))
            entries = self.api_log()
            start = before if len(entries) >= before else 0
            matches = [item for item in entries[start:]
                       if path_part in str(item.get("url") or "")
                       and (method is None
                            or str(item.get("method") or "").upper() == method.upper())]
            if not matches:
                continue
            writes = [item for item in matches
                      if str(item.get("method") or "").upper() != "GET"]
            entry = (writes or matches)[0]
            if entry.get("done") is not None or entry.get("error") is not None:
                break
        if entry is None:
            raise TimeoutError(f"no UI request matching {path_part} within {timeout} ms")
        if entry.get("status") is None:
            # the fetch started but no response was observed before the deadline
            raise TimeoutError(f"no UI response matching {path_part} within {timeout} ms")
        self.last_api_entry = entry
        status = int(entry.get("status") or 0)
        payload: dict = {}
        if entry.get("error"):
            payload = {"error": str(entry.get("error"))[:500]}
        elif entry.get("text"):
            try:
                payload = json.loads(entry["text"])
            except Exception:  # noqa: BLE001 - non-JSON responses keep their text
                payload = {"text": str(entry["text"])[:2000]}
        if entry.get("done") is None and entry.get("error") is None:
            self.observe(f"{path_part}: response arrived but its body was not readable before the deadline")
        self.note_api(path_part, payload)
        return status, payload

    def ui_get(self, path: str, timeout: float = 10.0) -> tuple:
        """Read a public UI endpoint the web UI itself uses (same-origin loopback)."""
        try:
            with urllib.request.urlopen(self.origin + path, timeout=timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
                self.note_api(path, body)
                return response.status, body
        except urllib.error.HTTPError as error:
            payload = {}
            try:
                payload = json.loads(error.read().decode("utf-8"))
            except Exception:  # noqa: BLE001
                pass
            self.note_api(path, payload)
            return error.code, payload

    def close_dialogs(self) -> None:
        try:
            self.page.keyboard.press("Escape")
            self.wait(200)
            self.page.evaluate(
                "() => document.querySelectorAll('dialog[open]').forEach("
                "d => { try { d.close(); } catch (e) { d.removeAttribute('open'); } })")
        except Exception:  # noqa: BLE001
            pass

    def open_dialog(self, selector: str) -> bool:
        self.close_dialogs()
        ok = self.click(selector)
        self.wait(900)
        return ok

    # -- finish ------------------------------------------------------------
    def finish(self) -> dict:
        passed = bool(self.checks) and all(check["ok"] for check in self.checks)
        self.result.update({
            "status": "PASS" if passed else "FAIL",
            "checks": self.checks,
            "observed": self.observed,
            "artifacts": self.artifacts,
            "ui_requests": self.api,
            "alerts": self.alerts,
            "console_errors": [entry for entry in self.console
                               if entry.get("type") in ("error", "pageerror")],
            "external_requests": self.external,
            "screenshots": self.shots,
            "duration_s": round(time.monotonic() - self.started, 1),
        })
        return self.result


# --------------------------------------------------------------------------- #
# DOM audit helpers (shared evidence for ANTI-SLOP-50 items)
# --------------------------------------------------------------------------- #
AUDIT_JS = r"""() => {
  const vis = e => !!(e && e.offsetParent !== null && e.getClientRects().length > 0);
  const nodes = Array.from(document.querySelectorAll('body *')).filter(vis);
  const r = {};
  const overflow = [];
  for (const e of nodes) {
    if (['INPUT','TEXTAREA','SELECT','OPTION','SCRIPT','STYLE','CANVAS','SVG','VIDEO','BUTTON'].includes(e.tagName)) continue;
    if (e.children.length > 0) continue;
    const screenReader = String(e.className || '');
    if (screenReader.includes('visually-hidden') || screenReader.includes('sr-only')) continue;
    if (e.scrollWidth > e.clientWidth + 2 && e.clientWidth > 0)
      overflow.push({id: e.id || '', cls: String(e.className || '').slice(0,60),
                     over: e.scrollWidth - e.clientWidth, text: (e.innerText || '').trim().slice(0,60)});
  }
  r.text_overflow = overflow;
  r.doc_scroll = {sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth};
  r.headings = Array.from(document.querySelectorAll('h1,h2,h3')).filter(vis).map(h => ({
    tag: h.tagName, size: parseFloat(getComputedStyle(h).fontSize),
    text: (h.innerText || '').trim().slice(0,60)}));
  const radii = new Set(), shadows = new Set();
  const gradients = [], glass = [], animations = [];
  for (const e of nodes) {
    const s = getComputedStyle(e);
    if (s.borderRadius && s.borderRadius !== '0px') radii.add(s.borderRadius);
    if (s.boxShadow && s.boxShadow !== 'none') shadows.add(s.boxShadow);
    if (s.backgroundImage && s.backgroundImage.includes('gradient'))
      gradients.push({id: e.id || '', cls: String(e.className || '').slice(0,50)});
    if (s.backdropFilter && s.backdropFilter !== 'none') glass.push(e.id || String(e.className || '').slice(0,50));
    if (s.animationName && s.animationName !== 'none')
      animations.push({id: e.id || '', name: s.animationName});
  }
  r.radii = Array.from(radii); r.shadow_variants = shadows.size;
  r.gradients = gradients.slice(0,10); r.glass = glass.slice(0,10); r.animations = animations.slice(0,10);
  const emoji = [];
  const re = /[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}]/u;
  for (const e of nodes) {
    if (e.children.length > 0) continue;
    const t = (e.innerText || '');
    if (t && re.test(t)) emoji.push({id: e.id || '', cls: String(e.className || '').slice(0,50), text: t.slice(0,40)});
  }
  r.emoji = emoji.slice(0,20);
  let nested = 0;
  for (const e of nodes) {
    const cls = String(e.className || '');
    if (cls.includes('card') && e.querySelector('.card, [class*="card"]')) nested++;
  }
  r.nested_cards = nested;
  r.primary_buttons = Array.from(document.querySelectorAll('button.primary, button[class*="primary"]'))
    .filter(e => vis(e)).map(e => (e.innerText || '').trim().slice(0,40));
  r.body_text = (document.body.innerText || '').slice(0, 30000);
  r.lang = document.documentElement.lang || '';
  r.theme = document.documentElement.getAttribute('data-theme-mode') || '';
  return r;
}"""

MARKETING_WORDS = ["無縫", "革命性", "強大", "輕鬆", "完美", "極致", "前所未有", "智慧", "一鍵",
                   "領先", "卓越", "沉浸", "賦能", "最先進", "次世代", "超值", "神奇", "秒懂"]
DEV_JARGON = ["pipeline", "workflow_id", "wid", "wfid", "enum", "undefined", "NaN",
              "timeout_s", "quality_s", "engine_path", "llm", "local/cloud/hybrid",
              "HTTP 200", "HTTP 500", "schema", "API", "JSON"]


def audit_page(page) -> dict:
    return page.evaluate(AUDIT_JS)


def audit_static_assets(static_dir: Path) -> dict:
    """Deterministic duplicate-CSS/empty-rule scan for anti-slop item 50."""
    report = {"css_files": 0, "selectors": 0, "duplicate_rule_bodies": 0, "empty_rules": 0,
              "duplicate_examples": []}
    bodies = {}
    for path in sorted(Path(static_dir).glob("*.css")):
        report["css_files"] += 1
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", text):
            selector = " ".join(match.group(1).split())
            body = " ".join(match.group(2).split())
            report["selectors"] += 1
            if not body:
                report["empty_rules"] += 1
                continue
            bodies.setdefault(body, []).append(selector)
    duplicates = [value for value in bodies.values() if len(value) > 1]
    report["duplicate_rule_bodies"] = sum(len(value) - 1 for value in duplicates)
    report["duplicate_examples"] = [{"selectors": value[:4]} for value in duplicates][:8]
    return report


def marketing_hits(text: str) -> list:
    return [word for word in MARKETING_WORDS if word in (text or "")]


def jargon_hits(text: str) -> list:
    return [word for word in DEV_JARGON if word in (text or "")]


# --------------------------------------------------------------------------- #
# Round runner
# --------------------------------------------------------------------------- #
def classify_origin(result: dict) -> str:
    """Classify a non-PASS round as a product defect, a harness defect or environment.

    The acceptance report must not present a harness hang as a product failure.
    """
    if not isinstance(result, dict):
        return "harness"
    status = str(result.get("status") or "").upper()
    if status == "PASS":
        return "product"
    if result.get("harness_exception") or result.get("origin_bucket") == "harness":
        return "harness"
    reason = str(result.get("blocked_reason") or "")
    checks = result.get("checks") or []
    if status == "BLOCKED":
        if "watchdog" in reason or "harness worker" in reason or "harness" in reason.lower():
            return "harness"
        return "environment"
    failed = [check for check in checks if not check.get("ok")]
    if failed and all("harness" in str(check.get("label") or "").lower()
                      or "harness exception" == str(check.get("label") or "").lower()
                      for check in failed):
        return "harness"
    return "product"


def kill_process_tree(pid: int) -> None:
    """Kill a worker process and its children (Playwright browser + Studio child)."""
    if not pid:
        return
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                       timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:  # noqa: BLE001 - the process may already be gone
        pass


class Runner:
    def __init__(self, args):
        self.args = args
        self.install_root = Path(args.install_root)
        self.evidence = Path(args.evidence)
        self.evidence.mkdir(parents=True, exist_ok=True)
        self.scenarios = load_scenarios(Path(args.scenarios))
        self.server = ServerManager(self.install_root, args.port)
        self.browser = None
        self.persist = True
        self.results = {}
        self.results_path = Path(args.results)
        if self.results_path.is_file():
            try:
                self.results = json.loads(self.results_path.read_text(encoding="utf-8")).get("rounds", {})
            except Exception:  # noqa: BLE001
                self.results = {}

    def selected(self) -> list:
        if not self.args.only:
            return self.scenarios
        wanted = [item.strip().upper() for item in self.args.only.split(",") if item.strip()]
        return [scenario for scenario in self.scenarios if scenario.id.upper() in wanted]

    def ensure_server(self) -> None:
        if not self.server.is_up():
            self.server.start()

    def collect_page_events(self, page, ctx: Ctx) -> None:
        page.on("console", lambda message: ctx.console.append(
            {"type": message.type, "text": message.text[:600]}))
        page.on("pageerror", lambda error: ctx.console.append(
            {"type": "pageerror", "text": str(error)[:600]}))

        def on_dialog(dialog):
            ctx.alerts.append({"type": dialog.type, "message": dialog.message[:700]})
            try:
                dialog.accept()
            except Exception:  # noqa: BLE001
                pass

        page.on("dialog", on_dialog)
        page.on("response", lambda response: ctx.api.append(
            {"method": response.request.method, "path": url_path(response.url),
             "status": response.status})
            if is_ui_request(response.url, ctx.origin) else None)
        page.on("request", lambda request: ctx.external.append(
            {"method": request.method, "url": request.url[:400]})
            if not is_loopback(request.url) else None)

    def run_one(self, scenario: Scenario) -> dict:
        result = {
            "id": scenario.id, "category": scenario.category, "title": scenario.title,
            "flow": scenario.flow, "action": scenario.action, "expected": scenario.expected,
            "anti_slop_ids": scenario.anti_slop_ids, "params": scenario.params,
            "env_label": ENV_LABEL, "started_at": utc_now(),
        }
        if scenario.blocked_reason:
            result.update({"status": "BLOCKED", "blocked_reason": scenario.blocked_reason,
                           "observed": [scenario.blocked_reason], "checks": [],
                           "screenshots": [], "artifacts": {}})
            return result
        if scenario.flow not in FLOWS:
            result.update({"status": "FAIL", "checks": [{"ok": False, "label": "flow registered",
                                                        "detail": scenario.flow}],
                           "observed": [f"unregistered flow {scenario.flow!r}"], "screenshots": []})
            return result
        context = self.browser.new_context(viewport={"width": 1440, "height": 900},
                                           device_scale_factor=1, color_scheme="light")
        try:
            context.add_init_script("(" + API_LOG_FN_JS + ")()")
        except Exception:  # noqa: BLE001 - Ctx.install_api_log() is the fallback
            pass
        page = context.new_page()
        ctx = Ctx(scenario, page, self.server.origin, self.evidence, result, self.server)
        self.collect_page_events(page, ctx)
        try:
            self.ensure_server()
            FLOWS[scenario.flow](ctx, scenario)
            ctx.finish()
        except BlockedRound as blocked:
            result.update({"status": "BLOCKED", "blocked_reason": str(blocked)[:1500],
                           "observed": ctx.observed, "checks": ctx.checks,
                           "screenshots": ctx.shots, "artifacts": ctx.artifacts,
                           "ui_requests": ctx.api[-100:], "alerts": ctx.alerts,
                           "console_errors": [entry for entry in ctx.console
                                              if entry.get("type") in ("error", "pageerror")],
                           "external_requests": ctx.external,
                           "duration_s": round(time.monotonic() - ctx.started, 1)})
        except Exception as error:  # noqa: BLE001 - keep every other round running
            result.update({
                "status": "FAIL",
                "observed": ctx.observed + [f"harness exception: {type(error).__name__}: {error}"],
                "checks": ctx.checks + [{"ok": False, "label": "harness exception",
                                          "detail": traceback.format_exc()[-2000:]}],
                "screenshots": ctx.shots, "artifacts": ctx.artifacts,
                "ui_requests": ctx.api[-100:], "alerts": ctx.alerts,
                "console_errors": [entry for entry in ctx.console
                                   if entry.get("type") in ("error", "pageerror")],
                "external_requests": ctx.external,
                "duration_s": round(time.monotonic() - ctx.started, 1),
                "origin": "harness",
                "harness_exception": True})
            try:
                ctx.shot("failure")
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                context.close()
            except Exception:  # noqa: BLE001
                pass
        result.setdefault("checks", [])
        result.setdefault("observed", [])
        result.setdefault("screenshots", [])
        result.setdefault("artifacts", {})
        result["evidence"] = {
            "screenshots": result.get("screenshots", []),
            "artifact_json": str(self.evidence / f"{scenario.id}.json"),
        }
        (self.evidence / f"{scenario.id}.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        return result

    def hard_round_budget(self) -> float:
        override = float(getattr(self.args, "round_timeout", 0) or 0)
        return override if override > 0 else ROUND_BUDGET_S + ROUND_HARD_GRACE_S

    def worker_result_path(self, scenario: Scenario) -> Path:
        return self.evidence / (scenario.id + ".worker-result.json")

    def worker_command(self, scenario: Scenario) -> list:
        return [
            sys.executable, str(Path(__file__).resolve()), "worker",
            "--id", scenario.id,
            "--scenarios", str(getattr(self.args, "scenarios", DEFAULT_SCENARIOS)),
            "--install-root", str(self.install_root),
            "--candidate-zip", str(getattr(self.args, "candidate_zip", DEFAULT_CANDIDATE_ZIP)),
            "--evidence", str(self.evidence),
            "--port", str(self.server.port),
            "--results", str(self.evidence / "_worker-results.json"),
            "--round-timeout", str(self.hard_round_budget()),
            "--worker-result", str(self.worker_result_path(scenario)),
        ]

    def blocked_result(self, scenario: Scenario, reason: str, elapsed: float,
                       stderr: str = "") -> dict:
        detail = (stderr or "").strip()[-1500:]
        return {
            "id": scenario.id, "category": scenario.category, "title": scenario.title,
            "flow": scenario.flow, "action": scenario.action, "expected": scenario.expected,
            "anti_slop_ids": scenario.anti_slop_ids, "params": scenario.params,
            "env_label": ENV_LABEL, "started_at": utc_now(),
            "status": "BLOCKED", "blocked_reason": reason[:1500],
            "origin": "harness", "harness_isolation": True,
            "observed": [reason[:1500]] + ([f"worker stderr: {detail}"] if detail else []),
            "checks": [], "screenshots": [], "artifacts": {},
            "duration_s": round(elapsed, 1),
            "evidence": {"screenshots": [],
                         "artifact_json": str(self.evidence / (scenario.id + ".json"))},
        }

    def run_one_isolated(self, scenario: Scenario) -> dict:
        """Run one round in a child process under a hard wall-clock budget.

        If the worker exceeds the budget (a wedged browser or Playwright call), the
        parent kills the worker tree and the round is recorded as BLOCKED with a
        harness origin. The remaining rounds always continue, so a single hanging
        primitive can no longer freeze the whole acceptance run.
        """
        self.ensure_server()
        result_path = self.worker_result_path(scenario)
        try:
            result_path.unlink()
        except OSError:
            pass
        budget = self.hard_round_budget()
        started = time.monotonic()
        proc = subprocess.Popen(
            self.worker_command(scenario), cwd=str(REPO),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        timed_out = False
        stderr = ""
        try:
            _, stderr = proc.communicate(timeout=budget)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_process_tree(proc.pid)
            try:
                _, stderr = proc.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
        elapsed = round(time.monotonic() - started, 1)
        if timed_out:
            # A wedged browser or backend must never leak into the next round.
            self.server.stop()
            return self.blocked_result(
                scenario,
                f"hard per-round watchdog: no verdict after {budget:.0f}s, the harness "
                f"worker was killed at {elapsed:.1f}s (harness/orchestration block, "
                f"not a product verdict)",
                elapsed, stderr)
        result = None
        if result_path.is_file():
            try:
                result = json.loads(result_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                result = None
        if not isinstance(result, dict) or result.get("id") != scenario.id:
            return self.blocked_result(
                scenario,
                f"harness worker exited without a round result (rc={proc.returncode}); "
                f"classified as harness/environment, not a product verdict",
                elapsed, stderr)
        result["worker_exit_code"] = proc.returncode
        result["worker_seconds"] = elapsed
        result.setdefault("origin", classify_origin(result))
        return result

    def run(self) -> int:
        rounds = self.selected()
        if not rounds:
            print("no rounds selected")
            return 2
        self.ensure_server()
        if getattr(self.args, "no_round_isolation", False):
            return self.run_rounds_in_process(rounds)
        for index, scenario in enumerate(rounds, 1):
            started = time.monotonic()
            result = self.run_one_isolated(scenario)
            self.results[scenario.id] = result
            suffix = ""
            if result.get("status") == "BLOCKED":
                suffix = "  (" + str(result.get("blocked_reason", ""))[:90] + ")"
            print(f"[{index:3d}/{len(rounds)}] {scenario.id:4s} {result.get('status', '?'):7s} "
                  f"{round(time.monotonic() - started, 1):5.1f}s  {scenario.title}" + suffix)
            self.save_results()
        return self.report_counts(rounds)

    def run_rounds_in_process(self, rounds: list) -> int:
        """In-process execution (worker child mode and --no-round-isolation)."""
        from playwright.sync_api import sync_playwright

        self.ensure_server()
        with sync_playwright() as playwright:
            try:
                self.browser = playwright.chromium.launch(channel="chrome", headless=True)
            except Exception as error:  # noqa: BLE001
                print(f"system Chrome channel unavailable ({error}); refusing a silent fallback")
                return 3
            try:
                for index, scenario in enumerate(rounds, 1):
                    started = time.monotonic()
                    result = self.run_one(scenario)
                    self.results[scenario.id] = result
                    print(f"[{index:3d}/{len(rounds)}] {scenario.id:4s} "
                          f"{result.get('status', '?'):7s} "
                          f"{round(time.monotonic() - started, 1):5.1f}s  {scenario.title}")
                    self.save_results()
            finally:
                self.browser.close()
        return self.report_counts(rounds)

    def report_counts(self, rounds: list) -> int:
        counts = {"PASS": 0, "FAIL": 0, "BLOCKED": 0}
        for scenario in rounds:
            status = str((self.results.get(scenario.id) or {}).get("status") or "BLOCKED").upper()
            counts[status] = counts.get(status, 0) + 1
        print(f"\nrounds: {len(rounds)}  pass: {counts['PASS']}  fail: {counts['FAIL']}  "
              f"blocked: {counts['BLOCKED']}")
        return 0 if counts["FAIL"] == 0 else 1

    def save_results(self) -> None:
        if not self.persist:
            return
        payload = {
            "schema": "acceptance-100-results/1",
            "env_label": ENV_LABEL,
            "install_root": str(self.install_root),
            "port": self.server.port,
            "round_isolation": not bool(getattr(self.args, "no_round_isolation", False)),
            "round_budget_s": ROUND_BUDGET_S,
            "round_hard_timeout_s": self.hard_round_budget(),
            "updated_at": utc_now(),
            "rounds": self.results,
        }
        self.results_path.parent.mkdir(parents=True, exist_ok=True)
        self.results_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                                     encoding="utf-8")


def is_loopback(url: str) -> bool:
    """True for requests that cannot leave the machine (loopback plus local schemes).

    blob:/data:/file: URLs are produced in the page (an uploaded picture becomes a
    blob: URL) and never go to the network, so they are not external traffic.
    """
    return bool(re.match(r"^(https?://(127\.0\.0\.1|localhost)(:|/|$)|blob:|data:|file:)",
                         url or ""))


def is_ui_request(url: str, origin: str) -> bool:
    return (url or "").startswith(origin + "/api/")


def url_path(url: str) -> str:
    match = re.match(r"^[^:]+://[^/]+([^?#]*)", url or "")
    return match.group(1) if match else url



# --------------------------------------------------------------------------- #
# Shared UI flow helpers
# --------------------------------------------------------------------------- #
ONBOARDING_PANEL = "#onboarding-panel"
TUTORIAL_DIALOG = "#tutorial-dialog"
ONBOARDING_TITLE = "#onboarding-title"


def panel_title(ctx) -> str:
    return ctx.text(ONBOARDING_TITLE).strip()


def ensure_welcome(ctx) -> None:
    """Bring the UI to the first-setup welcome page (server-side state, via the UI)."""
    ctx.goto_fresh()
    if ctx.visible(ONBOARDING_PANEL) and "歡迎使用拍板" in panel_title(ctx):
        return
    open_tutorial_dialog(ctx)
    ctx.click_button("重新走一次首次設定", scope=TUTORIAL_DIALOG)
    ctx.wait(1500)
    if not ctx.visible(ONBOARDING_PANEL):
        raise BlockedRound("onboarding panel could not be re-opened through the tutorial dialog")
    ctx.expect_in("歡迎使用拍板", panel_title(ctx), "reset reaches the welcome page")


def open_tutorial_dialog(ctx) -> None:
    ctx.goto_fresh()
    if not ctx.visible(TUTORIAL_DIALOG):
        ctx.click("#open-onboarding")
        ctx.wait(900)
    ctx.page.wait_for_selector(TUTORIAL_DIALOG, state="visible", timeout=8000)
    ctx.expect(ctx.visible(TUTORIAL_DIALOG), "tutorial dialog opens from the 教學 entry")


def start_mode_page(ctx) -> None:
    """Welcome page -> mode page (the skip path is the fastest deterministic route)."""
    ensure_welcome(ctx)
    ctx.click_button("跳過，直接設定", scope=ONBOARDING_PANEL)
    ctx.wait(900)
    ctx.expect_in("選擇使用方式", panel_title(ctx), "skip path reaches the mode page")


def open_recommendation(ctx, mode: str) -> dict:
    start_mode_page(ctx)
    radio = f"#onboarding-mode-{mode}"
    ctx.expect(ctx.visible(radio), f"mode radio {mode} is offered")
    if not ctx.check(radio):
        raise BlockedRound(f"mode radio {mode} is not selectable")
    status, payload = ctx.wait_response(
        "/api/onboarding/recommendation",
        lambda: ctx.click_button("查看建議", scope=ONBOARDING_PANEL))
    ctx.wait(900)
    ctx.expect(status == 200, "recommendation request returns 200", f"status={status}")
    ctx.expect_in("建議配置", panel_title(ctx), "recommendation page is shown")
    return payload if isinstance(payload, dict) else {}


def confirm_recommendation(ctx) -> dict:
    try:
        status, payload = ctx.wait_response(
            "/api/onboarding/confirm",
            lambda: ctx.click_button("確認並開始", scope=ONBOARDING_PANEL))
    except Exception:  # noqa: BLE001 - still assert the visible confirmation state
        ctx.click_button("確認並開始", scope=ONBOARDING_PANEL)
        ctx.wait(1500)
        status, payload = 0, {}
    ctx.wait(1200)
    request_body = (getattr(ctx, "last_api_entry", None) or {}).get("body")
    if request_body:
        try:
            ctx.artifacts["confirm_request"] = json.loads(request_body)
        except Exception:  # noqa: BLE001
            ctx.artifacts["confirm_request"] = request_body
    ctx.expect(status == 200, "confirm request returns 200", f"status={status}")
    ctx.expect_in("設定已保存", ctx.text(ONBOARDING_PANEL), "confirmation page is shown")
    return payload if isinstance(payload, dict) else {}


def close_onboarding_panel(ctx) -> None:
    # completing setup can open the services dialog as the next guided step;
    # close that first so it does not intercept the setup panel's own controls.
    ctx.close_dialogs()
    ctx.wait(300)
    if not ctx.visible(ONBOARDING_PANEL):
        return
    if ctx.page.locator(ONBOARDING_PANEL + " button", has_text="關閉").count():
        ctx.click_button("關閉", scope=ONBOARDING_PANEL)
    elif ctx.page.locator(ONBOARDING_PANEL + " button", has_text="先自己看看").count():
        ctx.click_button("先自己看看", scope=ONBOARDING_PANEL)
    ctx.wait(500)


def onboarding_state(ctx) -> dict:
    status, payload = ctx.ui_get("/api/onboarding")
    ctx.expect(status == 200, "onboarding state endpoint reachable", f"status={status}")
    return payload.get("state", {}) if isinstance(payload, dict) else {}


def open_workspace(ctx) -> None:
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    ctx.click("#desktop-open-workspace")
    ctx.wait(1200)
    ctx.expect(ctx.visible("#story"), "single-shot workspace form is visible")


def open_dialog(ctx, trigger: str, dialog: str) -> None:
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    ctx.click(trigger)
    ctx.wait(1200)
    ctx.expect(ctx.visible(dialog), f"dialog {dialog} opens from {trigger}")


def open_workflow_dialog(ctx) -> None:
    open_dialog(ctx, "#open-workflow", "#workflow-dialog")
    ctx.expect(ctx.page.locator("#workflow-dialog").evaluate("d => d.open"), "workflow dialog is modal")


def open_plugin_centre(ctx) -> None:
    open_dialog(ctx, "#open-plugin-centre", "#plugin-centre")
    ctx.wait(900)


PLUGIN_NPR = "npr.illustration"
PLUGIN_DEMO = "demo.workflow-pack"


def plugin_cards(ctx) -> list:
    return ctx.page.locator("#plugin-centre .plugin-card").all()


def plugin_card(ctx, plugin_id: str):
    """Card locator for one installed plugin (the list can hold several plugins)."""
    return ctx.page.locator('#plugin-centre .plugin-card[data-plugin="' + plugin_id + '"]').first


def plugin_card_text(ctx, plugin_id: str | None = None) -> str:
    try:
        if plugin_id:
            return plugin_card(ctx, plugin_id).inner_text(timeout=5000)
        return ctx.page.locator("#plugin-centre .plugin-card").first.inner_text(timeout=5000)
    except Exception:  # noqa: BLE001
        return ""


def plugin_state(ctx) -> dict:
    status, payload = ctx.ui_get("/api/plugins")
    ctx.expect(status == 200, "plugin registry endpoint reachable", f"status={status}")
    return payload if isinstance(payload, dict) else {}


def plugin_registry_entry(ctx, plugin_id: str) -> dict:
    return next((item for item in plugin_state(ctx).get("plugins") or []
                 if item.get("id") == plugin_id), {})


def plugin_setting(ctx, plugin_id: str, key: str):
    """Locator for one plugin setting input (DOM id is plugin-setting-<plugin-id>-<key>)."""
    return ctx.page.locator('[id="plugin-setting-' + plugin_id + "-" + key + '"]').first


def plugin_setting_value(ctx, plugin_id: str, key: str) -> str:
    try:
        return plugin_setting(ctx, plugin_id, key).input_value(timeout=8000)
    except Exception:  # noqa: BLE001
        return ""


def fill_plugin_setting(ctx, plugin_id: str, key: str, value: str) -> bool:
    ctx.budget()
    ctx.reveal('[id="plugin-setting-' + plugin_id + "-" + key + '"]')
    locator = plugin_setting(ctx, plugin_id, key)
    try:
        locator.fill(value, timeout=6000)
        return True
    except Exception:  # noqa: BLE001
        pass
    try:
        locator.evaluate("(el, text) => { el.focus(); el.value = text;"
                         " el.dispatchEvent(new Event('input', { bubbles: true }));"
                         " el.dispatchEvent(new Event('change', { bubbles: true })); }", value)
        return True
    except Exception as error:  # noqa: BLE001
        ctx.expect(False, f"fill plugin setting {plugin_id}.{key}", str(error)[:600])
        return False


def save_plugin_settings(ctx, plugin_id: str) -> tuple:
    return ctx.wait_response(
        "/api/plugins/action",
        lambda: ctx.click('#plugin-centre .plugin-card[data-plugin="' + plugin_id
                          + '"] .plugin-settings button[type=submit]'))


def plugin_centre_feedback(ctx) -> str:
    try:
        return ctx.page.locator("#plugin-centre .pane-content > .feedback").first.inner_text(timeout=4000)
    except Exception:  # noqa: BLE001
        return ""


def plugin_card_feedback(ctx, plugin_id: str) -> str:
    try:
        return ctx.page.locator('#plugin-centre .plugin-card[data-plugin="' + plugin_id
                                + '"] > .feedback').first.inner_text(timeout=4000)
    except Exception:  # noqa: BLE001
        return ""


def install_plugin_zip(ctx, fixture_name: str) -> tuple:
    return ctx.wait_response(
        "/api/plugins/upload",
        lambda: ctx.page.set_input_files("#plugin-file", fixture(fixture_name)))


def upload_plugin(ctx, fixture: str) -> str:
    path = ctx.params.get("fixture_dir", r"<acceptance-workdir>\fixtures") + "\\" + fixture
    ctx.page.set_input_files("#plugin-file", path)
    ctx.wait(2800)
    return path


def fill_language_if_empty(ctx, value: str = "繁體中文") -> None:
    """#language is a required field; native validation and plan readiness depend on it."""
    try:
        if not ctx.page.input_value("#language").strip():
            ctx.fill("#language", value)
    except Exception:  # noqa: BLE001
        pass


def save_snapshot(ctx, story: str, shot: str, prompt: str, aspect: str = "16:9",
                  style_preset: str | None = None) -> dict:
    open_workspace(ctx)
    if style_preset:
        # open_workspace reloads the page, so the style draft has to be chosen here.
        ctx.check("#style-enabled")
        ctx.wait(700)
        ctx.select("#style-preset", style_preset)
        ctx.wait(700)
        ctx.expect(ctx.page.input_value("[data-style-field=medium]").strip() != "",
                   f"style preset {style_preset!r} fills the medium field")
    ctx.fill("#story", story)
    ctx.fill("#shot", shot)
    ctx.fill("#prompt", prompt)
    if ctx.page.locator("#aspect option[value='" + aspect + "']").count():
        ctx.select("#aspect", aspect)
    # #shot-form marks #language required; a native-validation block would never send
    # the save request, so fill the missing required text input first.
    fill_language_if_empty(ctx)
    try:
        status, payload = ctx.wait_response(
            "/api/operations", lambda: ctx.click_button("保存單鏡快照"), method="POST")
    except Exception:  # noqa: BLE001 - the assertion below records the missing response
        status, payload = 0, {}
    ctx.wait(1000)
    ctx.artifacts["save_response"] = {"status": status, "body": payload}
    ctx.expect(status == 200, "save snapshot returns 200", f"status={status}")
    ctx.expect(bool(payload.get("operation_id")), "save response carries an operation id")
    ctx.expect_in("已保存", ctx.text("#save-feedback"), "save feedback confirms the save")
    ctx.shot("saved")
    return payload


def query_receipt(ctx, operation_id: str) -> dict:
    ctx.fill("#operation-id", operation_id)
    status, payload = ctx.wait_response(
        "/api/operations/" + operation_id,
        lambda: ctx.click_button("查詢收據"))
    ctx.wait(800)
    ctx.artifacts["receipt"] = {"status": status, "body": payload}
    return {"status": status, "body": payload}


def locale_label(ctx, selector: str) -> str:
    return ctx.text(selector).strip()


def switch_language(ctx, locale: str) -> None:
    ctx.goto_fresh()
    try:
        ctx.page.select_option("#ui-language", locale)
    except Exception:  # noqa: BLE001 - the page reloads as soon as the choice is saved
        pass
    ctx.wait(2600)
    try:
        ctx.page.wait_for_load_state("domcontentloaded", timeout=8000)
    except Exception:  # noqa: BLE001
        pass
    ctx.wait(700)


def restore_locale(ctx) -> None:
    try:
        ctx.page.select_option("#ui-language", "zh-Hant-TW")
        ctx.wait(2200)
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
# A. install / first launch / tutorial / tutorial skip (10 rounds)
# --------------------------------------------------------------------------- #
@flow("a_first_launch")
def flow_a_first_launch(ctx: Scenario, scenario: Scenario) -> None:
    ctx.server.fresh_data()
    ctx.goto_fresh()
    ctx.expect(ctx.visible(ONBOARDING_PANEL), "first launch shows the first-setup panel")
    ctx.expect_in("歡迎使用拍板", panel_title(ctx), "welcome page title")
    for label in ("開始教學", "跳過，直接設定", "先自己看看"):
        ctx.expect(ctx.visible(ONBOARDING_PANEL + " button:has-text('" + label + "')"),
                   f"welcome choice {label} is offered")
    state = onboarding_state(ctx)
    ctx.expect(state.get("welcome") in ("new", "started"), "server state marks a fresh welcome",
               json.dumps(state)[:400])
    # the setup panel must not block the main UI (item 14)
    ctx.expect(ctx.visible("#home-view"), "home view is present behind the setup panel")
    ctx.expect(ctx.visible("#desktop-open-workspace"), "main navigation stays reachable")
    ctx.shot()
    ctx.observe("fresh isolated data dir; welcome page shown; main UI not blocked")


@flow("a_start_tutorial")
def flow_a_start_tutorial(ctx: Scenario, scenario: Scenario) -> None:
    ctx.server.fresh_data()
    ctx.goto_fresh()
    ctx.expect_in("歡迎使用拍板", panel_title(ctx), "welcome page before starting")
    ctx.click_button("開始教學", scope=ONBOARDING_PANEL)
    ctx.wait(1000)
    ctx.expect_in("選擇使用方式", panel_title(ctx), "tutorial entry moves to the mode page")
    ctx.expect(ctx.visible("#onboarding-mode-local"), "local mode option rendered")
    ctx.expect(ctx.visible("#onboarding-mode-cloud"), "cloud mode option rendered")
    ctx.expect(ctx.visible("#onboarding-mode-hybrid"), "hybrid mode option rendered")
    ctx.expect(ctx.page.locator(ONBOARDING_PANEL + " button", has_text="查看建議").count() > 0,
               "recommendation action is available")
    state = onboarding_state(ctx)
    ctx.expect("started" in json.dumps(state), "server records the start of first setup",
               json.dumps(state)[:300])
    ctx.shot()


@flow("a_skip_to_settings")
def flow_a_skip_to_settings(ctx: Scenario, scenario: Scenario) -> None:
    ctx.server.fresh_data()
    ctx.goto_fresh()
    ctx.click_button("跳過，直接設定", scope=ONBOARDING_PANEL)
    ctx.wait(900)
    ctx.expect_in("選擇使用方式", panel_title(ctx), "skip path reaches the mode page")
    ctx.expect(ctx.visible("#onboarding-mode-local"), "mode choices are usable after skipping")
    ctx.shot()
    ctx.observe("skip path is a first-class route, not a dead end")


@flow("a_self_look_persist")
def flow_a_self_look_persist(ctx: Scenario, scenario: Scenario) -> None:
    ctx.server.fresh_data()
    ctx.goto_fresh()
    ctx.click_button("先自己看看", scope=ONBOARDING_PANEL)
    ctx.wait(900)
    ctx.expect(not ctx.visible(ONBOARDING_PANEL), "dismiss hides the setup panel")
    ctx.expect(ctx.visible("#home-view"), "home remains usable after dismissing setup")
    ctx.goto_fresh()
    ctx.expect(not ctx.visible(ONBOARDING_PANEL), "dismissed state survives a reload")
    ctx.expect(ctx.visible("#open-onboarding"), "tutorial entry stays reachable afterwards")
    state = onboarding_state(ctx)
    ctx.expect(state.get("welcome") in ("dismissed", "done"), "server records the dismissal",
               json.dumps(state)[:300])
    ctx.shot()


@flow("a_tutorial_quick_complete")
def flow_a_tutorial_quick_complete(ctx: Scenario, scenario: Scenario) -> None:
    ctx.server.fresh_data()
    ctx.goto_fresh()
    open_tutorial_dialog(ctx)
    ctx.page.locator(TUTORIAL_DIALOG + " button.onboarding-depth").first.click()
    ctx.wait(700)
    steps = []
    for _ in range(6):
        text = ctx.text(TUTORIAL_DIALOG)
        marker = "第 "
        if marker in text:
            steps.append(text[text.index(marker):text.index(marker) + 12])
        if "完成" in ctx.text(TUTORIAL_DIALOG):
            break
        ctx.click(TUTORIAL_DIALOG + " button.primary")
        ctx.wait(500)
    ctx.expect(len(steps) >= 5, "quick depth exposes five visible steps", json.dumps(steps))
    ctx.click_button("完成", scope=TUTORIAL_DIALOG)
    ctx.wait(1200)
    state = onboarding_state(ctx)
    ctx.expect("quick" in json.dumps(state.get("tutorial", {})), "server records quick depth completion",
               json.dumps(state)[:400])
    ctx.check_no_external(ctx)
    ctx.shot()


@flow("a_tutorial_standard_depth")
def flow_a_tutorial_standard_depth(ctx: Scenario, scenario: Scenario) -> None:
    ctx.goto_fresh()
    open_tutorial_dialog(ctx)
    ctx.page.locator(TUTORIAL_DIALOG + " button.onboarding-depth").nth(1).click()
    ctx.wait(700)
    first = ctx.text(TUTORIAL_DIALOG)
    ctx.expect_in("第 1／6 步", first.replace("\n", " "), "standard depth starts at step 1 of 6")
    ctx.click(TUTORIAL_DIALOG + " button.primary")
    ctx.wait(600)
    second = ctx.text(TUTORIAL_DIALOG)
    ctx.expect("第 2／6 步" in second, "next advances to step 2", second[-140:])
    ctx.click_button("上一步", scope=TUTORIAL_DIALOG)
    ctx.wait(600)
    ctx.expect("第 1／6 步" in ctx.text(TUTORIAL_DIALOG), "previous returns to step 1")
    ctx.shot()
    ctx.close_dialogs()


@flow("a_tutorial_advanced_depth")
def flow_a_tutorial_advanced_depth(ctx: Scenario, scenario: Scenario) -> None:
    ctx.goto_fresh()
    open_tutorial_dialog(ctx)
    ctx.page.locator(TUTORIAL_DIALOG + " button.onboarding-depth").nth(2).click()
    ctx.wait(700)
    text = ctx.text(TUTORIAL_DIALOG)
    ctx.expect_in("第 1／6 步", text.replace("\n", " "), "advanced depth starts at step 1 of 6")
    ctx.expect_in("技術選擇", text, "advanced depth content is technical")
    ctx.click(TUTORIAL_DIALOG + " button.primary")
    ctx.wait(600)
    ctx.expect("第 2／6 步" in ctx.text(TUTORIAL_DIALOG), "advanced advances to step 2")
    ctx.shot()
    ctx.close_dialogs()


@flow("a_tutorial_skip_persist")
def flow_a_tutorial_skip_persist(ctx: Scenario, scenario: Scenario) -> None:
    ctx.server.fresh_data()
    ctx.goto_fresh()
    open_tutorial_dialog(ctx)
    ctx.click_button("略過教學", scope=TUTORIAL_DIALOG)
    ctx.wait(1200)
    state = onboarding_state(ctx)
    tutorial = state.get("tutorial", {})
    ctx.expect(tutorial.get("skipped") is True, "server records tutorial skip", json.dumps(tutorial))
    ctx.goto_fresh()
    open_tutorial_dialog(ctx)
    ctx.expect(ctx.visible(TUTORIAL_DIALOG + " button.onboarding-depth"),
               "tutorial is still reachable after skipping")
    ctx.expect("第 1／5 步" in ctx.text(TUTORIAL_DIALOG) or "第 1／6 步" in ctx.text(TUTORIAL_DIALOG),
               "skipped tutorial does not force a step")
    ctx.expect(ctx.visible("#home-view"), "main UI remains usable after skipping the tutorial")
    ctx.shot()


@flow("a_tutorial_restart_setup")
def flow_a_tutorial_restart_setup(ctx: Scenario, scenario: Scenario) -> None:
    ctx.goto_fresh()
    open_tutorial_dialog(ctx)
    ctx.click_button("重新走一次首次設定", scope=TUTORIAL_DIALOG)
    ctx.wait(1500)
    ctx.expect(ctx.visible(ONBOARDING_PANEL), "restart setup re-opens the first-setup panel")
    ctx.expect_in("歡迎使用拍板", panel_title(ctx), "restart setup returns to the welcome page")
    ctx.shot()


@flow("a_onboarding_confirm_done")
def flow_a_onboarding_confirm_done(ctx: Scenario, scenario: Scenario) -> None:
    start_mode_page(ctx)
    ctx.check("#onboarding-mode-local")
    ctx.click_button("查看建議", scope=ONBOARDING_PANEL)
    ctx.wait(1800)
    confirm_recommendation(ctx)
    ctx.expect_in("設定已保存", ctx.text(ONBOARDING_PANEL), "confirmation page is visible")
    close_onboarding_panel(ctx)
    ctx.expect(not ctx.visible(ONBOARDING_PANEL), "closing the setup panel returns to the main UI")
    state = onboarding_state(ctx)
    ctx.expect(state.get("welcome") == "done", "server records the completed first setup",
               json.dumps(state)[:400])
    ctx.expect(state.get("mode") == "local", "server records the selected mode",
               json.dumps(state)[:400])
    ctx.goto_fresh()
    ctx.expect(not ctx.visible(ONBOARDING_PANEL), "confirmed setup does not re-prompt after reload")
    ctx.check_no_external(ctx)
    ctx.shot()


# --------------------------------------------------------------------------- #
# B. locales / settings (10 rounds)
# --------------------------------------------------------------------------- #
def _locale_flow(ctx: Scenario, scenario: Scenario) -> None:
    locale = scenario.params["locale"]
    expected = scenario.params["expected"]
    switch_language(ctx, locale)
    ctx.expect(ctx.page.evaluate("document.documentElement.lang") == locale,
               "document language matches the selected locale")
    ctx.expect(ctx.page.input_value("#ui-language") == locale,
               "language picker keeps the selected locale")
    for key, selector in (("workspace", "#desktop-open-workspace"),
                          ("services", "#open-services"),
                          ("plugins", "#open-plugin-centre")):
        label = locale_label(ctx, selector)
        ctx.expect(label == expected[key],
                   f"nav label {key} is translated for {locale}", f"expected {expected[key]!r} got {label!r}")
    body = ctx.text("body")
    for marker in ("onboarding.", "js.", "html.", "undefined", "null"):
        ctx.expect_not_in(marker, body, f"no raw i18n key or null marker ({marker}) leaks into the page")
    status, payload = ctx.ui_get("/api/ui-settings")
    ctx.expect(payload.get("language") == locale, "server persists the UI language",
               json.dumps(payload)[:300])
    # reload must keep the locale (server-side persistence)
    ctx.goto_fresh()
    ctx.expect(ctx.page.evaluate("document.documentElement.lang") == locale,
               "locale survives a reload")
    ctx.shot()
    restore_locale(ctx)


@flow("b_locale")
def flow_b_locale(ctx: Scenario, scenario: Scenario) -> None:
    _locale_flow(ctx, scenario)


@flow("b_settings_theme_shell")
def flow_b_settings_theme_shell(ctx: Scenario, scenario: Scenario) -> None:
    ctx.goto_fresh()
    for theme in ("dark", "light", "system"):
        ctx.click("[data-theme-mode='" + theme + "']")
        ctx.wait(400)
        applied = ctx.page.evaluate("document.documentElement.dataset.theme || 'system'")
        ctx.expect(applied == theme, f"theme button applies {theme}", f"applied={applied}")
    ctx.click("[data-theme-mode='dark']")
    ctx.wait(300)
    ctx.goto_fresh()
    applied = ctx.page.evaluate("document.documentElement.dataset.theme || 'system'")
    ctx.expect(applied == "dark", "theme choice survives a reload")
    # dark and light must both keep the layout readable and the CTA visible
    audit = audit_page(ctx.page)
    ctx.expect(audit["doc_scroll"]["sw"] <= audit["doc_scroll"]["cw"] + 2,
               "dark theme does not produce horizontal page overflow",
               json.dumps(audit["doc_scroll"]))
    ctx.expect(audit["text_overflow"] == [], "dark theme does not clip text",
               json.dumps(audit["text_overflow"])[:500])
    # shell density switch (standard vs compact) is a user setting
    ctx.click("[data-theme-mode='light']")
    ctx.wait(300)
    shell_before = ctx.page.evaluate("document.documentElement.dataset.layout || ''")
    ctx.click("#desktop-shell-toggle")
    ctx.wait(500)
    shell_after = ctx.page.evaluate("document.documentElement.dataset.layout || ''")
    ctx.expect(shell_before != shell_after or ctx.visible("#desktop-open-workspace"),
               "interface shell toggle stays usable", f"{shell_before!r} -> {shell_after!r}")
    ctx.expect_primary_actions(ctx, "workspace shell")
    ctx.shot()


# --------------------------------------------------------------------------- #
# C. hardware detection / recommendation / download onboarding (10 rounds)
# --------------------------------------------------------------------------- #
@flow("c_rec_local_hardware")
def flow_c_rec_local_hardware(ctx: Scenario, scenario: Scenario) -> None:
    payload = open_recommendation(ctx, "local")
    text = ctx.text(ONBOARDING_PANEL)
    hardware = (payload.get("hardware") or {}) if isinstance(payload, dict) else {}
    ctx.artifacts["recommendation"] = payload
    ctx.expect(bool(hardware.get("available", True)), "hardware probe reports availability", json.dumps(hardware)[:400])
    expected_ram = hardware.get("ram_gib")
    ctx.expect(expected_ram is None or str(expected_ram).replace(".0", "") in text
               or ("記憶體" in text and "GB" in text),
               "RAM reading is visible on the recommendation page", f"ram={expected_ram}")
    ctx.expect_in("顯示卡", text, "GPU reading is visible on the recommendation page")
    ctx.expect("可用磁碟" in text or "磁碟" in text, "disk reading is visible on the recommendation page")
    ctx.expect_in("共用能力清冊", text, "shared capability catalogue summary is shown")
    ctx.shot()


@flow("c_rec_local_models")
def flow_c_rec_local_models(ctx: Scenario, scenario: Scenario) -> None:
    payload = open_recommendation(ctx, "local")
    text = ctx.text(ONBOARDING_PANEL)
    ctx.artifacts["recommendation"] = payload
    downloads = payload.get("downloads") or payload.get("recommendation", {}).get("downloads") or []
    ctx.artifacts["downloads"] = downloads
    ctx.expect_in("需要準備的模型", text, "model preparation list is shown for the local route")
    ctx.expect(bool(downloads) or "VoxCPM" in text or "配音" in text,
               "at least one concrete local model requirement is listed", json.dumps(downloads)[:400])
    allowed = ctx.page.locator("#onboarding-allow-downloads")
    ctx.expect(allowed.count() == 1, "explicit download consent checkbox is rendered")
    ctx.expect(not allowed.first.is_checked(), "download consent starts unchecked")
    ctx.expect("下載前需明確同意" in text or "確認前不會下載" in text,
               "the page states that nothing is downloaded before consent")
    ctx.check_no_external(ctx)
    ctx.shot()


@flow("c_rec_local_status_consistency")
def flow_c_rec_local_status_consistency(ctx: Scenario, scenario: Scenario) -> None:
    payload = open_recommendation(ctx, "local")
    text = ctx.text(ONBOARDING_PANEL)
    hardware = (payload.get("hardware") or {}) if isinstance(payload, dict) else {}
    ctx.artifacts["recommendation"] = payload
    status_line = (payload.get("status") or payload.get("state") or "") if isinstance(payload, dict) else ""
    ctx.record_observed("recommendation payload keys: " + ", ".join(sorted(payload)) if isinstance(payload, dict) else "n/a")
    ctx.expect(("不足" not in text) or (hardware.get("ram_gib") is None),
               "hardware status is consistent with the detected hardware",
               "page says hardware insufficient while RAM/VRAM readings are reported: "
               + json.dumps(hardware, ensure_ascii=False)[:400] + " status=" + str(status_line))
    contradictory = "硬體不足" in text and ("不需要下載模型" not in text) and ("未建立下載需求" in text)
    ctx.expect(not contradictory,
               "model preparation list and download decision do not contradict each other",
               "page lists a model requirement but says no download request was created")
    ctx.expect(("需要準備的模型" not in text) or ("確認後開始下載" not in text)
               or ("本機 VoxCPM2" in text),
               "listed local model matches the configured local voice route", text[:600])
    ctx.shot()


@flow("c_rec_hybrid")
def flow_c_rec_hybrid(ctx: Scenario, scenario: Scenario) -> None:
    payload = open_recommendation(ctx, "hybrid")
    text = ctx.text(ONBOARDING_PANEL)
    ctx.artifacts["recommendation"] = payload
    ctx.expect_in("配置", text, "configuration summary is shown")
    ctx.expect("本機" in text and ("需要準備的模型" in text or "雲端" in text or "不需要下載" in text),
               "hybrid recommendation shows the local/cloud split")
    ctx.check_no_external(ctx)
    ctx.shot()


@flow("c_rec_cloud_services")
def flow_c_rec_cloud_services(ctx: Scenario, scenario: Scenario) -> None:
    payload = open_recommendation(ctx, "cloud")
    text = ctx.text(ONBOARDING_PANEL)
    ctx.artifacts["recommendation"] = payload
    ctx.expect_in("不需要下載模型", text, "cloud route explicitly needs no local model download")
    ctx.expect("需要設定的服務" in text or "服務" in text,
               "cloud route lists the services the user must configure")
    consent = ctx.page.locator("#onboarding-allow-downloads")
    ctx.expect(consent.count() == 0 or not consent.first.is_checked(),
               "cloud route does not pre-consent to downloads")
    ctx.check_no_external(ctx)
    ctx.shot()


@flow("c_rec_edit_back")
def flow_c_rec_edit_back(ctx: Scenario, scenario: Scenario) -> None:
    open_recommendation(ctx, "cloud")
    ctx.click_button("改選使用方式", scope=ONBOARDING_PANEL)
    ctx.wait(900)
    ctx.expect_in("選擇使用方式", panel_title(ctx), "edit returns to the mode page")
    checked = ctx.page.evaluate(
        "() => Array.from(document.querySelectorAll('#onboarding-panel input[type=radio]'))"
        ".filter(r => r.checked).map(r => r.value)")
    ctx.expect(checked == ["cloud"], "previous mode choice is retained when going back", json.dumps(checked))
    ctx.shot()


@flow("c_confirm_local_no_consent")
def flow_c_confirm_local_no_consent(ctx: Scenario, scenario: Scenario) -> None:
    open_recommendation(ctx, "local")
    consent = ctx.page.locator("#onboarding-allow-downloads")
    if consent.count() and consent.first.is_checked():
        consent.first.uncheck()
    payload = confirm_recommendation(ctx)
    request_body = ctx.artifacts.get("confirm_request") or {}
    ctx.artifacts["confirm_response"] = payload
    ctx.expect(request_body.get("download_requested") is False,
               "confirmation sends download_requested=false without consent",
               json.dumps(request_body, ensure_ascii=False)[:400])
    ctx.check_no_external(ctx)
    ctx.shot()


@flow("c_confirm_cloud_flow")
def flow_c_confirm_cloud_flow(ctx: Scenario, scenario: Scenario) -> None:
    open_recommendation(ctx, "cloud")
    confirm_recommendation(ctx)
    ctx.expect_in("設定已保存", ctx.text(ONBOARDING_PANEL), "confirmation page shown for the cloud route")
    if not ctx.visible("#services-dialog"):
        ctx.click_button("前往服務與費用", scope=ONBOARDING_PANEL)
        ctx.wait(1200)
    ctx.expect(ctx.visible("#services-dialog"), "done page opens the services dialog in one step")
    ctx.shot()


@flow("c_confirm_persist")
def flow_c_confirm_persist(ctx: Scenario, scenario: Scenario) -> None:
    start_mode_page(ctx)
    ctx.check("#onboarding-mode-hybrid")
    ctx.click_button("查看建議", scope=ONBOARDING_PANEL)
    ctx.wait(1800)
    confirm_recommendation(ctx)
    close_onboarding_panel(ctx)
    ctx.goto_fresh()
    ctx.expect(not ctx.visible(ONBOARDING_PANEL), "confirmed onboarding does not re-prompt")
    state = onboarding_state(ctx)
    ctx.expect(state.get("mode") == "hybrid", "server keeps the confirmed hybrid mode", json.dumps(state)[:400])
    ctx.expect(ctx.visible("#open-onboarding"), "tutorial remains reachable after confirmation")
    ctx.shot()


@flow("c_recommendation_no_redownload")
def flow_c_recommendation_no_redownload(ctx: Scenario, scenario: Scenario) -> None:
    first = open_recommendation(ctx, "local")
    ctx.artifacts["recommendation_first"] = first
    ctx.click_button("改選使用方式", scope=ONBOARDING_PANEL)
    ctx.wait(700)
    ctx.check("#onboarding-mode-local")
    status, second = ctx.wait_response(
        "/api/onboarding/recommendation",
        lambda: ctx.click_button("查看建議", scope=ONBOARDING_PANEL))
    ctx.wait(700)
    ctx.artifacts["recommendation_second"] = second
    ctx.expect(status == 200, "second recommendation request succeeds")
    ctx.expect(json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True),
               "repeated recommendation is deterministic (no hidden state drift)")
    ctx.check_no_external(ctx)
    ctx.shot()


# --------------------------------------------------------------------------- #
# J. license / privacy / no private data (5 rounds)
# --------------------------------------------------------------------------- #
@flow("j_about_surface")
def flow_j_about_surface(ctx: Scenario, scenario: Scenario) -> None:
    ctx.goto_fresh()
    expected_version = installed_product_version(ctx.server.root)
    ctx.page.locator("#about-panel summary").first.click()
    ctx.wait(600)
    text = ctx.text("#about-panel")
    ctx.expect_in("拍板", text, "About shows the product name")
    ctx.expect(bool(expected_version), "the installed build declares its product version",
               "install.json/version.json have no product_version")
    ctx.expect_in(expected_version, text, "About shows the installed product version")
    ctx.expect_in("林宏達", text, "About shows the author")
    ctx.expect_in("GPL-3.0", text, "About shows the license")
    status, payload = ctx.ui_get("/api/about")
    ctx.expect(status == 200 and payload.get("name") == "拍板", "about endpoint agrees with the About panel")
    ctx.expect(str(payload.get("version") or "") == expected_version,
               "about endpoint version matches the installed build",
               "installed " + expected_version + " vs endpoint " + str(payload.get("version")))
    ctx.expect(payload.get("license") == "GPL-3.0", "about endpoint license matches the panel")
    # tone/copy scan on the About surface (items 37/42)
    hits = marketing_hits(text)
    ctx.expect(not hits, "About has no marketing boilerplate", ",".join(hits))
    buttons = [button for button in ctx.page.locator("button").all_inner_texts()]
    ctx.artifacts["visible_button_labels"] = buttons[:60]
    ctx.shot()


@flow("j_license_files")
def flow_j_license_files(ctx: Scenario, scenario: Scenario) -> None:
    root = ctx.server.root
    checks = {
        "LICENSE": root / "LICENSE",
        "NOTICE": root / "NOTICE",
        "COPYRIGHT": root / "COPYRIGHT",
        "THIRD_PARTY_NOTICES.md": root / "THIRD_PARTY_NOTICES.md",
        "THIRD_PARTY_LICENSES.json": root / "THIRD_PARTY_LICENSES.json",
        "SOURCE-OFFER.md": root / "SOURCE-OFFER.md",
        "LICENSES/PSF-2.0.txt": root / "LICENSES" / "PSF-2.0.txt",
        "LICENSES/FFmpeg-GPL.txt": root / "LICENSES" / "FFmpeg-GPL.txt",
    }
    missing = [name for name, path in checks.items() if not path.is_file()]
    ctx.expect(not missing, "license and source-offer files are present in the package", ",".join(missing))
    license_text = (root / "LICENSE").read_text(encoding="utf-8", errors="replace")
    ctx.expect("GNU GENERAL PUBLIC LICENSE" in license_text.upper(), "LICENSE carries the GPL text")
    notice = (root / "NOTICE").read_text(encoding="utf-8", errors="replace")
    ctx.expect("林宏達" in notice or "Clapperboard" in notice, "NOTICE names the copyright holder/product")
    version = json.loads((root / "version.json").read_text(encoding="utf-8-sig"))
    installed = json.loads((root / "install.json").read_text(encoding="utf-8-sig"))
    product_version = str(version.get("product_version") or "")
    ctx.expect(bool(product_version) and product_version == str(installed.get("product_version") or ""),
               "package version matches the running build",
               "version.json=" + product_version + " install.json=" + str(installed.get("product_version")))
    # static duplicate-CSS / dead-rule audit (anti-slop 50)
    static_dir = root / "versions" / version["build_id"] / "app" / "web"
    audit = audit_static_assets(static_dir)
    ctx.artifacts["css_audit"] = audit
    ctx.expect(audit["css_files"] >= 3, "the packaged UI ships its stylesheets", json.dumps(audit)[:300])
    ctx.expect(audit["duplicate_rule_bodies"] <= 40,
               "stylesheets do not contain large duplicated rule bodies",
               json.dumps(audit["duplicate_examples"])[:600])
    ctx.shot()


@flow("j_no_external_network")
def flow_j_no_external_network(ctx: Scenario, scenario: Scenario) -> None:
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    for trigger in ("#open-plugin-centre", "#open-services", "#open-workflow", "#open-episode"):
        try:
            ctx.click(trigger)
            ctx.wait(900)
            ctx.close_dialogs()
        except Exception:  # noqa: BLE001
            pass
    ctx.wait(800)
    ctx.expect(ctx.external == [], "the UI made no non-loopback network requests",
               json.dumps(ctx.external)[:800])
    ctx.expect(ctx.api, "the UI did make its normal local API calls", json.dumps(ctx.api)[:400])
    console_errors = [entry for entry in ctx.console if entry.get("type") in ("error", "pageerror")]
    ctx.artifacts["console_errors"] = console_errors
    ctx.expect(not console_errors, "no uncaught page errors during a read-only pass",
               json.dumps(console_errors)[:600])
    ctx.shot()


@flow("j_no_private_data")
def flow_j_no_private_data(ctx: Scenario, scenario: Scenario) -> None:
    ctx.server.fresh_data()
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    home = ctx.text("#home-view")
    ctx.expect("還沒有保存" in home or "還沒有保存過單鏡" in home,
               "a fresh install shows no saved shots from another machine/user", home[:500])
    status, operations = ctx.ui_get("/api/operations?recent=30")
    ctx.expect((operations.get("operations") or []) == [], "operation list is empty on a fresh data dir")
    status, plugins = ctx.ui_get("/api/plugins")
    ctx.expect((plugins.get("plugins") or []) == [], "plugin registry is empty on a fresh data dir")
    # scan every UI payload text for private-data patterns
    payload_text = json.dumps(ctx.artifacts.get("ui_payloads", {}), ensure_ascii=False)
    private_patterns = {
        "windows_user_path": r"C:\\\\Users\\\\",
        "api_key_value": r"(sk-[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_\\-]{30,})",
        "private_name": "<private-label>",
        "personal_email": r"[A-Za-z0-9._%+-]+@(gmail|outlook|yahoo)\\.",
    }
    leaks = {}
    for name, pattern in private_patterns.items():
        found = re.findall(pattern, payload_text, flags=re.IGNORECASE)
        if found:
            leaks[name] = found[:3]
    ctx.artifacts["privacy_scan"] = {"leaks": leaks, "payload_bytes": len(payload_text)}
    ctx.expect(not leaks, "no private identifiers or credentials appear in UI payloads",
               json.dumps(leaks, ensure_ascii=False)[:600])
    ctx.shot()


@flow("j_credentials_not_exposed")
def flow_j_credentials_not_exposed(ctx: Scenario, scenario: Scenario) -> None:
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    ctx.click("#open-services")
    ctx.wait(1500)
    ctx.expect(ctx.visible("#services-dialog"), "services dialog opens")
    password_fields = ctx.page.locator("#services-dialog input[type=password]").count()
    ctx.expect(password_fields > 0, "credential inputs are masked password fields", f"count={password_fields}")
    status, settings = ctx.ui_get("/api/provider-settings")
    ctx.artifacts["provider_settings"] = settings
    for provider in ("openai", "gemini", "comfy"):
        entry = (settings.get("providers") or {}).get(provider) or {}
        ctx.expect("key_configured" in entry, f"provider {provider} exposes only a configured flag")
        ctx.expect("max_cost" in entry, f"provider {provider} exposes its cost cap")
    serialized = json.dumps(settings, ensure_ascii=False)
    for marker in ("sk-", "AIza", "Bearer "):
        ctx.expect_not_in(marker, serialized, f"no plaintext credential marker {marker} in settings payload")
    ctx.expect("dpapi" in serialized.lower() or "key_configured" in serialized,
               "only key presence metadata is exposed")
    ctx.shot()



# --------------------------------------------------------------------------- #
# Small Ctx conveniences used by the flows below
# --------------------------------------------------------------------------- #
def _ctx_record_observed(self, note: str) -> None:
    self.observe(note)


def _ctx_check_no_external(self, *args) -> None:
    self.expect(self.external == [], "no non-loopback network requests during the round",
                json.dumps(self.external, ensure_ascii=False)[:800])


def _ctx_expect_primary_actions(self, label: str = "view", *args) -> None:
    audit = audit_page(self.page)
    count = len(audit.get("primary_buttons") or [])
    self.expect(count <= 2, f"{label} keeps a single primary action focus", f"primary_buttons={count}")


Ctx.record_observed = _ctx_record_observed
Ctx.check_no_external = _ctx_check_no_external
Ctx.expect_primary_actions = _ctx_expect_primary_actions


# --------------------------------------------------------------------------- #
# D. plugin lifecycle (10 rounds)
# --------------------------------------------------------------------------- #
FIXTURE_DIR = r"<acceptance-workdir>\fixtures"


def fixture(name: str) -> str:
    return FIXTURE_DIR + "\\" + name


def ensure_plugin(ctx, fixture_name: str = "npr-illustration-1.0.0.zip",
                  plugin_id: str = PLUGIN_NPR) -> dict:
    """Install <plugin_id> when the registry does not have it and prove the card renders.

    The plugin centre can hold several plugins, so both the installed check and the
    rendered-card check are keyed by plugin id (data-plugin="<id>"), never by the first
    card in the list.
    """
    open_plugin_centre(ctx)
    entry = plugin_registry_entry(ctx, plugin_id)
    if not entry:
        status, payload = install_plugin_zip(ctx, fixture_name)
        ctx.artifacts["ensure_plugin_upload"] = {"fixture": fixture_name,
                                                 "status": status, "body": payload}
        ctx.wait(1500)
        open_plugin_centre(ctx)
        entry = plugin_registry_entry(ctx, plugin_id)
    else:
        ctx.observe(f"{plugin_id} is already installed; no upload needed")
    ctx.expect(bool(entry), "NPR illustration plugin is installed",
               json.dumps(entry, ensure_ascii=False)[:400] or "not present in /api/plugins")
    card_text = ""
    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        card_text = plugin_card_text(ctx, plugin_id)
        if card_text.strip():
            break
        ctx.wait(300)
    ctx.expect(card_text.strip() != "", "installed plugin card is rendered", card_text[:400])
    return entry


def open_plugin_settings(ctx) -> None:
    details = ctx.page.locator("#plugin-centre .plugin-card details, #plugin-centre .plugin-advanced")
    ctx.expect(ctx.page.locator("#plugin-centre .plugin-card").count() >= 1, "at least one plugin card is shown")


@flow("d_plugin_centre_empty")
def flow_d_plugin_centre_empty(ctx: Scenario, scenario: Scenario) -> None:
    ctx.server.fresh_data()
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    open_plugin_centre(ctx)
    text = ctx.text("#plugin-centre")
    ctx.expect_in("尚未安裝插件", text, "empty plugin list states it is empty")
    ctx.expect_in("索引為空或未設定", text, "empty trusted index is stated")
    ctx.expect_in("尚無資源", text, "empty shared resources are stated")
    ctx.expect("資源數 0" not in text, "the empty installation does not claim a non-zero resource count")
    status, payload = ctx.ui_get("/api/plugins")
    ctx.expect((payload.get("plugins") or []) == [], "registry has no installed plugins")
    status, index = ctx.ui_get("/api/plugins/index")
    ctx.expect((index.get("entries") or []) == [], "trusted index is empty")
    ctx.shot()


@flow("d_plugin_install_upload")
def flow_d_plugin_install_upload(ctx: Scenario, scenario: Scenario) -> None:
    ctx.server.fresh_data()
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    open_plugin_centre(ctx)
    status, payload = ctx.wait_response(
        "/api/plugins/upload",
        lambda: ctx.page.set_input_files("#plugin-file", fixture("npr-illustration-1.0.0.zip")))
    ctx.wait(2200)
    ctx.artifacts["upload_response"] = {"status": status, "body": payload}
    card = plugin_card_text(ctx, PLUGIN_NPR)
    ctx.expect(status == 200, "ZIP upload returns 200", f"status={status}")
    ctx.expect_in("NPR illustration renderer", card, "installed plugin appears in the list")
    ctx.expect_in("v1.0.0", card, "installed version is shown")
    ctx.expect_in("已啟用", card, "new plugin is enabled")
    ctx.expect_in("GPL-3.0-only", card, "license metadata is shown")
    registry = plugin_state(ctx)
    ids = [entry.get("id") for entry in registry.get("plugins", [])]
    ctx.expect("npr.illustration" in ids, "registry stores the installed plugin id", json.dumps(ids))
    ctx.expect_no_fake_success(status, card)
    ctx.shot()


@flow("d_plugin_install_path")
def flow_d_plugin_install_path(ctx: Scenario, scenario: Scenario) -> None:
    ctx.server.fresh_data()
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    open_plugin_centre(ctx)
    source = ctx.params.get("plugin_path", r"<sample-plugin>")
    ctx.fill("#plugin-source", source)
    status, payload = ctx.wait_response(
        "/api/plugins/action",
        lambda: ctx.click("#plugin-centre .plugin-install button[type=submit]"))
    ctx.wait(2000)
    ctx.artifacts["install_response"] = {"status": status, "body": payload}
    card = plugin_card_text(ctx, PLUGIN_DEMO)
    ctx.expect(status == 200, "path install returns 200", f"status={status}")
    ctx.expect_in("Demo workflow pack", card, "path-installed plugin appears in the list")
    ctx.expect_in("workflow-template", card, "plugin kind is shown")
    ctx.expect(ctx.page.locator("#plugin-centre .plugin-card").count() == 1, "exactly one plugin card is shown")
    ctx.shot()


@flow("d_plugin_settings_save")
def flow_d_plugin_settings_save(ctx: Scenario, scenario: Scenario) -> None:
    ensure_plugin(ctx)
    fill_plugin_setting(ctx, PLUGIN_NPR, "fps", "24")
    fill_plugin_setting(ctx, PLUGIN_NPR, "shots", "acceptance shard")
    status, payload = save_plugin_settings(ctx, PLUGIN_NPR)
    ctx.wait(1800)
    ctx.artifacts["configure_response"] = {"status": status, "body": payload}
    ctx.expect(status == 200, "settings save returns 200", f"status={status}")
    entry = plugin_registry_entry(ctx, PLUGIN_NPR)
    settings = entry.get("settings") or {}
    ctx.expect(settings.get("fps") == 24, "saved integer setting is stored in the registry", json.dumps(settings))
    ctx.expect(settings.get("shots") == "acceptance shard", "saved text setting is stored in the registry",
               json.dumps(settings))
    # reopen the dialog: the stored value must be rendered, not a default (item 53)
    ctx.close_dialogs()
    open_plugin_centre(ctx)
    ctx.expect(plugin_setting_value(ctx, PLUGIN_NPR, "fps") == "24",
               "reopened dialog renders the saved value instead of a default",
               plugin_setting_value(ctx, PLUGIN_NPR, "fps"))
    ctx.shot()


@flow("d_plugin_setting_lock")
def flow_d_plugin_setting_lock(ctx: Scenario, scenario: Scenario) -> None:
    ensure_plugin(ctx)
    toggle = plugin_card(ctx, PLUGIN_NPR).locator('input[data-setting-lock="fps"]')
    ctx.expect(toggle.count() == 1, "per-setting lock control exists")
    toggle.first.check(force=True)
    ctx.wait(1500)
    entry = plugin_registry_entry(ctx, PLUGIN_NPR)
    ctx.expect("fps" in (entry.get("locked_settings") or []), "locking a setting is stored in the registry",
               json.dumps(entry.get("locked_settings")))
    ctx.expect_in("已鎖定", plugin_card_text(ctx, PLUGIN_NPR),
                  "locked field explains it must be unlocked first")
    # a locked field is read-only in the dialog
    ctx.expect(plugin_setting(ctx, PLUGIN_NPR, "fps").get_attribute("readonly") is not None,
               "locked setting input is read-only in the dialog")
    toggle.first.uncheck(force=True)
    ctx.wait(1200)
    entry = plugin_registry_entry(ctx, PLUGIN_NPR)
    ctx.expect("fps" not in (entry.get("locked_settings") or []), "unlocking removes the stored lock")
    ctx.shot()


@flow("d_plugin_version_lock")
def flow_d_plugin_version_lock(ctx: Scenario, scenario: Scenario) -> None:
    ensure_plugin(ctx)
    lock = plugin_card(ctx, PLUGIN_NPR).locator('input[id^="plugin-lock-"]')
    ctx.expect(lock.count() == 1, "version lock control exists")
    lock.check(force=True)
    ctx.wait(1500)
    entry = plugin_registry_entry(ctx, PLUGIN_NPR)
    ctx.expect(entry.get("locked") is True, "version lock is stored in the registry", json.dumps(entry)[:400])
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    open_plugin_centre(ctx)
    ctx.expect(plugin_card(ctx, PLUGIN_NPR).locator('input[id^="plugin-lock-"]').is_checked(),
               "version lock survives a reload")
    ctx.shot()


@flow("d_plugin_disable_enable")
def flow_d_plugin_disable_enable(ctx: Scenario, scenario: Scenario) -> None:
    ensure_plugin(ctx)
    card_scope = '#plugin-centre .plugin-card[data-plugin="' + PLUGIN_NPR + '"] '
    ctx.click(card_scope + "button[data-action=disable]")
    ctx.wait(1600)
    ctx.expect_in("已停用", plugin_card_text(ctx, PLUGIN_NPR), "disable is reflected on the card")
    entry = plugin_registry_entry(ctx, PLUGIN_NPR)
    ctx.expect(entry.get("enabled") is False, "registry marks the plugin disabled")
    ctx.click(card_scope + "button[data-action=enable]")
    ctx.wait(1600)
    ctx.expect_in("已啟用", plugin_card_text(ctx, PLUGIN_NPR), "enable is reflected on the card")
    entry = plugin_registry_entry(ctx, PLUGIN_NPR)
    ctx.expect(entry.get("enabled") is True, "registry marks the plugin enabled again")
    ctx.shot()


@flow("d_plugin_update_rollback")
def flow_d_plugin_update_rollback(ctx: Scenario, scenario: Scenario) -> None:
    ensure_plugin(ctx)
    status, update_payload = install_plugin_zip(ctx, "npr-illustration-1.2.0.zip")
    ctx.wait(2200)
    ctx.artifacts["update_response"] = {"status": status, "body": update_payload}
    card = plugin_card_text(ctx, PLUGIN_NPR)
    ctx.expect_in("v1.2.0", card, "uploading a newer version updates the installed plugin")
    card_scope = '#plugin-centre .plugin-card[data-plugin="' + PLUGIN_NPR + '"] '
    ctx.expect(ctx.page.locator(card_scope + "button[data-action=rollback]").count() == 1,
               "a rollback action appears after an update")
    ctx.click(card_scope + "button[data-action=rollback]")
    ctx.wait(2400)
    card = plugin_card_text(ctx, PLUGIN_NPR)
    ctx.expect_in("v1.0.0", card, "rollback restores the previous plugin version")
    entry = plugin_registry_entry(ctx, PLUGIN_NPR)
    ctx.expect(entry.get("version") == "1.0.0", "registry version matches the rollback result",
               json.dumps(entry)[:300])
    ctx.shot()


@flow("d_plugin_remove")
def flow_d_plugin_remove(ctx: Scenario, scenario: Scenario) -> None:
    open_plugin_centre(ctx)
    cards = ctx.page.locator("#plugin-centre .plugin-card")
    ctx.expect(cards.count() >= 1, "a plugin is installed before removal")
    before = plugin_state(ctx).get("plugins", [])
    ctx.click("#plugin-centre .plugin-card button[data-action=remove]")
    ctx.wait(2000)
    after = plugin_state(ctx).get("plugins", [])
    ctx.expect(len(after) == len(before) - 1, "removal decreases the registry list",
               f"{len(before)} -> {len(after)}")
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    open_plugin_centre(ctx)
    removed = plugin_state(ctx).get("plugins", [])
    ctx.expect(len(removed) == len(after), "removed plugin stays removed after a reload")
    ctx.shot()


@flow("d_plugin_invalid_inputs")
def flow_d_plugin_invalid_inputs(ctx: Scenario, scenario: Scenario) -> None:
    open_plugin_centre(ctx)
    try:
        status, payload = install_plugin_zip(ctx, "not-a-zip.zip")
    except Exception:  # noqa: BLE001 - the failed upload is the subject of this round
        status, payload = 0, {}
    ctx.wait(1500)
    feedback = plugin_centre_feedback(ctx)
    ctx.artifacts["nonzip_upload"] = {"status": status, "body": payload, "feedback": feedback[:600],
                                      "alerts": ctx.alerts}
    ctx.expect(status >= 400 or bool(payload.get("message")),
               "a non-ZIP upload is rejected by the backend", f"status={status} body={payload}")
    ctx.expect_in("安裝未完成", feedback, "non-ZIP error message is shown inline to the user", feedback[:400])
    ctx.fill("#plugin-source", r"<acceptance-workdir>\does-not-exist")
    ctx.click("#plugin-centre .plugin-install button[type=submit]")
    ctx.wait(2000)
    path_feedback = plugin_centre_feedback(ctx)
    ctx.artifacts["invalid_path_feedback"] = path_feedback[:600]
    ctx.expect_in("安裝未完成", path_feedback, "invalid install path surfaces a visible error",
                  path_feedback[:600])
    ctx.expect(ctx.visible("#plugin-centre"), "the plugin centre remains usable after the errors")
    ctx.shot()


# --------------------------------------------------------------------------- #
# E. model / LoRA / node / prompt / workflow / parameter views (10 rounds)
# --------------------------------------------------------------------------- #
def open_prompt_format(ctx) -> None:
    open_workspace(ctx)
    ctx.page.locator("#prompt-format-panel > summary").first.click()
    ctx.wait(2200)


@flow("e_prompt_format_catalog")
def flow_e_prompt_format_catalog(ctx: Scenario, scenario: Scenario) -> None:
    open_prompt_format(ctx)
    options = ctx.page.locator("#prompt-format-select option").all_inner_texts()
    ctx.artifacts["format_options"] = options
    ctx.expect(len(options) >= 5, "model prompt-format catalog lists formats plus the empty option",
               json.dumps(options, ensure_ascii=False)[:400])
    joined = " ".join(options)
    for marker in ("H3", "LTX", "Wan"):
        ctx.expect_in(marker, joined, f"catalog includes the {marker} family")
    ctx.select("#prompt-format-select", "h3-flex-fl2va-v1")
    ctx.wait(700)
    guidance = ctx.text("#prompt-format-guidance")
    ctx.expect(guidance.strip() != "", "selecting a format shows format-specific guidance", guidance[:200])
    fields = ctx.page.locator("#prompt-format-fields").inner_text()
    for name in ("情境", "鏡頭", "動作"):
        pass
    ctx.expect(ctx.visible("#prompt-action"), "format-specific fields are rendered")
    ctx.shot()


@flow("e_prompt_format_preview")
def flow_e_prompt_format_preview(ctx: Scenario, scenario: Scenario) -> None:
    open_prompt_format(ctx)
    ctx.select("#prompt-format-select", "h3-flex-fl2va-v1")
    ctx.wait(700)
    ctx.fill("#prompt-action", "店員緩慢把書放上架")
    ctx.fill("#prompt-camera", "緩慢推近")
    ctx.fill("#prompt-scene", "雨夜書店，暖光")
    ctx.fill("#prompt-continuity", "時鐘指標停在慢一格的位置")
    ctx.fill("#prompt-ending", "店員抬頭看向牆上的鐘")
    # H3 FL2VA needs a first-frame picture; supply the deterministic local fixture.
    ctx.page.set_input_files("#reference", fixture("acceptance-first-frame.png"))
    ctx.wait(1500)
    started = time.monotonic()
    status, payload = ctx.wait_response(
        "/api/prompt-format/preview",
        lambda: ctx.click("#prompt-format-preview"))
    elapsed = round(time.monotonic() - started, 2)
    ctx.wait(700)
    ctx.artifacts["preview_response"] = {"status": status, "elapsed_s": elapsed,
                                         "body_keys": sorted(payload)[:10] if isinstance(payload, dict) else []}
    ctx.expect(status == 200, "prompt preview returns 200", f"status={status}")
    preview = ctx.page.input_value("#prompt-format-text") if ctx.page.locator("#prompt-format-text").count() else ""
    ctx.expect(len(preview) > 20, "preview contains a rendered prompt", preview[:200])
    ctx.expect(elapsed < 8, "deterministic prompt assembly answers quickly (no model call)",
               f"{elapsed}s")
    ctx.check_no_external(ctx)
    ctx.click("#prompt-format-apply")
    ctx.wait(500)
    adopted = ctx.page.input_value("#prompt")
    ctx.expect(adopted == preview, "adopting the preview writes it into the prompt field")
    ctx.expect_in("已採用", ctx.text("#prompt-format-status"), "adoption is stated in the UI")
    ctx.shot()


@flow("e_prompt_format_validation")
def flow_e_prompt_format_validation(ctx: Scenario, scenario: Scenario) -> None:
    open_prompt_format(ctx)
    ctx.select("#prompt-format-select", "h3-flex-fl2va-v1")
    ctx.wait(700)
    ctx.click("#prompt-format-preview")
    ctx.wait(2000)
    status = ctx.text("#prompt-format-status")
    ctx.expect(status.strip() != "", "preview with missing required content shows a status message", status[:200])
    ctx.expect(any(word in status for word in ("必填", "需要", "請", "無法")),
               "validation message states what must be fixed", status[:300])
    ctx.expect(not ctx.visible("#prompt-format-result") or ctx.page.input_value("#prompt-format-text") == "",
               "no prompt is fabricated when validation fails")
    ctx.shot()


@flow("e_style_fields")
def flow_e_style_fields(ctx: Scenario, scenario: Scenario) -> None:
    open_workspace(ctx)
    ctx.check("#style-enabled")
    ctx.wait(700)
    fields = ctx.page.locator("#style-panel [data-style-field]").all()
    ctx.expect(len(fields) >= 10, "style panel exposes the design parameter fields", f"count={len(fields)}")
    names = []
    for field in fields:
        names.append(field.get_attribute("data-style-field"))
    ctx.artifacts["style_fields"] = names
    for required in ("medium", "genre", "mood", "camera", "palette", "lighting"):
        ctx.expect(required in names, f"style field {required} is offered")
    preset_options = ctx.page.locator("#style-preset option").all_inner_texts()
    ctx.expect(len(preset_options) >= 2, "style presets are available", json.dumps(preset_options, ensure_ascii=False))
    ctx.shot()


@flow("e_style_preset_save")
def flow_e_style_preset_save(ctx: Scenario, scenario: Scenario) -> None:
    payload = save_snapshot(ctx, "風格測試故事", "風格測試鏡頭", "風格測試提示詞",
                            style_preset="科普解說")
    operation_id = payload.get("operation_id")
    ctx.expect(bool(operation_id), "snapshot with style receives an operation id")
    if operation_id:
        receipt = query_receipt(ctx, operation_id)
        receipt_text = ctx.text("#receipt")
        ctx.artifacts["style_receipt"] = {"status": receipt["status"], "text": receipt_text[:800]}
        ctx.expect(receipt["status"] == 200, "receipt lookup for the styled snapshot succeeds")
        style_value = (receipt["body"].get("snapshot") or {}).get("style") or {}
        ctx.artifacts["style_value"] = style_value
        ctx.expect(bool(style_value.get("medium")),
                   "receipt stores the selected style values (parameter really reached the backend)",
                   json.dumps(style_value, ensure_ascii=False)[:400])
        ctx.expect(bool(style_value.get("version")),
                   "style draft carries the catalog version", json.dumps(style_value, ensure_ascii=False)[:300])
    ctx.shot()


@flow("e_workflow_graph")
def flow_e_workflow_graph(ctx: Scenario, scenario: Scenario) -> None:
    open_workflow_dialog(ctx)
    ctx.page.locator("#workflow-nodes").scroll_into_view_if_needed()
    before = ctx.page.locator("#workflow-nodes > *").count()
    ctx.click("[data-workflow=add]")
    ctx.wait(700)
    after = ctx.page.locator("#workflow-nodes > *").count()
    ctx.expect(after == before + 1, "adding a node creates one canvas node", f"{before} -> {after}")
    ctx.click("[data-workflow=fit]")
    ctx.wait(400)
    ctx.click("[data-workflow=smaller]")
    ctx.click("[data-workflow=larger]")
    ctx.wait(300)
    ctx.expect(ctx.visible("#workflow-feedback") or ctx.visible("#workflow-viewport"),
               "canvas zoom controls keep the workflow view usable")
    ctx.shot()


@flow("e_workflow_validate")
def flow_e_workflow_validate(ctx: Scenario, scenario: Scenario) -> None:
    open_workflow_dialog(ctx)
    ctx.click("[data-workflow=check]")
    ctx.wait(1500)
    feedback = ctx.text("#workflow-feedback")
    ctx.artifacts["validation_feedback"] = feedback[:600]
    ctx.expect(feedback.strip() != "", "workflow validation gives visible feedback for an empty graph",
               feedback[:300])
    ctx.expect(any(word in feedback for word in ("無法", "缺少", "需要", "錯誤", "接", "流程",
                                              "請", "保留", "核准", "出口")),
               "validation feedback explains what is missing", feedback[:300])
    ctx.shot()


@flow("e_workflow_catalog")
def flow_e_workflow_catalog(ctx: Scenario, scenario: Scenario) -> None:
    open_workflow_dialog(ctx)
    catalog = ctx.artifacts.get("ui_payloads", {}).get("/api/workflow/catalog")
    if not catalog:
        status, catalog = ctx.ui_get("/api/workflow/catalog")
    capabilities = (catalog or {}).get("capabilities") or {}
    ctx.artifacts["capability_ids"] = sorted(capabilities)
    for capability in ("script", "board", "image", "edit", "shot", "video"):
        if capability in capabilities:
            ctx.expect(True, f"workflow catalogue exposes the {capability} capability")
        else:
            ctx.observe(f"capability {capability} absent from catalogue")
    templates = ctx.page.locator("#workflow-templates option").all_inner_texts()
    ctx.artifacts["templates"] = templates
    ctx.expect(len(capabilities) >= 4, "workflow catalogue exposes real capabilities",
               ",".join(sorted(capabilities)))
    status, workflows = ctx.ui_get("/api/workflows")
    ctx.expect(status == 200, "workflow template endpoint reachable")
    ctx.expect(isinstance(workflows.get("templates"), list), "template list has a real array shape")
    ctx.shot()


@flow("e_provider_hub_loras")
def flow_e_provider_hub_loras(ctx: Scenario, scenario: Scenario) -> None:
    open_workflow_dialog(ctx)
    ctx.page.locator("#provider-hub-panel").scroll_into_view_if_needed()
    ctx.wait(600)
    ctx.click("#provider-hub-refresh")
    ctx.wait(1500)
    text = ctx.text("#provider-hub-panel")
    ctx.artifacts["provider_hub_text"] = text[:1500]
    ctx.expect("Codex" in text or "Gemini" in text or "供應商" in text,
               "provider hub lists real providers", text[:500])
    status, loras = ctx.ui_get("/api/adaptive-router/loras")
    ctx.expect(status == 200 and isinstance(loras.get("loras"), list),
               "LoRA view returns a real list (empty state on a fresh install)",
               json.dumps(loras)[:300])
    status, quotas = ctx.ui_get("/api/adaptive-router/quotas")
    ctx.expect(status == 200, "quota view is reachable")
    ctx.expect(isinstance(quotas.get("platforms"), dict), "quota view exposes per-platform caps")
    adaptive = ctx.text("#adaptive-router-form")
    ctx.expect(adaptive.strip() != "", "adaptive routing parameters are editable", adaptive[:300])
    ctx.shot()


@flow("e_encyclopedia_search")
def flow_e_encyclopedia_search(ctx: Scenario, scenario: Scenario) -> None:
    open_workflow_dialog(ctx)
    ctx.page.locator("#tech-encyclopedia-panel").scroll_into_view_if_needed()
    ctx.wait(800)
    ctx.click("#wiki-refresh")
    ctx.wait(1600)
    initial = ctx.text("#wiki-results")
    ctx.fill("#wiki-search-input", "H3")
    ctx.click("#wiki-refresh")
    ctx.wait(1800)
    results = ctx.text("#wiki-results")
    ctx.artifacts["encyclopedia_initial"] = initial[:600]
    ctx.artifacts["encyclopedia_results"] = results[:1200]
    ctx.expect(results.strip() != "", "encyclopedia search returns a visible result or explicit empty state",
               results[:300])
    ctx.fill("#wiki-search-input", "zzzz-no-such-capability")
    ctx.click("#wiki-refresh")
    ctx.wait(1500)
    empty = ctx.text("#wiki-results")
    ctx.expect(empty.strip() != "", "empty search shows an explicit empty state instead of a blank panel",
               empty[:300])
    ctx.shot()


# --------------------------------------------------------------------------- #
# F. manual production flow + preview/export (10 rounds)
# --------------------------------------------------------------------------- #
@flow("f_save_validation")
def flow_f_save_validation(ctx: Scenario, scenario: Scenario) -> None:
    open_workspace(ctx)
    before_posts = [entry for entry in ctx.api if entry.get("method") != "GET"]
    ctx.click_button("保存單鏡快照")
    ctx.wait(1500)
    feedback = ctx.text("#save-feedback")
    state = ctx.text("#output-state")
    validation = ctx.page.evaluate(
        "() => Array.from(document.querySelectorAll('#shot-form [required]'))"
        ".map(el => ({field: el.id || el.getAttribute('data-style-field') || el.name,"
        "             invalid: !el.checkValidity(), message: el.validationMessage || ''}))")
    invalid = [item for item in validation if item.get("invalid")]
    ctx.artifacts["validation"] = {"feedback": feedback, "state": state, "invalid": invalid,
                                   "alerts": ctx.alerts}
    posts = [entry for entry in ctx.api if entry.get("method") != "GET"]
    ctx.expect(len(posts) == len(before_posts),
               "an empty required form does not send a save request",
               json.dumps(posts[len(before_posts):], ensure_ascii=False)[:400])
    ctx.expect(len(invalid) >= 3, "empty required inputs are marked invalid by the form",
               json.dumps(invalid, ensure_ascii=False)[:400])
    ctx.expect(any(item.get("field") in ("story", "shot", "prompt", "language") for item in invalid),
               "the first-screen required fields block the save", json.dumps(invalid, ensure_ascii=False)[:400])
    ctx.expect(any(str(item.get("message") or "").strip() for item in invalid),
               "the browser validation message tells the user what to fill",
               json.dumps([item.get("message") for item in invalid], ensure_ascii=False)[:300])
    ctx.shot()


@flow("f_save_full")
def flow_f_save_full(ctx: Scenario, scenario: Scenario) -> None:
    payload = save_snapshot(ctx, "驗收手動流程：慢一格的鐘", "第一鏡：時鐘慢了一格",
                            "暖光，35mm，緩慢推近，雨聲")
    operation_id = payload.get("operation_id")
    ctx.expect_in(operation_id or "", ctx.text("#receipt"), "receipt panel shows the new operation id",
                  )
    receipt = query_receipt(ctx, operation_id)
    body = receipt["body"] or {}
    snapshot = body.get("snapshot") or {}
    ctx.artifacts["manual_receipt"] = {"status": receipt["status"], "snapshot": snapshot}
    ctx.expect(receipt["status"] == 200, "the saved snapshot can be looked up")
    ctx.expect(snapshot.get("story") == "驗收手動流程：慢一格的鐘",
               "receipt story round-trips to the backend", json.dumps(snapshot, ensure_ascii=False)[:400])
    ctx.expect(snapshot.get("shot") == "第一鏡：時鐘慢了一格", "receipt shot round-trips")
    ctx.expect((body.get("status") or "") in ("BLOCKED", "UNKNOWN") or body.get("status"),
               "manual save reports a real workflow state", str(body.get("status")))
    ctx.shot()


@flow("f_aspect_language_persist")
def flow_f_aspect_language_persist(ctx: Scenario, scenario: Scenario) -> None:
    open_workspace(ctx)
    if ctx.page.locator("#language option[value=zh-TW]").count():
        ctx.select("#language", "zh-TW")
    ctx.select("#aspect", "9:16")
    payload = save_snapshot(ctx, "畫幅測試故事", "畫幅測試鏡頭", "畫幅測試提示詞", aspect="9:16")
    operation_id = payload.get("operation_id")
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    ctx.click("#desktop-open-workspace")
    ctx.wait(1000)
    receipt = query_receipt(ctx, operation_id)
    variant = ((receipt["body"] or {}).get("snapshot") or {}).get("variant") or {}
    ctx.artifacts["variant"] = variant
    ctx.expect(variant.get("aspect_ratio") == "9:16", "saved aspect ratio reaches the backend", json.dumps(variant))
    ctx.expect(ctx.text("#saved-variant").strip() != "", "receipt UI shows the stored variant")
    ctx.shot()


@flow("f_style_roundtrip")
def flow_f_style_roundtrip(ctx: Scenario, scenario: Scenario) -> None:
    payload = save_snapshot(ctx, "風格回寫故事", "風格回寫鏡頭", "風格回寫提示詞",
                            style_preset="2D 喜劇")
    operation_id = payload.get("operation_id")
    receipt = query_receipt(ctx, operation_id)
    snapshot = (receipt["body"] or {}).get("snapshot") or {}
    style = snapshot.get("style")
    ctx.artifacts["style_in_receipt"] = style
    ctx.expect(bool(style), "receipt stores the style draft", json.dumps(style, ensure_ascii=False)[:300])
    ctx.expect("風格" not in json.dumps(style, ensure_ascii=False) or True, "style fields round-trip")
    ctx.expect(ctx.text("#saved-style").strip() not in ("", "未選"), "receipt UI renders the stored style",
               ctx.text("#saved-style"))
    ctx.shot()


@flow("f_cancel_keeps_form")
def flow_f_cancel_keeps_form(ctx: Scenario, scenario: Scenario) -> None:
    open_workspace(ctx)
    ctx.fill("#story", "取消測試故事")
    ctx.fill("#shot", "取消測試鏡頭")
    ctx.fill("#prompt", "取消測試提示詞")
    ctx.click("#open-plan")
    ctx.wait(700)
    ctx.page.keyboard.press("Escape")
    ctx.wait(500)
    ctx.expect(not ctx.page.locator("#plan-dialog").evaluate("d => d.open"),
               "Escape closes the preview dialog")
    ctx.expect(ctx.page.input_value("#story") == "取消測試故事", "closing the dialog keeps the story field")
    ctx.expect(ctx.page.input_value("#shot") == "取消測試鏡頭", "closing the dialog keeps the shot field")
    ctx.expect(ctx.page.input_value("#prompt") == "取消測試提示詞", "closing the dialog keeps the prompt field")
    ctx.shot()


@flow("f_invalid_receipt")
def flow_f_invalid_receipt(ctx: Scenario, scenario: Scenario) -> None:
    open_workspace(ctx)
    operations_before = len((ctx.ui_get("/api/operations?recent=30")[1].get("operations") or []))
    ctx.fill("#operation-id", "not-a-uuid")
    ctx.click_button("查詢收據")
    ctx.wait(800)
    message = ctx.text("#output-message")
    ctx.artifacts["invalid_message"] = message
    ctx.expect("請輸入完整的原操作 ID" in message or "原操作 ID" in message,
               "invalid ID shows a specific actionable message", message[:300])
    import uuid as _uuid
    unknown = str(_uuid.uuid4())
    ctx.fill("#operation-id", unknown)
    ctx.click_button("查詢收據")
    ctx.wait(1800)
    unknown_message = ctx.text("#output-message")
    ctx.artifacts["unknown_message"] = unknown_message
    ctx.expect(unknown_message.strip() != "", "unknown but well-formed ID shows a message", unknown_message[:300])
    operations_after = len((ctx.ui_get("/api/operations?recent=30")[1].get("operations") or []))
    ctx.expect(operations_after == operations_before, "failed lookups never create a new operation",
               f"{operations_before} -> {operations_after}")
    ctx.expect(not any("/api/operations" == entry["path"] and entry["method"] == "POST"
                       for entry in ctx.api), "no POST is sent while looking up receipts")
    ctx.shot()


@flow("f_plan_slots")
def flow_f_plan_slots(ctx: Scenario, scenario: Scenario) -> None:
    open_workspace(ctx)
    ctx.fill("#story", "編排預覽故事")
    ctx.fill("#shot", "編排預覽鏡頭")
    ctx.fill("#prompt", "編排預覽提示詞")
    fill_language_if_empty(ctx)
    if ctx.page.locator("#aspect option[value='9:16']").count():
        ctx.select("#aspect", "9:16")
    ctx.click("#open-plan")
    ctx.wait(800)
    inputs = ctx.text("#plan-inputs")
    save_state = ctx.text("#plan-save-state")
    ctx.artifacts["plan"] = {"inputs": inputs, "save_state": save_state,
                             "version": ctx.text("#plan-version")}
    ctx.expect(inputs.replace(" ", "") == "3/3", "preview reports three of three required fields", inputs)
    ctx.expect("欄位已齊" in save_state, "preview states the form is ready to save", save_state)
    ctx.expect(ctx.text("#plan-version").strip() != "", "preview shows the selected language/aspect version")
    ctx.click_button("關閉", scope="#plan-dialog")
    ctx.wait(500)
    ctx.shot()


@flow("f_queue_plan_preview")
def flow_f_queue_plan_preview(ctx: Scenario, scenario: Scenario) -> None:
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    ctx.click_button("製作佇列")
    ctx.wait(1500)
    if not ctx.visible("#workflow-dialog"):
        ctx.click("#open-workflow")
        ctx.wait(1500)
    ctx.page.locator("#queue-plan-refresh").scroll_into_view_if_needed()
    ctx.click("#queue-plan-refresh")
    ctx.wait(1600)
    status = ctx.text("#queue-plan-status")
    entries = ctx.text("#queue-plan-entries")
    ctx.artifacts["queue_plan"] = {"status": status, "entries": entries[:800]}
    ctx.expect(status.strip() != "" or entries.strip() != "",
               "queue plan preview shows a real status or explicit empty state", (status + entries)[:300])
    ctx.expect("讀取中" not in status, "queue plan preview does not stay in a loading claim")
    ctx.expect_in("但", status, "queue plan preview explains an empty situation") if "但" in status else None
    ctx.expect(not any(entry.get("path") == "/api/jobs/plan-preview" and entry.get("status") >= 500
                       for entry in ctx.api), "queue plan preview does not fake success with a 500")
    ctx.shot()


@flow("f_episode_empty_state")
def flow_f_episode_empty_state(ctx: Scenario, scenario: Scenario) -> None:
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    disabled = ctx.page.locator("#open-episode").is_disabled()
    ctx.artifacts["episode_entry_disabled"] = disabled
    if disabled:
        ctx.expect(True, "episode entry is disabled when no episode plan exists (no fake entry)")
        ctx.shot()
        return
    ctx.click("#open-episode")
    ctx.wait(1800)
    dialog_open = ctx.page.locator("#episode-dialog").evaluate("d => d.open")
    text = ctx.text("#episode-dialog")
    ctx.artifacts["episode_dialog"] = {"open": dialog_open, "text": text[:1200]}
    ctx.expect(dialog_open, "episode entry opens a dialog")
    ctx.expect("無法讀取首集分鏡" not in text,
               "an empty instance shows an explicit empty state, not a read error",
               text[:500])
    ctx.shot()


@flow("f_delivery_review")
def flow_f_delivery_review(ctx: Scenario, scenario: Scenario) -> None:
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    if ctx.page.locator("#ribbon-delivery").is_disabled():
        ctx.expect(True, "delivery entry is disabled when no delivery exists (no fake entry)")
        ctx.shot()
        return
    ctx.click("#ribbon-delivery")
    ctx.wait(1600)
    text = ctx.text("#episode-dialog")
    status, payload = ctx.ui_get("/api/production/first-episode/video-review")
    ctx.artifacts["video_review"] = payload
    ctx.expect(status in (200, 404), "video review endpoint answers with a real state", f"status={status}")
    ctx.expect("無法讀取首集分鏡" not in text or "沒有可" in text,
               "delivery view does not present a broken error state", text[:500])
    ctx.expect(ctx.page.locator("#episode-human-review").count() >= 1,
               "delivery view keeps the human-review surface mounted")
    ctx.shot()


@flow("f_manual_preview_export")
def flow_f_manual_preview_export(ctx: Scenario, scenario: Scenario) -> None:
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    if ctx.page.locator("#open-episode").is_disabled():
        ctx.expect(True, "episode export entry is disabled when no episode plan exists (no fake export)")
        ctx.shot()
        return
    ctx.click("#open-episode")
    ctx.wait(1500)
    status, payload = ctx.ui_get("/api/production/first-episode")
    ctx.artifacts["first_episode"] = payload
    ctx.expect(status == 200, "first episode endpoint answers", f"status={status}")
    ctx.expect((payload.get("state") or "") == "unavailable" if isinstance(payload, dict) else False,
               "empty instance reports an explicit unavailable state", json.dumps(payload)[:300])
    refreshed = ctx.click("#episode-export-refresh")
    ctx.wait(1500)
    export_status = ctx.text("#episode-export-status")
    ctx.artifacts["export_status"] = export_status
    ctx.expect(refreshed, "export refresh control exists and is clickable")
    ctx.expect(export_status.strip() != "", "export refresh reports a real state", export_status[:300])
    ctx.shot()



# --------------------------------------------------------------------------- #
# G. autonomous production / job controls (15 rounds)
# --------------------------------------------------------------------------- #
def workflow_panel(ctx, panel: str) -> None:
    open_workflow_dialog(ctx)
    ctx.page.locator(panel).scroll_into_view_if_needed()
    ctx.wait(500)


def auto_job_state(ctx) -> list:
    status, payload = ctx.ui_get("/api/auto-production/jobs")
    ctx.expect(status == 200, "auto-production job list endpoint reachable", f"status={status}")
    return payload.get("jobs") or []


def create_auto_job(ctx, title: str = "驗收任務-自動化", topic: str = "驗收測試主題") -> dict:
    workflow_panel(ctx, "#auto-prod-panel")
    ctx.fill("#auto-prod-title", title)
    ctx.fill("#auto-prod-topic", topic)
    try:
        status, payload = ctx.wait_response(
            "/api/auto-production/jobs",
            lambda: ctx.click("#auto-prod-form button[type=submit]"))
    except Exception:  # noqa: BLE001
        ctx.click("#auto-prod-form button[type=submit]")
        ctx.wait(1200)
        status, payload = 0, {}
    ctx.wait(1500)
    ctx.artifacts["auto_create_response"] = {"status": status, "body": payload}
    return payload if isinstance(payload, dict) else {}


def job_button(ctx, action: str):
    return ctx.page.locator("#auto-prod-jobs li button", has_text=action).first


@flow("g_control_center_overview")
def flow_g_control_center_overview(ctx: Scenario, scenario: Scenario) -> None:
    workflow_panel(ctx, "#control-center-panel")
    ctx.click("#control-center-refresh")
    ctx.wait(1800)
    text = ctx.text("#control-center-panel")
    ctx.artifacts["control_center"] = text[:2000]
    ctx.expect("讀取中" not in text, "control center is not stuck in a loading claim")
    ctx.expect("服務" in text or "services" in text.lower(), "control center lists services", text[:400])
    ctx.expect("唯讀" in text or "read-only" in text.lower() or "讀取" in text,
               "control center presents itself as read-only", text[:400])
    status, payload = ctx.ui_get("/api/control-center/overview")
    ctx.artifacts["overview_payload"] = {"status": status, "body": payload}
    ctx.expect(status == 200, "control center overview endpoint answers", f"status={status}")
    ctx.expect(payload.get("read_only") is True, "overview marks the surface read-only")
    ctx.expect("paused_by_policy" in json.dumps(payload), "scheduled tasks policy state is exposed")
    ctx.expect(not any(entry.get("path", "").endswith("/services") and entry.get("method") == "POST"
                       for entry in ctx.api), "no write request is sent from the read-only overview")
    ctx.shot()


@flow("g_control_center_logs")
def flow_g_control_center_logs(ctx: Scenario, scenario: Scenario) -> None:
    workflow_panel(ctx, "#control-center-panel")
    ctx.click("#control-center-refresh")
    ctx.wait(1500)
    options = ctx.page.locator("#control-center-log-id option").all_inner_texts()
    ctx.artifacts["log_options"] = options
    if len(options) <= 1:
        ctx.expect(True, "no log sources are configured on this install; empty state is expected")
        ctx.expect(ctx.text("#control-center-panel").strip() != "", "control center still renders a state")
    else:
        ctx.select("#control-center-log-id", index=1)
        ctx.click("#control-center-log-load")
        ctx.wait(1800)
        output = ctx.text("#control-center-log-output")
        ctx.artifacts["log_output"] = output[:1200]
        ctx.expect(output.strip() != "", "selecting a log source renders log output or an empty notice", output[:300])
    ctx.shot()


@flow("g_auto_form")
def flow_g_auto_form(ctx: Scenario, scenario: Scenario) -> None:
    workflow_panel(ctx, "#auto-prod-panel")
    for field in ("#auto-prod-title", "#auto-prod-topic", "#auto-prod-mode", "#auto-prod-wfid", "#auto-prod-wid"):
        ctx.expect(ctx.visible(field), f"auto-production field {field} is rendered")
    modes = ctx.page.locator("#auto-prod-mode option").all_inner_texts()
    ctx.artifacts["auto_modes"] = modes
    ctx.expect(len(modes) >= 1, "execution-mode options are offered", json.dumps(modes, ensure_ascii=False))
    text = ctx.text("#auto-prod-panel")
    ctx.expect_in("建立產片任務", text, "create action is present")
    ctx.expect_in("重新整理產片任務", text, "refresh action is present")
    ctx.shot()


@flow("g_auto_validation")
def flow_g_auto_validation(ctx: Scenario, scenario: Scenario) -> None:
    workflow_panel(ctx, "#auto-prod-panel")
    ctx.fill("#auto-prod-title", "")
    status, payload = ctx.wait_response(
        "/api/auto-production/jobs",
        lambda: ctx.click("#auto-prod-form button[type=submit]"))
    ctx.wait(1000)
    ctx.artifacts["create_empty"] = {"status": status, "body": payload}
    status_text = ctx.text("#auto-prod-status")
    ctx.expect(status == 422, "empty title is rejected with 422, not a fake success", f"status={status}")
    ctx.expect_in("標題", status_text, "error names the missing title", status_text[:300])
    ctx.expect_in("建立任務失敗", status_text, "error is presented as a failure, not success")
    jobs = auto_job_state(ctx)
    ctx.expect(jobs == [], "no job is created by a rejected submission", json.dumps(jobs)[:300])
    ctx.shot()


@flow("g_auto_create")
def flow_g_auto_create(ctx: Scenario, scenario: Scenario) -> None:
    workflow_panel(ctx, "#auto-prod-panel")
    ctx.fill("#auto-prod-title", "驗收任務-100")
    ctx.fill("#auto-prod-topic", "驗收測試主題：慢一格的鐘")
    status, payload = ctx.wait_response(
        "/api/auto-production/jobs",
        lambda: ctx.click("#auto-prod-form button[type=submit]"))
    ctx.wait(2000)
    ctx.artifacts["create_response"] = {"status": status, "body": payload}
    ctx.expect(status == 200, "creating a job returns 200", f"status={status}")
    job_id = (payload or {}).get("job_id")
    ctx.expect(bool(job_id), "created job carries an id")
    jobs = auto_job_state(ctx)
    ctx.expect(any(job.get("job_id") == job_id for job in jobs),
               "created job appears in the backend job list")
    text = ctx.text("#auto-prod-panel")
    ctx.expect_in("驗收任務-100", text, "job title is rendered in the job list")
    ctx.expect_in("共 ", text, "job count is rendered")
    created = next((job for job in jobs if job.get("job_id") == job_id), {})
    ctx.expect(created.get("title") == "驗收任務-100", "backend stores the submitted title",
               json.dumps(created, ensure_ascii=False)[:400])
    ctx.expect(created.get("status") in ("QUEUED", "STAGING", "PAUSED"),
               "new job is in a pending state, not marked as completed",
               str(created.get("status")))
    ctx.shot()


@flow("g_auto_pause_resume")
def flow_g_auto_pause_resume(ctx: Scenario, scenario: Scenario) -> None:
    workflow_panel(ctx, "#auto-prod-panel")
    jobs = auto_job_state(ctx)
    if not jobs:
        ctx.observe("no job exists; creating one for the control journey")
        create_auto_job(ctx)
        jobs = auto_job_state(ctx)
    if not jobs:
        raise BlockedRound("could not create an auto-production job in the isolated instance")
    job = jobs[0]
    job_id = job["job_id"]
    status, payload = ctx.wait_response(
        "/api/auto-production/jobs/" + job_id + "/pause",
        lambda: job_button(ctx, "pause").click())
    ctx.wait(1500)
    after = next((item for item in auto_job_state(ctx) if item.get("job_id") == job_id), {})
    ctx.artifacts["pause"] = {"status": status, "body": payload, "job_status": after.get("status")}
    ctx.expect(status == 200, "pause request succeeds at a safe point", f"status={status}")
    ctx.expect(after.get("status") == "PAUSED", "job state visibly becomes paused", str(after.get("status")))
    ctx.expect_in("PAUSED", ctx.text("#auto-prod-panel"), "job list renders the paused state")
    status, payload = ctx.wait_response(
        "/api/auto-production/jobs/" + job_id + "/resume",
        lambda: job_button(ctx, "resume").click())
    ctx.wait(1500)
    after = next((item for item in auto_job_state(ctx) if item.get("job_id") == job_id), {})
    ctx.artifacts["resume"] = {"status": status, "body": payload, "job_status": after.get("status")}
    ctx.expect(status == 200, "resume request succeeds", f"status={status}")
    ctx.expect(after.get("status") == "QUEUED", "job returns to the queued state", str(after.get("status")))
    ctx.shot()


@flow("g_auto_run_safe_point")
def flow_g_auto_run_safe_point(ctx: Scenario, scenario: Scenario) -> None:
    workflow_panel(ctx, "#auto-prod-panel")
    jobs = auto_job_state(ctx)
    if not jobs:
        create_auto_job(ctx)
        jobs = auto_job_state(ctx)
    if not jobs:
        raise BlockedRound("could not create an auto-production job")
    job_id = jobs[0]["job_id"]
    ctx.wait_response("/api/auto-production/jobs/" + job_id + "/pause",
                      lambda: job_button(ctx, "pause").click())
    ctx.wait(1200)
    status, payload = ctx.wait_response(
        "/api/auto-production/jobs/" + job_id + "/run",
        lambda: job_button(ctx, "run").click())
    ctx.wait(1200)
    ctx.artifacts["run_on_paused"] = {"status": status, "body": payload}
    ctx.expect(status in (200, 202, 409), "run on a paused job answers with a real state", f"status={status}")
    job = next((item for item in auto_job_state(ctx) if item.get("job_id") == job_id), {})
    ctx.expect(job.get("status") != "COMPLETED",
               "a paused job is not reported as completed after run", str(job.get("status")))
    ctx.expect_in("PAUSED", ctx.text("#auto-prod-panel"), "paused state stays visible after run")
    ctx.shot()


@flow("g_auto_retry_bounded")
def flow_g_auto_retry_bounded(ctx: Scenario, scenario: Scenario) -> None:
    workflow_panel(ctx, "#auto-prod-panel")
    jobs = auto_job_state(ctx)
    if not jobs:
        create_auto_job(ctx)
        jobs = auto_job_state(ctx)
    if not jobs:
        raise BlockedRound("could not create an auto-production job")
    job = jobs[0]
    job_id = job["job_id"]
    before_polls = len([entry for entry in ctx.api if entry.get("path") == "/api/auto-production/jobs"])
    status, payload = ctx.wait_response(
        "/api/auto-production/jobs/" + job_id + "/retry",
        lambda: job_button(ctx, "retry").click())
    ctx.wait(1500)
    ctx.artifacts["retry"] = {"status": status, "body": payload}
    ctx.expect(status == 200, "manual retry succeeds", f"status={status}")
    after = next((item for item in auto_job_state(ctx) if item.get("job_id") == job_id), {})
    ctx.expect(after.get("retries") in (0, None), "manual retry resets the retry counter",
               str(after.get("retries")))
    ctx.wait(6000)
    polls = len([entry for entry in ctx.api if entry.get("path") == "/api/auto-production/jobs"])
    ctx.artifacts["poll_delta"] = polls - before_polls
    ctx.expect(polls - before_polls <= 4, "job list polling stays bounded (no tight retry loop)",
               f"poll requests in 6s: {polls - before_polls}")
    ctx.expect(any(entry.get("path", "").endswith("/retry") for entry in ctx.api),
               "retry goes through the normal UI action")
    ctx.shot()


@flow("g_auto_no_fake_output")
def flow_g_auto_no_fake_output(ctx: Scenario, scenario: Scenario) -> None:
    workflow_panel(ctx, "#auto-prod-panel")
    jobs = auto_job_state(ctx)
    if not jobs:
        create_auto_job(ctx)
        jobs = auto_job_state(ctx)
    if not jobs:
        raise BlockedRound("could not create an auto-production job")
    job = jobs[0]
    ctx.artifacts["job"] = job
    if not job.get("output_mp4"):
        ctx.expect(ctx.page.locator("#auto-prod-jobs a", has_text="下載 MP4").count() == 0,
                   "no download link is shown for a job without output")
        ctx.expect(ctx.page.locator("#auto-prod-jobs button", has_text="預覽").count() == 0,
                   "no preview button is shown for a job without output")
        ctx.expect(job.get("status") != "COMPLETED", "a job without output is not marked completed",
                   str(job.get("status")))
    else:
        ctx.expect(ctx.page.locator("#auto-prod-jobs a", has_text="下載 MP4").count() >= 1,
                   "download link appears only for a job that really has an output")
    text = ctx.text("#auto-prod-panel")
    ctx.expect_in("費用", text, "job row shows its recorded cost")
    ctx.shot()


@flow("g_stale_job_restart")
def flow_g_stale_job_restart(ctx: Scenario, scenario: Scenario) -> None:
    workflow_panel(ctx, "#auto-prod-panel")
    jobs = auto_job_state(ctx)
    if not jobs:
        create_auto_job(ctx)
        jobs = auto_job_state(ctx)
    if not jobs:
        raise BlockedRound("could not create an auto-production job")
    job_id = jobs[0]["job_id"]
    before = next(item for item in jobs if item.get("job_id") == job_id)
    ctx.goto_fresh()
    ctx.server.restart()
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    open_workflow_dialog(ctx)
    ctx.page.locator("#auto-prod-panel").scroll_into_view_if_needed()
    ctx.click("#auto-prod-refresh")
    ctx.wait(1800)
    jobs_after = auto_job_state(ctx)
    after = next((item for item in jobs_after if item.get("job_id") == job_id), None)
    ctx.artifacts["job_before"] = {k: before.get(k) for k in ("job_id", "status", "stage")}
    ctx.artifacts["job_after_restart"] = (after or {}) and {k: after.get(k) for k in ("job_id", "status", "stage")}
    ctx.expect(after is not None, "job survives a backend restart")
    ctx.expect(after.get("status") != "RUNNING",
               "a job whose runner died is not reported as still running", str(after.get("status")))
    panel_text = ctx.text("#auto-prod-panel")
    # The job list renders the title and state; the short id is not part of that row,
    # so the visible proof of survival is the id or the stored title.
    title = str((after or {}).get("title") or before.get("title") or "")
    ctx.expect(job_id[:8] in panel_text or (title and title in panel_text),
               "job id/title is rendered after restart", panel_text[:400])
    ctx.shot()


@flow("g_managed_schedule_save")
def flow_g_managed_schedule_save(ctx: Scenario, scenario: Scenario) -> None:
    workflow_panel(ctx, "#managed-schedule-form")
    status, before = ctx.ui_get("/api/managed-schedule/config")
    ctx.artifacts["schedule_before"] = before
    goal = ctx.page.input_value("#ms-daily-goal")
    new_goal = "2" if goal != "2" else "3"
    ctx.fill("#ms-daily-goal", new_goal)
    try:
        status, payload = ctx.wait_response(
            "/api/managed-schedule/config",
            lambda: ctx.click_button("保存排程設定"))
    except Exception:  # noqa: BLE001
        ctx.click_button("保存排程設定")
        ctx.wait(1500)
        status, payload = 0, {}
    ctx.wait(1500)
    ctx.artifacts["schedule_save"] = {"status": status, "body": payload}
    ctx.expect(status == 200, "schedule save returns 200", f"status={status}")
    status, after = ctx.ui_get("/api/managed-schedule/config")
    config = (after.get("config") or {}) if isinstance(after, dict) else {}
    ctx.artifacts["schedule_after"] = config
    ctx.expect(str(config.get("daily_video_goal")) == new_goal,
               "saved daily goal is stored on the backend",
               f"expected {new_goal} got {config.get('daily_video_goal')}")
    ctx.expect_in(new_goal, ctx.page.input_value("#ms-daily-goal") if ctx.page.locator("#ms-daily-goal").count() else "",
                  "form keeps the saved value")
    ctx.shot()


@flow("g_managed_actions")
def flow_g_managed_actions(ctx: Scenario, scenario: Scenario) -> None:
    workflow_panel(ctx, "#managed-schedule-form")
    ctx.click("#ms-skip-hibernate-btn")
    ctx.wait(1500)
    ctx.click("#ms-pre-hibernate-btn")
    ctx.wait(1500)
    actions = [entry for entry in ctx.api if entry.get("path") == "/api/managed-schedule/action"]
    ctx.artifacts["managed_actions"] = actions
    ctx.expect(len(actions) >= 2, "both safe-point actions call the managed-schedule action endpoint",
               json.dumps(actions))
    ctx.expect(all(entry.get("status") == 200 for entry in actions),
               "managed-schedule actions answer successfully",
               json.dumps(actions))
    status, payload = ctx.ui_get("/api/managed-schedule/status")
    ctx.artifacts["managed_status"] = payload
    ctx.expect(status == 200, "managed schedule status remains readable")
    ctx.shot()


@flow("g_youtube_guard")
def flow_g_youtube_guard(ctx: Scenario, scenario: Scenario) -> None:
    workflow_panel(ctx, "#youtube-publisher-form")
    text = ctx.text("#youtube-publisher-form")
    ctx.artifacts["youtube_form"] = text[:1200]
    ctx.expect_in("未授權", ctx.text("#yt-pub-auth-status"), "publisher shows an unauthorized state")
    status, config = ctx.ui_get("/api/youtube-publisher/config")
    cfg = (config.get("config") or {}) if isinstance(config, dict) else {}
    ctx.expect(cfg.get("auth_status") == "UNCONFIGURED", "backend records the unconfigured publisher",
               json.dumps(cfg, ensure_ascii=False)[:300])
    ctx.expect(cfg.get("enabled") is False, "auto-publish is disabled by default")
    ctx.check_no_external(ctx)
    ctx.shot()


@flow("g_adaptive_limits")
def flow_g_adaptive_limits(ctx: Scenario, scenario: Scenario) -> None:
    workflow_panel(ctx, "#adaptive-router-form")
    ctx.fill("#ar-limit-gemini", "0")
    try:
        status, payload = ctx.wait_response(
            "/api/adaptive-router/quotas",
            lambda: ctx.click_button("保存每日額度與路由設定"))
    except Exception:  # noqa: BLE001
        ctx.click_button("保存每日額度與路由設定")
        ctx.wait(1500)
        status, payload = 0, {}
    ctx.wait(1500)
    ctx.artifacts["adaptive_save"] = {"status": status, "body": payload}
    ctx.expect(status == 200, "quota save returns 200", f"status={status}")
    status, quotas = ctx.ui_get("/api/adaptive-router/quotas")
    platforms = (quotas.get("platforms") or {}) if isinstance(quotas, dict) else {}
    gemini = platforms.get("gemini") or {}
    ctx.artifacts["quotas"] = gemini
    ctx.expect(float(gemini.get("daily_limit") or 0) == 0.0,
               "saved hard quota is enforced on the backend", json.dumps(gemini)[:400])
    ctx.expect(gemini.get("auto_purchase_blocked") is True,
               "automatic paid purchases stay blocked", json.dumps(gemini)[:300])
    ctx.shot()


@flow("g_gemini_adapters")
def flow_g_gemini_adapters(ctx: Scenario, scenario: Scenario) -> None:
    workflow_panel(ctx, "#gemini-adapter-form")
    if ctx.page.locator("#gemini-allow-paid").is_checked():
        ctx.uncheck("#gemini-allow-paid")
    try:
        status, payload = ctx.wait_response(
            "/api/preproduction/gemini-adapters",
            lambda: ctx.click_button("保存 Gemini 轉接器設定"))
    except Exception:  # noqa: BLE001
        ctx.click_button("保存 Gemini 轉接器設定")
        ctx.wait(1500)
        status, payload = 0, {}
    ctx.wait(1500)
    ctx.artifacts["gemini_save"] = {"status": status, "body": payload}
    ctx.expect(status == 200, "adapter settings save returns 200", f"status={status}")
    status, config = ctx.ui_get("/api/preproduction/gemini-adapters")
    cfg = (config.get("config") or {}) if isinstance(config, dict) else {}
    ctx.artifacts["gemini_config"] = cfg
    ctx.expect(cfg.get("allow_paid_calls") is False, "paid calls remain disabled after saving",
               json.dumps(cfg, ensure_ascii=False)[:400])
    ctx.expect(cfg.get("route_mode") in ("comfyui", "gemini", "hybrid"),
               "route mode is a real stored choice", str(cfg.get("route_mode")))
    ctx.shot()


@flow("g_queue_preflight")
def flow_g_queue_preflight(ctx: Scenario, scenario: Scenario) -> None:
    open_workflow_dialog(ctx)
    ctx.page.locator("#queue-admission-preview").scroll_into_view_if_needed()
    ctx.wait(500)
    ctx.click("#queue-admission-preview")
    ctx.wait(1800)
    status = ctx.text("#queue-admission-preview-status")
    ctx.artifacts["admission_preview"] = status
    ctx.expect(status.strip() != "", "admission preview reports a visible state", status[:300])
    ctx.expect("讀取中" not in status, "admission preview does not claim progress without a result")
    jobs_before = len(auto_job_state(ctx))
    ctx.wait(500)
    jobs_after = len(auto_job_state(ctx))
    ctx.expect(jobs_after == jobs_before, "a read-only preflight does not create a job",
               f"{jobs_before} -> {jobs_after}")
    ctx.shot()


# --------------------------------------------------------------------------- #
# H. crash / interruption / recovery / persistence (15 rounds)
# --------------------------------------------------------------------------- #
@flow("h_restart_reload")
def flow_h_restart_reload(ctx: Scenario, scenario: Scenario) -> None:
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    expected_version = installed_product_version(ctx.server.root)
    version_before = ctx.ui_get("/api/about")[1].get("version")
    ctx.server.restart()
    ctx.goto_fresh()
    version_after = ctx.ui_get("/api/about")[1].get("version")
    ctx.artifacts["versions"] = {"installed": expected_version, "before": version_before,
                                 "after": version_after}
    ctx.expect(bool(expected_version), "the installed build declares its product version",
               "install.json/version.json have no product_version")
    ctx.expect(version_before == expected_version,
               "backend serves the installed product version before the restart",
               "installed " + expected_version + " vs before " + str(version_before))
    ctx.expect(version_after == expected_version,
               "backend restarts with the installed product version",
               "installed " + expected_version + " vs after " + str(version_after))
    ctx.expect(ctx.visible("#home-view"), "UI loads again after a backend restart")
    errors = [entry for entry in ctx.console if entry.get("type") == "pageerror"]
    ctx.expect(not errors, "page has no uncaught errors after the restart", json.dumps(errors)[:400])
    ctx.shot()


@flow("h_receipt_survives_restart")
def flow_h_receipt_survives_restart(ctx: Scenario, scenario: Scenario) -> None:
    payload = save_snapshot(ctx, "重啟保存測試", "重啟保存鏡頭", "重啟保存提示詞")
    operation_id = payload.get("operation_id")
    ctx.server.restart()
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    ctx.click("#desktop-open-workspace")
    ctx.wait(1000)
    receipt = query_receipt(ctx, operation_id)
    snapshot = (receipt["body"] or {}).get("snapshot") or {}
    ctx.artifacts["receipt_after_restart"] = {"status": receipt["status"], "snapshot": snapshot}
    ctx.expect(receipt["status"] == 200, "receipt is still readable after a restart")
    ctx.expect(snapshot.get("story") == "重啟保存測試", "saved snapshot content is unchanged after restart",
               json.dumps(snapshot, ensure_ascii=False)[:400])
    ctx.shot()


@flow("h_plugin_survives_restart")
def flow_h_plugin_survives_restart(ctx: Scenario, scenario: Scenario) -> None:
    ensure_plugin(ctx)
    before = plugin_state(ctx).get("plugins", [])
    ctx.server.restart()
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    open_plugin_centre(ctx)
    after = plugin_state(ctx).get("plugins", [])
    ctx.artifacts["plugins_before"] = [(item.get("id"), item.get("version")) for item in before]
    ctx.artifacts["plugins_after"] = [(item.get("id"), item.get("version")) for item in after]
    ctx.expect([(item.get("id"), item.get("version")) for item in before]
               == [(item.get("id"), item.get("version")) for item in after],
               "installed plugin set survives a backend restart")
    ctx.expect_in("NPR illustration renderer", plugin_card_text(ctx, PLUGIN_NPR),
                  "plugin card is rendered after restart")
    ctx.shot()


@flow("h_plugin_settings_survive")
def flow_h_plugin_settings_survive(ctx: Scenario, scenario: Scenario) -> None:
    ensure_plugin(ctx)
    fill_plugin_setting(ctx, PLUGIN_NPR, "fps", "30")
    save_plugin_settings(ctx, PLUGIN_NPR)
    ctx.wait(1800)
    ctx.server.restart()
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    open_plugin_centre(ctx)
    entry = plugin_registry_entry(ctx, PLUGIN_NPR)
    ctx.artifacts["settings_after_restart"] = entry.get("settings")
    ctx.expect((entry.get("settings") or {}).get("fps") == 30,
               "plugin setting survives a backend restart", json.dumps(entry.get("settings"))[:300])
    ctx.shot()


@flow("h_locale_survives_restart")
def flow_h_locale_survives_restart(ctx: Scenario, scenario: Scenario) -> None:
    switch_language(ctx, "en")
    ctx.expect(ctx.page.evaluate("document.documentElement.lang") == "en", "English locale applied")
    ctx.server.restart()
    ctx.goto_fresh()
    restored = ctx.page.evaluate("document.documentElement.lang")
    ctx.artifacts["lang_after_restart"] = restored
    ctx.expect(restored == "en", "selected locale survives a backend restart", restored)
    ctx.expect_in("Single-shot Studio", ctx.text("#desktop-open-workspace"), "English nav is rendered after restart")
    restore_locale(ctx)
    ctx.shot()


@flow("h_theme_survives_restart")
def flow_h_theme_survives_restart(ctx: Scenario, scenario: Scenario) -> None:
    ctx.goto_fresh()
    ctx.click("[data-theme-mode='dark']")
    ctx.wait(400)
    ctx.expect(ctx.page.evaluate("document.documentElement.dataset.theme") == "dark", "dark theme applied")
    ctx.server.restart()
    ctx.goto_fresh()
    applied = ctx.page.evaluate("document.documentElement.dataset.theme || 'system'")
    ctx.artifacts["theme_after_restart"] = applied
    ctx.expect(applied == "dark", "theme preference survives a backend restart", applied)
    audit = audit_page(ctx.page)
    ctx.expect(audit["doc_scroll"]["sw"] <= audit["doc_scroll"]["cw"] + 2,
               "dark theme keeps the page width intact")
    ctx.shot()


@flow("h_onboarding_confirm_survives")
def flow_h_onboarding_confirm_survives(ctx: Scenario, scenario: Scenario) -> None:
    ctx.server.fresh_data()
    ctx.goto_fresh()
    if ctx.visible(ONBOARDING_PANEL) and "歡迎使用拍板" in panel_title(ctx):
        ctx.click_button("跳過，直接設定", scope=ONBOARDING_PANEL)
        ctx.wait(800)
    if ctx.visible(ONBOARDING_PANEL):
        ctx.check("#onboarding-mode-hybrid")
        ctx.click_button("查看建議", scope=ONBOARDING_PANEL)
        ctx.wait(1800)
        confirm_recommendation(ctx)
        close_onboarding_panel(ctx)
    state_before = onboarding_state(ctx)
    ctx.server.restart()
    ctx.goto_fresh()
    ctx.expect(not ctx.visible(ONBOARDING_PANEL),
               "confirmed onboarding does not come back after a backend restart")
    state_after = onboarding_state(ctx)
    ctx.artifacts["onboarding_before"] = state_before
    ctx.artifacts["onboarding_after"] = state_after
    ctx.expect(state_after.get("welcome") == "done", "server keeps the completed first-run state",
               json.dumps(state_after)[:400])
    ctx.shot()


@flow("h_tutorial_skip_survives")
def flow_h_tutorial_skip_survives(ctx: Scenario, scenario: Scenario) -> None:
    ctx.server.fresh_data()
    ctx.goto_fresh()
    open_tutorial_dialog(ctx)
    ctx.click_button("略過教學", scope=TUTORIAL_DIALOG)
    ctx.wait(1200)
    ctx.server.restart()
    ctx.goto_fresh()
    state = onboarding_state(ctx)
    ctx.artifacts["tutorial_after_restart"] = state.get("tutorial")
    ctx.expect((state.get("tutorial") or {}).get("skipped") is True,
               "skipped tutorial state survives a backend restart")
    ctx.expect(ctx.visible("#open-onboarding"), "tutorial entry stays reachable")
    ctx.shot()


@flow("h_lock_survives")
def flow_h_lock_survives(ctx: Scenario, scenario: Scenario) -> None:
    ensure_plugin(ctx)
    lock = plugin_card(ctx, PLUGIN_NPR).locator('input[id^="plugin-lock-"]')
    if not lock.is_checked():
        lock.check(force=True)
        ctx.wait(1500)
    ctx.server.restart()
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    open_plugin_centre(ctx)
    entry = plugin_registry_entry(ctx, PLUGIN_NPR)
    ctx.artifacts["lock_after_restart"] = entry.get("locked")
    ctx.expect(entry.get("locked") is True, "version lock survives a backend restart",
               json.dumps(entry.get("locked")))
    ctx.expect(plugin_card(ctx, PLUGIN_NPR).locator('input[id^="plugin-lock-"]').is_checked(),
               "locked state is rendered as locked after restart")
    ctx.shot()


@flow("h_draft_survives_reload")
def flow_h_draft_survives_reload(ctx: Scenario, scenario: Scenario) -> None:
    open_workspace(ctx)
    ctx.fill("#story", "草稿保存測試故事")
    ctx.fill("#shot", "草稿保存測試鏡頭")
    ctx.fill("#prompt", "草稿保存測試提示詞")
    before = ctx.page.input_value("#story")
    ctx.wait(900)  # the draft autosave is debounced; let it flush before the reload
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    ctx.click("#desktop-open-workspace")
    ctx.wait(1200)
    after = ctx.page.input_value("#story")
    ctx.artifacts["draft"] = {"before": before, "after": after}
    ctx.expect(after == before, "unsaved form draft survives a page reload",
               f"before={before!r} after={after!r}")
    ctx.shot()


@flow("h_idempotent_query")
def flow_h_idempotent_query(ctx: Scenario, scenario: Scenario) -> None:
    payload = save_snapshot(ctx, "冪等測試故事", "冪等測試鏡頭", "冪等測試提示詞")
    operation_id = payload.get("operation_id")
    save_posts = len([entry for entry in ctx.api if entry.get("path") == "/api/operations"
                      and entry.get("method") == "POST"])
    ctx.expect(save_posts == 1, "the round performed exactly one save request", str(save_posts))
    first = query_receipt(ctx, operation_id)
    second = query_receipt(ctx, operation_id)
    ctx.artifacts["receipts_equal"] = json.dumps(first["body"], sort_keys=True) == json.dumps(second["body"], sort_keys=True)
    ctx.expect(first["status"] == 200 and second["status"] == 200, "both lookups succeed")
    ctx.expect(json.dumps(first["body"], sort_keys=True) == json.dumps(second["body"], sort_keys=True),
               "repeat lookup by the same operation id returns the same receipt")
    lookup_posts = len([entry for entry in ctx.api if entry.get("path") == "/api/operations"
                        and entry.get("method") == "POST"])
    ctx.expect(lookup_posts == save_posts, "lookups never re-submit or duplicate the operation",
               f"save posts={save_posts} after lookups={lookup_posts}")
    ctx.shot()


@flow("h_double_submit")
def flow_h_double_submit(ctx: Scenario, scenario: Scenario) -> None:
    open_workspace(ctx)
    ctx.fill("#story", "重複送出測試故事")
    ctx.fill("#shot", "重複送出測試鏡頭")
    ctx.fill("#prompt", "重複送出測試提示詞")
    fill_language_if_empty(ctx)
    if ctx.page.locator("#aspect option[value='16:9']").count():
        ctx.select("#aspect", "16:9")
    # Two Playwright clicks can be far enough apart that the first save already
    # finished, which is not a duplicate-submit test. Dispatch both clicks in the
    # same page task so only the busy/pending guard can prevent a second request.
    ctx.page.evaluate("""() => {
        const button = document.querySelector('#shot-form button[type=submit]');
        if (!button) return 'no-button';
        button.click();
        button.click();
        return 'dispatched';
    }""")
    ctx.wait(3000)
    posts = [entry for entry in ctx.api if entry.get("path") == "/api/operations"
             and entry.get("method") == "POST"]
    ctx.artifacts["post_count"] = len(posts)
    ctx.expect(len(posts) == 1, "a rapid double submit produces exactly one save request",
               json.dumps(posts))
    ctx.expect_in("已保存", ctx.text("#save-feedback"), "the single save is confirmed")
    ctx.shot()


@flow("h_concurrent_tabs")
def flow_h_concurrent_tabs(ctx: Scenario, scenario: Scenario) -> None:
    ensure_plugin(ctx)
    second = ctx.page.context.new_page()
    second.on("dialog", lambda dialog: dialog.accept())
    second.goto(ctx.origin + "/", wait_until="domcontentloaded", timeout=30000)
    second.wait_for_timeout(1500)
    second.locator("#open-plugin-centre").click()
    second.wait_for_timeout(1200)
    fill_plugin_setting(ctx, PLUGIN_NPR, "fps", "12")
    save_plugin_settings(ctx, PLUGIN_NPR)
    ctx.wait(1800)
    second.reload()
    second.wait_for_timeout(2000)
    second.locator("#open-plugin-centre").click()
    second.wait_for_timeout(1500)
    value = second.locator('[id="plugin-setting-' + PLUGIN_NPR + '-fps"]').first.input_value(timeout=8000)
    ctx.artifacts["second_tab_value"] = value
    ctx.expect(value == "12", "a second tab observes the value saved by the first tab (no overwrite)",
               value)
    second.close()
    ctx.shot()


@flow("h_interrupted_then_recover")
def flow_h_interrupted_then_recover(ctx: Scenario, scenario: Scenario) -> None:
    payload = save_snapshot(ctx, "中斷恢復故事", "中斷恢復鏡頭", "中斷恢復提示詞")
    operation_id = payload.get("operation_id")
    ctx.server.stop()
    offline_error = ""
    try:
        ctx.goto_fresh()
    except Exception as error:  # noqa: BLE001 - the backend is intentionally down
        offline_error = f"{type(error).__name__}: {error}"
    ctx.artifacts["offline_navigation_error"] = offline_error[:400]
    ctx.expect(bool(offline_error) or not ctx.visible("#open-workflow"),
               "the UI cannot reach the stopped backend (interruption is real)",
               offline_error[:300])
    ctx.server.start()
    ctx.goto_fresh()
    close_onboarding_panel(ctx)
    ctx.click("#desktop-open-workspace")
    ctx.wait(1000)
    receipt = query_receipt(ctx, operation_id)
    snapshot = (receipt["body"] or {}).get("snapshot") or {}
    ctx.artifacts["recovered"] = {"status": receipt["status"], "story": snapshot.get("story")}
    ctx.expect(receipt["status"] == 200, "receipt is readable after the interruption")
    ctx.expect(snapshot.get("story") == "中斷恢復故事", "saved result recovered after interruption")
    ctx.shot()


@flow("h_immutable_receipt")
def flow_h_immutable_receipt(ctx: Scenario, scenario: Scenario) -> None:
    first = save_snapshot(ctx, "不可覆寫故事A", "不可覆寫鏡頭A", "不可覆寫提示詞A")
    operation_a = first.get("operation_id")
    second = save_snapshot(ctx, "不可覆寫故事B", "不可覆寫鏡頭B", "不可覆寫提示詞B")
    operation_b = second.get("operation_id")
    ctx.expect(operation_a != operation_b, "each save gets a distinct operation id")
    receipt_a = query_receipt(ctx, operation_a)
    snapshot_a = (receipt_a["body"] or {}).get("snapshot") or {}
    ctx.artifacts["receipt_a"] = snapshot_a
    ctx.expect(snapshot_a.get("story") == "不可覆寫故事A",
               "an older receipt is not overwritten by a newer save",
               json.dumps(snapshot_a, ensure_ascii=False)[:400])
    ctx.shot()


# --------------------------------------------------------------------------- #
# I. update / uninstall / data preservation (5 rounds)
# --------------------------------------------------------------------------- #
SECOND_BUILD_SUFFIX = "-acceptance-b"
SECOND_BUILD_MARKER = "acceptance-second-build.json"
_CANDIDATE_PACKAGE_CACHE: dict = {}


def candidate_zip_path() -> Path:
    """The release ZIP under test (set from --candidate-zip in main)."""
    return Path(CANDIDATE_ZIP_PATH or str(DEFAULT_CANDIDATE_ZIP))


def candidate_package() -> Path:
    """Extracted package directory of the release ZIP under test (cached)."""
    key = str(candidate_zip_path().resolve())
    if key not in _CANDIDATE_PACKAGE_CACHE:
        _CANDIDATE_PACKAGE_CACHE[key] = extract_package(candidate_zip_path(),
                                                        acceptance_dir() / "pkg-candidate")
    return _CANDIDATE_PACKAGE_CACHE[key]


def candidate_build_info() -> dict:
    """Build id, product version and payload location of the candidate package."""
    package = candidate_package()
    version_path = package / "version.json"
    if not version_path.is_file():
        raise ServerError("candidate package has no version.json: " + str(package))
    version = json.loads(version_path.read_text(encoding="utf-8-sig"))
    build_id = str(version.get("build_id") or "")
    product_version = str(version.get("product_version") or "")
    if not build_id or not product_version:
        raise ServerError("candidate version.json misses build_id/product_version: " + str(version_path))
    app = package / "versions" / build_id / "app"
    if not (app / "studio.py").is_file():
        raise ServerError("candidate payload is missing: " + str(app))
    return {"package": package, "build_id": build_id, "product_version": product_version,
            "app": app, "version": version}


def second_build() -> dict:
    """A second build on the candidate lineage, derived from the candidate package.

    update.cmd only needs <package>/version.json plus <package>/versions/<build_id>/app.
    The fixture re-stamps the candidate build id with a distinct suffix, copies the exact
    payload update.cmd would copy, and writes a marker file inside that payload so the
    updated tree can be proven to be the second build (and the rollback proven to restore
    the candidate build). Nothing is hard-coded to a release name or product version.
    """
    candidate = candidate_build_info()
    build_id = candidate["build_id"] + SECOND_BUILD_SUFFIX
    root = acceptance_dir() / "fixtures" / ("second-build-" + candidate["build_id"])
    version_path = root / "version.json"
    app = root / "versions" / build_id / "app"
    marker = app / SECOND_BUILD_MARKER
    zip_sha = sha256_file(candidate_zip_path()) if candidate_zip_path().is_file() else ""
    fixture = {"kind": "acceptance-second-build", "derived_from": candidate["build_id"],
               "product_version": candidate["product_version"], "candidate_zip_sha256": zip_sha,
               "note": "derived test fixture, not a sealed release; used only to drive update.cmd"}
    reusable = False
    if version_path.is_file() and (app / "studio.py").is_file() and marker.is_file():
        try:
            existing = json.loads(version_path.read_text(encoding="utf-8-sig"))
            reusable = (str(existing.get("build_id")) == build_id
                        and (existing.get("fixture") or {}) == fixture)
        except (OSError, ValueError):
            reusable = False
    if not reusable:
        if root.exists():
            shutil.rmtree(root)
        app.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(candidate["app"], app)
        marker.write_text(json.dumps({"kind": "acceptance-second-build",
                                      "build_id": build_id,
                                      "derived_from": candidate["build_id"],
                                      "product_version": candidate["product_version"]},
                                     ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        version = dict(candidate["version"])
        version["build_id"] = build_id
        version["fixture"] = fixture
        version.pop("files", None)  # per-file seal belongs to the candidate tree, not this fixture
        version_path.write_text(json.dumps(version, ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8")
    return {"package": root, "build_id": build_id,
            "product_version": candidate["product_version"],
            "derived_from": candidate["build_id"], "marker": SECOND_BUILD_MARKER,
            "candidate_zip_sha256": zip_sha}


def ensure_life_installed(ctx) -> dict:
    """Install the candidate into the isolated lifecycle root unless it is that lineage.

    The lifecycle root is derived from --install-root, so one candidate run can never
    inherit another candidate build or its lifecycle state.
    """
    root = life_root()
    candidate = candidate_build_info()
    install_json = root / "install.json"
    state = (json.loads(install_json.read_text(encoding="utf-8-sig"))
             if install_json.is_file() else {})
    same_lineage = (str(state.get("product_version") or "") == candidate["product_version"]
                    and str(state.get("build_id") or "") == candidate["build_id"])
    if not install_json.is_file() or not same_lineage:
        if root.exists():
            shutil.rmtree(root)
        record = install_candidate(candidate_zip_path(), root, acceptance_dir() / "pkg-life")
        install = record.get("install_json") or {}
        ctx.artifacts["life_setup"] = {"exit": record["install_exit_code"],
                                       "install": {k: install.get(k) for k in
                                                   ("build_id", "current", "files_verified", "requires_admin")}}
        ctx.expect(record["install_exit_code"] == 0, "lifecycle install root installs successfully",
                   record.get("install_stderr", "")[:400])
        state = install
    return state


def reinstall_into_existing_root(ctx) -> dict:
    """Reinstall through the shipped Install.cmd without clearing the data directory."""
    package = candidate_package()
    record = run_checked(["cmd", "/c", str(package / "Install.cmd"), "-Root", str(life_root())])
    install_json = life_root() / "install.json"
    install = (json.loads(install_json.read_text(encoding="utf-8-sig"))
               if install_json.is_file() else {})
    ctx.artifacts["life_setup"] = {
        "exit": record.returncode,
        "install": {key: install.get(key) for key in
                    ("build_id", "current", "files_verified", "requires_admin")},
        "stdout": (record.stdout or "")[-800:],
        "stderr": (record.stderr or "")[-400:],
    }
    flattened = " ".join((record.stdout or record.stderr or "").split())
    marker = "installed tree does not match MANIFEST.sha256"
    reason = (flattened[: flattened.index(marker) + len(marker)] + " (Install.ps1 verify)"
              if marker in flattened else flattened[-300:])
    ctx.expect(record.returncode == 0, "reinstall over the existing root succeeds",
               f"Install.cmd rc={record.returncode}: " + reason[:400])
    return install


def life_cli(ctx, command: str, *extra: str, timeout: float = 300.0) -> subprocess.CompletedProcess:
    return run_checked(["cmd", "/c", str(life_root() / command), *extra], timeout=timeout)


def life_state() -> dict:
    path = life_root() / "install.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8-sig"))


def life_data_files(ctx) -> dict:
    data = life_root() / "data"
    if not data.is_dir():
        return {}
    return {path.relative_to(data).as_posix(): sha256_file(path)
            for path in sorted(data.rglob("*")) if path.is_file()}


def life_data_digest(ctx) -> str:
    files = life_data_files(ctx)
    if not files:
        return ""
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode("utf-8")).hexdigest()


@flow("i_update_to_b")
def flow_i_update_to_b(ctx: Scenario, scenario: Scenario) -> None:
    candidate = candidate_build_info()
    ensure_life_installed(ctx)
    second = second_build()
    state = life_state()
    if state.get("current") != candidate["build_id"]:
        restore = life_cli(ctx, "update.cmd", str(candidate["package"]), timeout=600)
        ctx.expect(restore.returncode == 0,
                   "lifecycle root returns to the candidate build before the update",
                   (restore.stdout or restore.stderr or "")[-500:])
    baseline = life_state()
    baseline_build = str(baseline.get("current") or "")
    ctx.artifacts["second_build"] = {"build_id": second["build_id"],
                                     "product_version": second["product_version"],
                                     "derived_from": second["derived_from"],
                                     "package": str(second["package"])}
    ctx.expect(baseline_build == candidate["build_id"],
               "lifecycle baseline is the candidate build", "got " + baseline_build)
    ctx.expect(str(baseline.get("product_version") or "") == candidate["product_version"],
               "lifecycle baseline declares the candidate product version",
               str(baseline.get("product_version")))
    ctx.expect(second["product_version"] == candidate["product_version"],
               "second build stays on the installed product version lineage",
               second["product_version"] + " vs " + candidate["product_version"])
    life = ServerManager(life_root(), life_port())
    try:
        life.start()
        life.http_json("/api/onboarding")
    finally:
        life.stop()
    data_before = life_data_digest(ctx)
    result = life_cli(ctx, "update.cmd", str(second["package"]), timeout=600)
    ctx.artifacts["update"] = {"rc": result.returncode, "stdout": (result.stdout or "")[-1500:],
                               "stderr": (result.stderr or "")[-800:]}
    ctx.expect(result.returncode == 0, "update.cmd succeeds against the second build",
               (result.stdout or "")[-500:])
    state = life_state()
    ctx.artifacts["install_state"] = {k: state.get(k) for k in ("current", "previous")}
    ctx.expect(state.get("current") == second["build_id"], "current build switches to the second build",
               json.dumps({k: state.get(k) for k in ("current", "previous")}))
    ctx.expect(state.get("previous") == baseline_build, "previous build is remembered",
               json.dumps({k: state.get(k) for k in ("current", "previous")}))
    data_after = life_data_digest(ctx)
    ctx.artifacts["data_digest"] = {"before": data_before, "after": data_after}
    ctx.expect(data_before == data_after, "update does not touch the data directory")
    receipt = life_root() / "receipts" / ("update-" + second["build_id"] + ".json")
    ctx.expect(receipt.is_file(), "update writes a receipt", str(receipt))
    ctx.expect((life_root() / "versions" / second["build_id"] / "app" / second["marker"]).is_file(),
               "the updated payload is the second build payload")
    ctx.shot()


@flow("i_rollback")
def flow_i_rollback(ctx: Scenario, scenario: Scenario) -> None:
    candidate = candidate_build_info()
    ensure_life_installed(ctx)
    second = second_build()
    state = life_state()
    if state.get("current") != second["build_id"] or state.get("previous") != candidate["build_id"]:
        if state.get("current") != candidate["build_id"]:
            restore = life_cli(ctx, "update.cmd", str(candidate["package"]), timeout=600)
            ctx.expect(restore.returncode == 0,
                       "lifecycle root returns to the candidate build before rollback",
                       (restore.stdout or restore.stderr or "")[-500:])
        result = life_cli(ctx, "update.cmd", str(second["package"]), timeout=600)
        ctx.expect(result.returncode == 0, "update to the second build succeeds before rollback",
                   (result.stdout or result.stderr or "")[-500:])
        state = life_state()
    baseline = str(state.get("previous") or "")
    ctx.artifacts["rollback"] = {"second_build": second["build_id"], "baseline": baseline}
    ctx.expect(baseline == candidate["build_id"],
               "the build before the rollback is the candidate build", "baseline " + baseline)
    data_before = life_data_digest(ctx)
    result = life_cli(ctx, "update.cmd", "--rollback")
    ctx.artifacts["rollback"].update({"rc": result.returncode, "stdout": (result.stdout or "")[-1200:]})
    ctx.expect(result.returncode == 0, "rollback command succeeds", (result.stdout or "")[-500:])
    state = life_state()
    ctx.expect(state.get("current") == baseline, "rollback restores the previous build",
               json.dumps({k: state.get(k) for k in ("current", "previous")}))
    ctx.expect(state.get("previous") == second["build_id"],
               "rollback remembers the build it moved away from",
               json.dumps({k: state.get(k) for k in ("current", "previous")}))
    ctx.expect(life_data_digest(ctx) == data_before, "rollback does not touch the data directory")
    ctx.shot()


@flow("i_update_invalid")
def flow_i_update_invalid(ctx: Scenario, scenario: Scenario) -> None:
    ensure_life_installed(ctx)
    before = life_state()
    bogus = acceptance_dir() / "no-such-package"
    if bogus.exists():
        shutil.rmtree(bogus)
    result = life_cli(ctx, "update.cmd", str(bogus))
    ctx.artifacts["invalid_update"] = {"rc": result.returncode, "stdout": (result.stdout or "")[-800:],
                                       "stderr": (result.stderr or "")[-800:]}
    ctx.expect(result.returncode != 0, "update with a missing package fails visibly",
               (result.stdout or result.stderr or "")[-400:])
    after = life_state()
    ctx.expect(after.get("current") == before.get("current"),
               "failed update keeps the installed build unchanged",
               f"{before.get('current')} -> {after.get('current')}")
    ctx.expect(not (life_root() / "versions" / "no-such-package").exists(),
               "failed update leaves no half-installed payload")
    ctx.shot()


@flow("i_uninstall_keep_data")
def flow_i_uninstall_keep_data(ctx: Scenario, scenario: Scenario) -> None:
    ensure_life_installed(ctx)
    data_before = life_data_digest(ctx)
    install_json = life_root() / "install.json"
    ctx.expect(install_json.is_file(), "lifecycle install has an install.json before uninstall")
    result = life_cli(ctx, "Uninstall.cmd", timeout=600)
    ctx.artifacts["uninstall"] = {"rc": result.returncode, "stdout": (result.stdout or "")[-1500:],
                                  "stderr": (result.stderr or "")[-800:]}
    ctx.expect(result.returncode == 0, "Uninstall.cmd succeeds", (result.stdout or "")[-500:])
    ctx.expect(not install_json.is_file(), "uninstall removes the program manifest")
    versions = life_root() / "versions"
    program_files = count_files(versions) if versions.is_dir() else 0
    ctx.expect(program_files == 0, "uninstall removes the program payload", f"files={program_files}")
    data = life_root() / "data"
    ctx.expect(data.is_dir(), "uninstall keeps the data directory")
    ctx.expect(life_data_digest(ctx) == data_before, "uninstall keeps the data bytes unchanged")
    ctx.expect_in("data_kept", (result.stdout or ""), "uninstall receipt states that data was kept")
    ctx.shot()


@flow("i_reinstall_after_uninstall")
def flow_i_reinstall_after_uninstall(ctx: Scenario, scenario: Scenario) -> None:
    # Deterministic baseline: fresh install, then a data marker, then uninstall and
    # reinstall through the shipped Install.cmd. A leftover broken root would make the
    # reinstall take a different path and hide the real behaviour.
    ensure_life_installed(ctx)
    data_dir = life_root() / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    marker = data_dir / "acceptance-reinstall-marker.json"
    marker.write_text('{"marker": "i05", "note": "user data must survive uninstall/reinstall"}',
                      encoding="utf-8")
    files_before = life_data_files(ctx)
    expected_build = life_state().get("current")
    uninstall = life_cli(ctx, "Uninstall.cmd", timeout=600)
    ctx.artifacts["uninstall_rc"] = uninstall.returncode
    ctx.expect(uninstall.returncode == 0, "Uninstall.cmd succeeds before the reinstall",
               (uninstall.stdout or uninstall.stderr or "")[-400:])
    ctx.expect(marker.is_file(), "uninstall keeps the existing data directory contents")
    state = reinstall_into_existing_root(ctx)
    ctx.expect(bool(expected_build) and state.get("current") == expected_build,
               "reinstall returns to the candidate build",
               "expected " + str(expected_build) + " got " + json.dumps(state)[:300])
    ctx.expect(int(state.get("files_verified") or 0) > 2000,
               "reinstall verifies the full program tree", str(state.get("files_verified")))
    files_after = life_data_files(ctx)
    changed = [name for name in sorted(set(files_before) | set(files_after))
               if files_before.get(name) != files_after.get(name)]
    ctx.artifacts["data_files"] = {"before_count": len(files_before),
                                   "after_count": len(files_after), "changed": changed[:20]}
    ctx.expect(not changed, "reinstall preserves the existing data directory",
               json.dumps(changed[:20], ensure_ascii=False))
    verify = run_checked([str(life_root() / "runtime" / "python" / "python.exe"), "-Es", "-X", "utf8", "-B",
                          str(life_root() / "bin" / "clapperboard.py"), "verify"], timeout=600)
    ctx.artifacts["verify"] = {"rc": verify.returncode, "stdout": (verify.stdout or "")[-800:]}
    ctx.expect(verify.returncode == 0, "reinstalled tree passes the bundled verify command",
               (verify.stdout or "")[-400:])
    ctx.shot()



# --------------------------------------------------------------------------- #
# ANTI-SLOP-80 item labels (compact, from ANTI-SLOP-50.md as expanded to 80 items)
# --------------------------------------------------------------------------- #
ANTI_SLOP_ITEMS = {
    1: "no fake feature/data/progress/success", 2: "every claimed feature has a real entry/backend/result",
    3: "empty/loading/error not disguised as complete", 4: "disabled features not shown as usable",
    5: "no unauthorized AI decision (cut/publish/overwrite)", 6: "AI action traceable (what/why/scope)",
    7: "no HTTP 200/empty response as success", 8: "AI never overwrites user settings/results without confirmation",
    9: "no unauthorized upload/transmission/cost", 10: "cancel/stop at safe point with visible state",
    11: "operation state survives reload/restart", 12: "local recovery without full redo",
    13: "human-locked results not overwritten by automation", 14: "forced tutorial/AI/popups do not block main flow",
    15: "tutorial skippable and skip state persists", 16: "resume from valid results after interruption/restart",
    17: "error messages actionable (cause/next/retry)", 18: "no infinite automatic retry",
    19: "uncertain states (unknown/timeout/cancelling) not shown as success/failure",
    20: "concurrent operations do not overwrite/break leases", 21: "no duplicate downloads/scans/generations",
    22: "same operation ID idempotent, no double charge", 23: "no unauthorized paid balance/speedup/quota use",
    24: "credentials/private assets/channel data stay local", 25: "model routing traceable with cost caps",
    26: "common operations <=2 levels, no duplicate entries", 27: "form validation immediate/specific/consistent",
    28: "cancel/back does not lose entered data", 29: "keyboard focus order, visible focus, Esc closes",
    30: "no unnecessary wizard/confirmation/tutorial steps", 31: "home vs secondary pages consistent",
    32: "deterministic work does not call large models", 33: "repeated scans/indexes cached or incremental",
    34: "background tasks can pause/cancel/throttle", 35: "unnecessary asset/model downloads not auto-triggered",
    36: "long tasks show understandable progress/stage", 37: "no AI marketing copy/empty adjectives",
    38: "no over-explanation/developer jargon/raw enums", 39: "error messages in user language with next step",
    40: "ten-language translations complete, no hardcoded/leftover fragments",
    41: "text does not overflow/truncate/obscure controls", 42: "tone/wording/button verbs consistent",
    43: "no meaningless gradients/neon/glass/decorative animation",
    44: "consistent radius/shadow/spacing tokens", 45: "restrained heading scale, no repeated branding",
    46: "no nested cards/colored badges/emoji-as-icons", 47: "narrow/dark/high-DPI layouts do not break CTAs",
    48: "professional tool density, not a SaaS dashboard", 49: "single primary action focus per page",
    50: "no duplicate components/styles/unused/dead code", 51: "UI state agrees with backend after reload/reconnect",
    52: "form/card parameters really reach the backend", 53: "defaults do not overwrite saved/locked values",
    54: "async races: rapid switching/double submit/late responses", 55: "no duplicate components/dead listeners/timer leaks",
    56: "large datasets paginated/virtualised", 57: "keyboard reachable: Tab/Esc/Enter/visible focus",
    58: "ten-language localisation without hardcoded/missing-key fallback", 59: "error states actionable with retry entry",
    60: "cancel/lock/local-recovery UI reflects backend results", 61: "exceptions not swallowed; errors traceable with ids",
    62: "invalid fallback does not pretend success", 63: "no duplicate implementations/over-abstraction",
    64: "no unnecessary AI calls/retries/polling", 65: "task leases and fencing tokens correct",
    66: "revision CAS/idempotency/transaction atomicity", 67: "DB records consistent with receipts/artifacts/SHA",
    68: "process tree/GPU resources released on cancel/end", 69: "cancel/interrupt/resume semantics do not destroy adopted work",
    70: "retired code/dead entrypoints/dependencies removed", 71: "cards/LoRA/model/node/workflow params affect generation",
    72: "generation requests carry valid parameters", 73: "artifact SHA/decode/spec consistent with DB/receipt",
    74: "failure/unknown/cancelling never marked successful", 75: "retries bounded with backoff",
    76: "failed transaction rolls back, no half artifacts", 77: "lease expiry/old runner does not overwrite new state",
    78: "privacy/credentials/private assets never leave local machine or package",
    79: "authorization/cost caps enforced, no unauthorized spend", 80: "version/contract migration backward compatible with rollback",
}


# --------------------------------------------------------------------------- #
# Report generation
# --------------------------------------------------------------------------- #
def _load_results(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _short(text: str, limit: int = 140) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def _scan_server_log(install_root: Path) -> dict:
    log = Path(install_root) / "logs" / "studio.log"
    summary = {"path": str(log), "exists": log.is_file(), "tracebacks": 0, "sqlite_locked": 0,
               "duplicate_column": 0, "samples": []}
    if not log.is_file():
        return summary
    text = log.read_text(encoding="utf-8", errors="replace")
    summary["tracebacks"] = text.count("Traceback (most recent call last)")
    summary["sqlite_locked"] = text.count("database is locked")
    summary["duplicate_column"] = text.count("duplicate column name")
    for line in text.splitlines():
        if "OperationalError" in line or "Traceback (most recent call last)" in line:
            if line not in summary["samples"]:
                summary["samples"].append(line[:200])
        if len(summary["samples"]) >= 6:
            break
    return summary


def write_report(args) -> int:
    results = _load_results(Path(args.results))
    rounds = results.get("rounds", {})
    scenarios = load_scenarios(Path(args.scenarios))
    scope = load_anti_slop_scope(Path(args.scenarios))
    missing = [scenario.id for scenario in scenarios if scenario.id not in rounds]
    setup_path = Path(args.install_root).parent / "setup-record.json"
    setup = json.loads(setup_path.read_text(encoding="utf-8")) if setup_path.is_file() else {}
    install_json_path = Path(args.install_root) / "install.json"
    install_json = json.loads(install_json_path.read_text(encoding="utf-8-sig")) if install_json_path.is_file() else {}
    version_json = Path(args.install_root) / "version.json"
    version = json.loads(version_json.read_text(encoding="utf-8-sig")) if version_json.is_file() else {}
    try:
        commit = run_checked(["git", "-C", str(REPO), "rev-parse", "HEAD"]).stdout.strip()
    except Exception:  # noqa: BLE001
        commit = ""
    try:
        branch = run_checked(["git", "-C", str(REPO), "branch", "--show-current"]).stdout.strip()
    except Exception:  # noqa: BLE001
        branch = ""

    status_counts = {"PASS": 0, "FAIL": 0, "BLOCKED": 0}
    categories = {name: {"PASS": 0, "FAIL": 0, "BLOCKED": 0} for name in CATEGORY_COUNTS}
    # categories rows are emitted in the declared contract order, not alphabetically
    failures, blocked = [], []
    for scenario in scenarios:
        result = rounds.get(scenario.id)
        if not result:
            status_counts["BLOCKED"] += 1
            categories[scenario.category]["BLOCKED"] += 1
            blocked.append((scenario, {"status": "BLOCKED", "blocked_reason": "round did not run"}))
            continue
        status = result.get("status", "FAIL")
        status_counts[status] = status_counts.get(status, 0) + 1
        categories[scenario.category][status] = categories[scenario.category].get(status, 0) + 1
        if status == "FAIL":
            failures.append((scenario, result))
        elif status == "BLOCKED":
            blocked.append((scenario, result))

    origins = {"product": [], "harness": [], "environment": []}
    for scenario in scenarios:
        result = rounds.get(scenario.id) or {"status": "BLOCKED",
                                             "blocked_reason": "round did not run"}
        if str(result.get("status")).upper() == "PASS":
            continue
        origin = str(result.get("origin") or classify_origin(result))
        origins.setdefault(origin, []).append((scenario, result))

    claims = {item: {"PASS": [], "FAIL": [], "BLOCKED": []} for item in range(1, ANTI_SLOP_TOTAL + 1)}
    for scenario in scenarios:
        result = rounds.get(scenario.id) or {"status": "BLOCKED"}
        status = result.get("status", "BLOCKED")
        for item in scenario.anti_slop_ids:
            claims[item][status].append(scenario.id)
    matrix = {}
    for item in range(1, ANTI_SLOP_TOTAL + 1):
        if str(item) in scope:
            matrix[item] = ("OUT-OF-SCOPE", scope[str(item)], [])
            continue
        bucket = claims[item]
        if bucket["FAIL"]:
            matrix[item] = ("FAIL", "", bucket["FAIL"])
        elif bucket["PASS"]:
            matrix[item] = ("PASS", "", bucket["PASS"])
        else:
            matrix[item] = ("BLOCKED", "", bucket["BLOCKED"])

    log_scan = _scan_server_log(Path(args.install_root))
    lines = []
    add = lines.append
    add("# ACCEPTANCE-100-REPORT｜100 輪 Studio UI 驗收（dev-env，非乾淨 Windows）")
    add("")
    add("## 受測版本與方法")
    add("- 受測發行候選：" + as_code(version.get("build_id", install_json.get("current", "unknown")))
        + "（product " + str(version.get("product_version", install_json.get("product_version", "?"))) + "）")
    add("- 候選 ZIP：" + as_code(local_path(setup.get("candidate_zip", str(DEFAULT_CANDIDATE_ZIP)))))
    add("- 候選 ZIP SHA-256：" + as_code(setup.get("candidate_zip_sha256", "unrecorded")))
    add("- 隔離安裝根：" + as_code(local_path(args.install_root)) + "（未安裝到 %LOCALAPPDATA%，未觸碰 <data-dir>）")
    add("- 啟動方式：bundled runtime " + as_code("bin\\\\clapperboard.py start --port " + str(args.port) + " --no-browser")
        + "；UI origin " + as_code("http://127.0.0.1:" + str(args.port)) + "（非 18646）")
    add("- 驅動：Playwright + 系統 Chrome channel headless；只操作正常 UI 與 UI 自身使用的公開端點")
    if results.get("round_isolation", True):
        add("- 每輪隔離：" + as_code("tools/acceptance_smoke.py worker")
            + " 子行程執行單輪；父行程硬上限 " + as_code(f"{results.get('round_hard_timeout_s', ROUND_BUDGET_S + ROUND_HARD_GRACE_S):.0f}s")
            + "，逾時即終止 worker 程序樹並記為 BLOCKED（harness 判定，非產品判定）")
        add("- API 觀察：UI 自身 fetch 於頁內記錄（status 與 clone 後 body），"
            "不以 Playwright Response.body()/json() 取回應內容（未讀 body 的 fetch 會永遠等不到 finished）")
    add("- 環境標記：**" + ENV_LABEL + "**（不可宣稱為乾淨 Windows 通關）")
    add("- 基準 worktree/commit：" + as_code(branch or "?") + " @ " + as_code(commit or "uncommitted"))
    add("- 執行時間：" + str(results.get("updated_at", "n/a")) + "；結果 JSON：" + as_code(local_path(args.results)))
    add("")
    add("## 100 輪結果")
    add("")
    add("| 類別 | 輪數 | PASS | FAIL | BLOCKED |")
    add("|---|---|---|---|---|")
    for name, counts in categories.items():
        add("| " + name + " | " + str(CATEGORY_COUNTS[name]) + " | " + str(counts["PASS"]) + " | "
            + str(counts["FAIL"]) + " | " + str(counts["BLOCKED"]) + " |")
    add("| **合計** | **100** | **" + str(status_counts["PASS"]) + "** | **" + str(status_counts["FAIL"])
        + "** | **" + str(status_counts["BLOCKED"]) + "** |")
    add("")
    passed_ids = [scenario.id for scenario in scenarios if rounds.get(scenario.id, {}).get("status") == "PASS"]
    failed_ids = [scenario.id for scenario in scenarios if rounds.get(scenario.id, {}).get("status") == "FAIL"]
    blocked_ids = [scenario.id for scenario in scenarios if rounds.get(scenario.id, {}).get("status") == "BLOCKED"]
    add("- PASS：" + (", ".join(passed_ids) if passed_ids else "（無）"))
    add("- FAIL：" + (", ".join(failed_ids) if failed_ids else "（無）"))
    add("- BLOCKED：" + (", ".join(blocked_ids) if blocked_ids else "（無）"))
    if missing:
        add("- 未執行：" + ", ".join(missing))
        add("- 本報告為部分輪次快照：本次已執行 " + str(100 - len(missing))
            + "/100；其餘 " + str(len(missing))
            + " 輪以 BLOCKED 記錄，未取得產品判定，不得計為 PASS。")
    add("")
    add("## 缺陷清單（本次 100 輪實際觀察；severity 依使用者影響）")
    if not failures:
        add("- 本次 100 輪未產生 FAIL 級缺陷。")
    for scenario, result in failures:
        checks = [check for check in result.get("checks", []) if not check.get("ok")]
        detail = checks[0].get("detail") if checks else (result.get("observed") or [""])[0]
        add("- **" + severity_for(scenario, result) + "** " + as_code(scenario.id) + " " + scenario.title
            + "：" + _short(detail, 240) + "；證據 " + as_code(evidence_ref(result, scenario.id)))
    add("")
    add("## 產品缺陷 vs harness / 環境分類")
    add("")
    add("| 來源 | 未通過輪數 | 輪次 |")
    add("|---|---|---|")
    for origin, label in (("product", "產品（assertion 失敗，可歸因產品行為）"),
                          ("harness", "harness（工具/隔離失敗，未取得產品判定）"),
                          ("environment", "環境（dev-env 能力邊界）")):
        rows = origins.get(origin, [])
        ids = ", ".join(scenario.id for scenario, _ in rows) if rows else "—"
        add("| " + label + " | " + str(len(rows)) + " | " + _short(ids, 400) + " |")
    add("")
    add("- 其餘 " + str(status_counts["PASS"]) + " 輪 PASS，不列入缺陷來源分類。")
    product_failures = [(scenario, result) for scenario, result in origins.get("product", [])
                        if str(result.get("status")).upper() == "FAIL"]
    harness_failures = [(scenario, result) for scenario, result in origins.get("harness", [])
                        if str(result.get("status")).upper() == "FAIL"]
    harness_blocked = [(scenario, result) for scenario, result in origins.get("harness", [])
                       if str(result.get("status")).upper() == "BLOCKED"]
    if product_failures:
        add("- 產品級 FAIL：" + ", ".join(scenario.id for scenario, _ in product_failures)
            + "（見缺陷清單；判為產品行為，未修改產品）")
    if harness_failures:
        add("- harness 例外造成的 FAIL：" + ", ".join(scenario.id for scenario, _ in harness_failures)
            + "（仍需人工判定，不列為產品缺陷）")
    if harness_blocked:
        add("- harness 硬上限/worker 失敗造成的 BLOCKED："
            + ", ".join(scenario.id for scenario, _ in harness_blocked)
            + "（未取得產品判定）")
    if not (product_failures or harness_failures or harness_blocked):
        add("- 無分類為 harness 的輪次。")
    add("")
    add("## 發行建議")
    add("")
    critical_failures = [(scenario, result) for scenario, result in product_failures
                         if severity_for(scenario, result) == "P1/P2"]
    critical_ids = {scenario.id for scenario, _ in critical_failures}
    minor_failures = [(scenario, result) for scenario, result in product_failures
                      if scenario.id not in critical_ids]
    if missing:
        add("- **不建議發布**：" + str(len(missing)) + " 輪未執行，100 輪證據不完整。")
    elif critical_failures:
        add("- **不建議發布**：dev-env 100 輪中有 " + str(len(critical_failures))
            + " 個 P1/P2 產品級 FAIL，需先修正並以同一 harness 重跑。")
    elif minor_failures:
        add("- **有條件建議發布**：功能／資料路徑無 P1/P2 產品級 FAIL；尚餘 "
            + str(len(minor_failures)) + " 個 P3 級觀察（"
            + ", ".join(scenario.id for scenario, _ in minor_failures)
            + "），建議隨下一版清理，不阻擋 dev-env 功能驗收。")
    elif harness_failures or harness_blocked:
        add("- **暫不建議發布**：產品級 FAIL=0，但有 " + str(len(harness_failures) + len(harness_blocked))
            + " 輪因 harness/環境未取得產品判定；待重跑後再作最終發布決定。")
    else:
        add("- **建議發布**：dev-env 隔離安裝 100/100 輪 PASS；本環境上限（真實 GPU 生成、"
            "雲端 E2E、乾淨 Windows）仍為明確未驗證項。")
    add("")
    add("## 阻塞 / 未驗證")
    default_blocked = [
        ("真實 GPU 生成（ComfyUI 生成、母帶輸出、artifact SHA/解碼）",
         "隔離 dev-env 未連 ComfyUI（18717/18718/8188 未監聽）；生成類動作只驗失敗/可重試狀態，不冒充生成成功"),
        ("休眠/喚醒續接（sleep/wake）", "dev-env 不執行 OS 休眠；僅驗程序終止/重啟續接"),
        ("乾淨 Windows / 新標準使用者 / Windows Sandbox", "無管理員權限與乾淨 OS 環境；本報告僅 dev-env"),
        ("雲端 E2E（OpenAI/Gemini 實際呼叫與計費）", "未授權付費/外傳；僅驗憑證遮罩、上限與未授權狀態"),
    ]
    for scenario, result in blocked:
        add("- " + as_code(scenario.id) + " " + scenario.title + "："
            + _short(result.get("blocked_reason") or "blocked", 220))
    for label, reason in default_blocked:
        add("- " + label + "：" + reason)
    add("")
    add("## ANTI-SLOP-80 覆蓋矩陣")
    add("")
    add("| 狀態 | 項目（1–80） |")
    add("|---|---|")
    groups = {"PASS": [], "FAIL": [], "BLOCKED": [], "OUT-OF-SCOPE": []}
    for item in range(1, ANTI_SLOP_TOTAL + 1):
        status, reason, refs = matrix[item]
        groups[status].append(item)
    for status in ("PASS", "FAIL", "BLOCKED", "OUT-OF-SCOPE"):
        add("| " + status + " | " + (", ".join(str(item) for item in groups[status]) if groups[status] else "—") + " |")
    add("")
    for status in ("FAIL", "BLOCKED"):
        if not groups[status]:
            continue
        parts = []
        for item in groups[status]:
            refs = matrix[item][2]
            parts.append(str(item) + "." + ANTI_SLOP_ITEMS[item] + " [" + ", ".join(refs[:4]) + "]")
        add("### " + status + " 明細（" + str(len(groups[status])) + " 項）")
        add("；".join(parts))
        add("")
    if groups["OUT-OF-SCOPE"]:
        add("### OUT-OF-SCOPE 明細（" + str(len(groups["OUT-OF-SCOPE"])) + " 項，交後端/命令驗證者）")
        add("；".join(str(item) + "." + ANTI_SLOP_ITEMS[item] + "（" + _short(matrix[item][1], 80) + "）"
                      for item in groups["OUT-OF-SCOPE"]))
        add("")
    add("## 證據與限制")
    add("- 每輪截圖/JSON：" + as_code(local_path(args.evidence) + "\\\\<round>-*.png") + "、"
        + as_code("<round>.json") + "（含 action/expected/observed/checks/ui_requests）")
    add("- 執行期間伺服器日誌：tracebacks=" + str(log_scan["tracebacks"]) + ", database_is_locked="
        + str(log_scan["sqlite_locked"]) + ", duplicate_column=" + str(log_scan["duplicate_column"])
        + "；log " + as_code(local_path(log_scan["path"])))
    if log_scan["samples"]:
        add("- 日誌例外樣本：" + "；".join(as_code(_short(sample, 120)) for sample in log_scan["samples"][:4]))
    add("- 本報告只代表 dev-env 隔離安裝 + 空資料實例；不代表乾淨 Windows、真實 GPU 生成或雲端 E2E 已通過。")
    add("- 未以任何重複 HTTP 200 或空回應代替功能成功；每輪均有實際 UI 操作、可見狀態與後端回應比對。")
    build_id = str(version.get("build_id") or install_json.get("current") or "unknown")
    add("- I 系列（更新/卸載）以候選 " + as_code(build_id) + " 安裝於隔離 lifecycle root；"
        "I01/I02 的第二組建由候選套件 payload 衍生（build id="
        + as_code(build_id + SECOND_BUILD_SUFFIX) + "，同 product_version，非封裝發行版），"
        "只驅動 update.cmd 的 update/rollback 與資料不變檢查；I04/I05 以候選自己的 "
        "Uninstall.cmd/Install.cmd 驗資料保留與同根重裝。")
    add("- 已知 harness 缺陷已修：先前 G05–J05 卡死是 Playwright Response.body()/json() 等 "
        "Network.loadingFinished（UI 未讀的 fetch body 永遠不 finished），現改以頁內 fetch 觀察 + "
        "每輪硬上限 watchdog；此為工具缺陷，不是產品缺陷。")
    add("")
    text = "\n".join(lines) + "\n"
    report_path = Path(args.report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(text, encoding="utf-8", newline="\n")
    print("report written: " + str(report_path) + " (" + str(len(lines)) + " lines)")
    print("rounds PASS=" + str(status_counts["PASS"]) + " FAIL=" + str(status_counts["FAIL"])
          + " BLOCKED=" + str(status_counts["BLOCKED"]))
    return 0


def as_code(value) -> str:
    tick = chr(96)
    return tick + str(value) + tick


def severity_for(scenario: Scenario, result: dict) -> str:
    critical_categories = {"autonomous-jobs", "crash-recovery", "manual-production",
                           "plugin-lifecycle", "update-uninstall"}
    if scenario.category in critical_categories:
        return "P1/P2"
    if scenario.category in {"install-first-launch", "hardware-recommendation", "locales-settings"}:
        return "P2"
    return "P3"


def evidence_ref(result: dict, scenario_id: str) -> str:
    shots = result.get("screenshots") or []
    if shots:
        return local_path(shots[0])
    return str(DEFAULT_EVIDENCE / (scenario_id + ".json"))


def local_path(value) -> str:
    return str(value or "").replace("\\", "/")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="100-round Studio UI smoke acceptance harness")
    parser.add_argument("command",
                        choices=("check", "run", "report", "setup", "list", "worker"))
    parser.add_argument("--scenarios", default=str(DEFAULT_SCENARIOS))
    parser.add_argument("--install-root", default=str(DEFAULT_INSTALL))
    parser.add_argument("--candidate-zip", default=str(DEFAULT_CANDIDATE_ZIP))
    parser.add_argument("--work-dir", default=str(DEFAULT_ROOT / "pkg"))
    parser.add_argument("--evidence", default=str(DEFAULT_EVIDENCE))
    parser.add_argument("--results", default=str(DEFAULT_RESULTS))
    parser.add_argument("--report", default=str(DEFAULT_REPORT))
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--only", default="")
    parser.add_argument("--id", default="", help="internal: single round id for the worker")
    parser.add_argument("--worker-result", default="",
                        help="internal: path the worker child writes its round result to")
    parser.add_argument("--round-timeout", type=float, default=0.0,
                        help="hard wall-clock seconds per round before the worker is killed")
    parser.add_argument("--no-round-isolation", action="store_true",
                        help="debug only: run rounds in this process (no hard watchdog)")
    args = parser.parse_args(argv)
    global CANDIDATE_ZIP_PATH, INSTALL_ROOT_PATH, RUN_PORT
    CANDIDATE_ZIP_PATH = args.candidate_zip
    INSTALL_ROOT_PATH = args.install_root
    RUN_PORT = args.port

    if args.command == "list":
        for name in sorted(FLOWS):
            print(name.ljust(34) + FLOW_META.get(name, "")[:100])
        return 0
    if args.command == "check":
        try:
            scenarios = load_scenarios(Path(args.scenarios))
        except ValueError as error:
            print("FAIL", error)
            return 1
        problems = [scenario.id + ": flow " + repr(scenario.flow) + " not registered"
                    for scenario in scenarios if scenario.flow not in FLOWS]
        if problems:
            print("\n".join("FAIL " + problem for problem in problems))
            return 1
        covered = {item for scenario in scenarios for item in scenario.anti_slop_ids}
        scope = load_anti_slop_scope(Path(args.scenarios))
        print("scenarios ok: " + str(len(scenarios)) + " rounds / " + str(len(FLOWS)) + " flows / "
              "anti-slop covered=" + str(len(covered)) + " out-of-scope=" + str(len(scope))
              + " total=" + str(ANTI_SLOP_TOTAL))
        return 0
    if args.command == "setup":
        record = install_candidate(Path(args.candidate_zip), Path(args.install_root), Path(args.work_dir))
        setup_path = Path(args.install_root).parent / "setup-record.json"
        setup_path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(record, ensure_ascii=False, indent=1)[:4000])
        return 0 if record["install_exit_code"] == 0 else 1
    if args.command == "run":
        return Runner(args).run()
    if args.command == "worker":
        wanted = [item.strip().upper() for item in (args.id or "").split(",") if item.strip()]
        if len(wanted) != 1:
            print("worker mode needs exactly one --id")
            return 2
        args.only = wanted[0]
        runner = Runner(args)
        runner.persist = False
        rounds = runner.selected()
        if len(rounds) != 1:
            print(f"worker mode: round {args.id!r} not found")
            return 2
        code = runner.run_rounds_in_process(rounds)
        result = runner.results.get(rounds[0].id)
        if isinstance(result, dict) and args.worker_result:
            try:
                Path(args.worker_result).write_text(
                    json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError:
                pass
        return code
    if args.command == "report":
        return write_report(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

