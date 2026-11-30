"""Machine-wide admission for LS5 processes using the same Windows account."""
from contextlib import closing
import ctypes
try:
    from ctypes import wintypes
except ImportError:
    wintypes = None
import os
from pathlib import Path
import secrets
import re
import sqlite3
from threading import Lock, Thread
from time import monotonic, sleep, time

try:
    from windows_process_job import decoder_job_gone
except ImportError:
    def decoder_job_gone(_name):
        return False

ADMISSION_ENDPOINT = "/ls5/managed-admission"
DRAIN_ENDPOINT = "/ls5/managed-drain"
PROMPT_HEADER = "X-LS5-Comfy-Admission"

_ENABLED = "LS5_HOST_ADMISSION"
_TERMINAL = {"COMPLETED", "FAILED", "CANCELLED", "REJECTED"}
_INIT_LOCK = Lock()
_sampler = None


def host_database():
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "LS5" / "host-admission.sqlite3"


def read_host_status():
    path = host_database()
    if not path.is_file():
        return {"enabled": False}
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.3)) as db:
            return {"enabled": os.environ.get(_ENABLED) == "1", **status_from(db)}
    except sqlite3.Error:
        return {"enabled": False, "reason": "HOST_LEDGER_UNAVAILABLE"}


def status_from(db):
    paused = db.execute("SELECT paused FROM host_control WHERE slot=1").fetchone()
    row = db.execute(
        "SELECT receipt_uri,operation_id,provider_job_id,parent_id,kind,device,inode FROM host_active"
    ).fetchone()
    result = {"paused": bool(paused and paused[0]), "active": None}
    if row is None:
        return result
    uri, operation, provider, parent, kind, device, inode = row
    state = "UNKNOWN"
    reason = "RECEIPT_FILE_IDENTITY_MISMATCH"
    try:
        with closing(sqlite3.connect(uri + "?mode=ro", uri=True, timeout=0)) as receipt:
            if receipt_identity(receipt) == (device, inode):
                match = receipt.execute(
                    """SELECT is_active,outcome,deadline FROM gpu_operations_v1
                       WHERE operation_id=? AND provider_job_id=?""", (operation, provider),
                ).fetchone()
                reason = "NO_MATCHING_GPU_RECEIPT" if match is None else "NO_BOUND_TERMINAL"
                if match and match[0] == 0 and match[1] in _TERMINAL:
                    result["last_settled"] = {"operation_id": operation, "outcome": match[1]}
                    return result
                if match and match[0] == 1 and match[2] > time():
                    state = "RESERVED"
    except (OSError, sqlite3.Error):
        reason = "ORIGINAL_RECEIPT_UNREADABLE"
    result["active"] = {"receipt_uri": uri, "operation_id": operation,
                        "provider_job_id": provider, "parent_id": parent,
                        "kind": kind, "state": state}
    if state == "UNKNOWN":
        result["active"].update(reason=reason, expected_file_identity=[device, inode])
    return result


def admission_enabled():
    return os.environ.get(_ENABLED) == "1"


def configured_host(*, telemetry=True):
    # Launchers opt in together at cutover, after old producers are drained.
    if not admission_enabled():
        return None
    path = host_database()
    path.parent.mkdir(parents=True, exist_ok=True)
    pressure = None if telemetry else lambda: "HOST_TELEMETRY_UNAVAILABLE"
    return HostAdmission(path, pressure=pressure)


class HostAdmission:
    def __init__(self, path, *, pressure=None):
        self.path = Path(path)
        self.pressure = pressure or system_pressure
        if pressure is None:
            system_pressure()
        with closing(self.connect()) as db, db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS host_active (
                    slot INTEGER PRIMARY KEY CHECK(slot=1), receipt_uri TEXT NOT NULL,
                    operation_id TEXT NOT NULL, provider_job_id TEXT NOT NULL,
                    parent_id TEXT, kind TEXT NOT NULL, device TEXT NOT NULL, inode TEXT NOT NULL)"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS host_control (
                    slot INTEGER PRIMARY KEY CHECK(slot=1), paused INTEGER NOT NULL)"""
            )

            db.execute(
                """CREATE TABLE IF NOT EXISTS host_prompt_attempt (
                    provider_job_id TEXT PRIMARY KEY)"""
            )
            db.execute("CREATE TABLE IF NOT EXISTS host_drained_prompt (provider_job_id TEXT PRIMARY KEY)")
            db.execute(
                """CREATE TABLE IF NOT EXISTS host_prompt_origin (
                    provider_job_id TEXT PRIMARY KEY, receipt_uri TEXT NOT NULL,
                    device TEXT NOT NULL, inode TEXT NOT NULL)"""
            )

    def can_drain(self):
        try:
            with closing(self.connect()) as host, host:
                host.execute("BEGIN IMMEDIATE")
                if status_from(host)["active"] is not None:
                    return False
                if host.execute(
                    """SELECT 1 FROM host_prompt_attempt AS sent
                       LEFT JOIN host_prompt_origin USING(provider_job_id)
                       WHERE receipt_uri IS NULL AND NOT EXISTS (
                           SELECT 1 FROM host_drained_prompt AS done
                           WHERE done.provider_job_id=sent.provider_job_id) LIMIT 1"""
                ).fetchone():
                    return False
                pending = host.execute("SELECT provider_job_id,receipt_uri,device,inode FROM host_prompt_origin")
                settled = []
                for provider, uri, device, inode in pending:
                    with closing(sqlite3.connect(uri + "?mode=ro", uri=True, timeout=0)) as receipts:
                        if receipt_identity(receipts) != (device, inode):
                            return False
                        lease = receipts.execute(
                            "SELECT is_active,outcome FROM gpu_operations_v1 WHERE provider_job_id=?", (provider,),
                        ).fetchone()
                        if lease is None or lease[0] or lease[1] not in _TERMINAL:
                            return False
                        for table, column, terminal in (
                            ("node_dispatch_v1", "provider_job_id", {"SUCCEEDED", "FAILED", "CANCELLED"}),
                            ("comfy_reference_candidates_v1", "operation_id",
                             {"READY_FOR_REVIEW", "FAILED", "CANCELLED"}),
                        ):
                            if receipts.execute(
                                "SELECT 1 FROM sqlite_schema WHERE name=?", (table,),
                            ).fetchone():
                                record = receipts.execute(
                                    f"SELECT status FROM {table} WHERE {column}=?", (provider,),
                                ).fetchone()
                                if record is not None and record[0] not in terminal:
                                    return False
                    settled.append((provider,))
                for provider in settled:
                    host.execute("DELETE FROM host_prompt_origin WHERE provider_job_id=?", provider)
                    # Retain a tombstone so the original ID cannot submit a second time.
                    host.execute("INSERT OR IGNORE INTO host_drained_prompt VALUES (?)", provider)
                return True
        except (OSError, sqlite3.Error):
            return False


    def wait_for_telemetry(self):
        deadline = monotonic() + 17
        while self.pressure() == "HOST_TELEMETRY_WAIT" and monotonic() < deadline:
            sleep(1)

    def consume_prompt(self, provider):
        try:
            with closing(self.connect()) as host, host:
                host.execute("BEGIN IMMEDIATE")
                slot = host.execute(
                    """SELECT receipt_uri,operation_id,device,inode FROM host_active
                       WHERE provider_job_id=? AND kind='gpu'""", (provider,),
                ).fetchone()
                if not slot:
                    return False
                with closing(sqlite3.connect(slot[0] + "?mode=ro", uri=True, timeout=0)) as receipt:
                    if receipt_identity(receipt) != slot[2:]:
                        return False
                    if not receipt.execute(
                        "SELECT 1 FROM gpu_operations_v1 WHERE operation_id=? AND provider_job_id=? AND is_active=1",
                        (slot[1], provider),
                    ).fetchone():
                        return False
                inserted = host.execute(
                    "INSERT OR IGNORE INTO host_prompt_attempt VALUES (?)", (provider,),
                ).rowcount == 1
                if inserted:
                    host.execute("INSERT INTO host_prompt_origin VALUES (?,?,?,?)",
                                 (provider, slot[0], slot[2], slot[3]))
                return inserted
        except (OSError, sqlite3.Error):
            return False

    def connect(self):
        return sqlite3.connect(self.path, timeout=1)

    def status(self):
        with closing(self.connect()) as db:
            return status_from(db)

    def pause(self, value):
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO host_control VALUES(1,?)", (int(value),))

    @staticmethod
    def settled(slot, receipt_uri, current, attempted):
        stored_uri, operation, provider, device, inode = slot

        def finished(db):
            identity = receipt_identity(db)
            if identity != (device, inode):
                raise OSError("The original receipt store has changed")
            row = db.execute(
                "SELECT is_active,outcome FROM gpu_operations_v1 "
                "WHERE operation_id=? AND provider_job_id=?", (operation, provider),
            ).fetchone()
            if row is None:
                return not attempted
            if row[0] == 0 and row[1] in _TERMINAL:
                return True
            owned_worker = db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='local_review_leases_v1'"
            ).fetchone() and db.execute(
                "SELECT 1 FROM local_review_leases_v1 WHERE operation_id=?", (operation,),
            ).fetchone()
            if operation == provider and owned_worker and decoder_job_gone(operation):
                db.execute(
                    "UPDATE gpu_operations_v1 SET is_active=0,outcome='FAILED' "
                    "WHERE operation_id=? AND provider_job_id=? AND is_active=1", (operation, provider),
                )
                return True
            return False

        if stored_uri == receipt_uri:
            return finished(current)
        # The foreign transaction must be finished before interpreting an
        # absent row as rollback. Never wait for a foreign writer here, since
        # that writer may be trying to claim this host slot.
        with closing(sqlite3.connect(stored_uri + "?mode=rw", uri=True, timeout=0)) as db:
            db.execute("BEGIN IMMEDIATE")
            settled = finished(db)
            db.commit()
            return settled

    def claim(self, receipt_uri, current, operation, provider, parent, kind, *, strict_empty=False):
        if not current.in_transaction:
            raise RuntimeError("Host admission requires a receipt write transaction")
        try:
            with closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                slot = db.execute(
                    "SELECT receipt_uri,operation_id,provider_job_id,device,inode FROM host_active"
                ).fetchone()
                if slot:
                    if strict_empty:
                        return "HOST_BUSY"
                    try:
                        attempted = db.execute(
                            "SELECT 1 FROM host_prompt_attempt WHERE provider_job_id=?", (slot[2],),
                        ).fetchone()
                        if not self.settled(slot, receipt_uri, current, attempted):
                            return "HOST_BUSY"
                    except sqlite3.Error as error:
                        if getattr(error, "sqlite_errorcode", None) in (
                            sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED,
                        ):
                            return "HOST_BUSY"
                        return "HOST_RECEIPT_UNKNOWN"
                    except OSError:
                        return "HOST_RECEIPT_UNKNOWN"
                    db.execute("DELETE FROM host_active WHERE slot=1")
                if db.execute("SELECT 1 FROM host_control WHERE slot=1 AND paused=1").fetchone():
                    return "HOST_PAUSED"
                blocker = self.pressure()
                if blocker:
                    return blocker
                db.execute(
                    "INSERT INTO host_active VALUES(1,?,?,?,?,?,?,?)",
                    (receipt_uri, operation, provider, parent, kind, *receipt_identity(current)),
                )
                return "CLAIMED"
        except (OSError, sqlite3.Error):
            return "HOST_LEDGER_UNAVAILABLE"

    def release_own_terminal(self, receipt_uri, operation, provider):
        """Remove only this caller's matching, durably terminal reservation."""
        try:
            with closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                slot = db.execute(
                    "SELECT receipt_uri,operation_id,provider_job_id,device,inode FROM host_active"
                ).fetchone()
                if not slot or slot[:3] != (receipt_uri, operation, provider):
                    return False
                with closing(sqlite3.connect(receipt_uri + "?mode=ro", uri=True, timeout=0)) as receipt:
                    if receipt_identity(receipt) != (slot[3], slot[4]):
                        return False
                    row = receipt.execute("SELECT is_active,outcome FROM gpu_operations_v1 "
                                          "WHERE operation_id=? AND provider_job_id=?",
                                          (operation, provider)).fetchone()
                    if not row or row[0] != 0 or row[1] not in _TERMINAL:
                        return False
                db.execute("DELETE FROM host_active WHERE slot=1")
                return True
        except (OSError, sqlite3.Error):
            return False


def receipt_identity(db):
    filename = next(row[2] for row in db.execute("PRAGMA database_list") if row[1] == "main")
    identity = Path(filename).stat()
    return str(identity.st_dev), str(identity.st_ino)


def prompt_key(host):
    with closing(host.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS host_credentials (slot INTEGER PRIMARY KEY, token TEXT NOT NULL)")
        existing = db.execute("SELECT token FROM host_credentials WHERE slot=1").fetchone()
        if existing:
            return existing[0]
        token = secrets.token_hex(32)
        db.execute("INSERT INTO host_credentials VALUES(1,?)", (token,))
        return token


def prompt_headers(connection):
    headers = {"Content-Type": "application/json"}
    host = configured_host()
    if host is not None:
        if connection.host != "127.0.0.1":
            raise OSError("Managed ComfyUI must use IPv4 loopback")
        headers[PROMPT_HEADER] = prompt_key(host)
        connection.request("GET", ADMISSION_ENDPOINT, headers=headers)
        with connection.getresponse() as response:
            if response.status != 200 or response.read(128) != b"ls5-host-admission-v1":
                raise OSError("HOST_COMFY_UNMANAGED")
    return headers


class PerformanceInformation(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD)] + [
        (name, ctypes.c_size_t) for name in (
            "commit", "commit_limit", "commit_peak", "physical_total",
            "physical_available", "system_cache", "kernel_total", "kernel_paged",
            "kernel_nonpaged", "page_size",
        )
    ] + [(name, wintypes.DWORD) for name in ("handles", "processes", "threads")]


def windows_reading():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    system = ctypes.WinDLL("psapi", use_last_error=True)
    idle, kernel_time, user_time = (wintypes.FILETIME() for _ in range(3))
    memory = PerformanceInformation()
    memory.size = ctypes.sizeof(memory)
    if not kernel.GetSystemTimes(*(ctypes.byref(t) for t in (idle, kernel_time, user_time))):
        raise ctypes.WinError(ctypes.get_last_error())
    if not system.GetPerformanceInfo(ctypes.byref(memory), memory.size) or not memory.commit_limit:
        raise OSError("Unable to read Windows commit limit")
    idle_count, kernel_count, user_count = (
        (t.dwHighDateTime << 32) | t.dwLowDateTime for t in (idle, kernel_time, user_time)
    )
    return (idle_count, kernel_count + user_count,
            memory.physical_available * memory.page_size, memory.commit / memory.commit_limit)


def known_unmanaged_worker(processes):
    for pid, name, command in processes:
        name = str(name or "").casefold()
        command = str(command or "").casefold()
        if name not in {"python.exe", "pythonw.exe", "comfyui.exe", "comfy.exe", "llama-server.exe"}:
            continue
        if "managed_comfy.py" in command:
            continue
        if name in {"comfyui.exe", "comfy.exe"} or (
            "comfy" in command and re.search(r"main[.]py(?:[\s\"]|$)", command)
        ):
            return f"HOST_UNMANAGED_COMFY:{pid}"
        if re.search(r"resume-dialogue[^ ]*[.]py|vox-native-tts.*[\\/]run[.]py", command):
            return f"HOST_UNMANAGED_VOICE:{pid}"
    return None


class SystemPressure:
    def __init__(self):
        self.snapshot = (monotonic(), "HOST_TELEMETRY_WAIT")
        Thread(target=self.run, name="ls5-host-telemetry", daemon=True).start()

    def run(self):
        previous = None
        recent = []
        if os.name != "nt":
            self.snapshot = monotonic(), "HOST_TELEMETRY_UNAVAILABLE"
            return
        import pythoncom
        import pywintypes
        import win32com.client

        pythoncom.CoInitialize()
        wmi = None
        while True:
            try:
                if wmi is None:
                    wmi = win32com.client.GetObject(r"winmgmts:\\.\root\cimv2")
                processes = wmi.ExecQuery(
                    "SELECT ProcessId,Name,CommandLine FROM Win32_Process WHERE "
                    "Name='python.exe' OR Name='pythonw.exe' OR Name='ComfyUI.exe' OR Name='Comfy.exe'"
                )
                unmanaged = known_unmanaged_worker(
                    (p.ProcessId, p.Name, p.CommandLine) for p in processes
                )
                reading = windows_reading()
                if previous is not None:
                    total = reading[1] - previous[1]
                    idle = reading[0] - previous[0]
                    if not 0 <= idle <= total or total == 0:
                        raise OSError("Invalid CPU counters")
                    recent = (recent + [1 - idle / total])[-3:]
                previous = reading
                if unmanaged:
                    reason = unmanaged
                elif reading[2] < 12 * 1024**3 or reading[3] >= 0.8:
                    reason = "HOST_RAM_PRESSURE"
                elif len(recent) < 3:
                    reason = "HOST_TELEMETRY_WAIT"
                else:
                    reason = "HOST_CPU_PRESSURE" if max(recent) >= 0.75 else None
            except (AttributeError, OSError, pywintypes.com_error):
                previous, recent, wmi = None, [], None
                reason = "HOST_TELEMETRY_UNAVAILABLE"
            self.snapshot = monotonic(), reason
            sleep(5)


def system_pressure():
    global _sampler
    with _INIT_LOCK:
        if _sampler is None:
            _sampler = SystemPressure()
    sampled, blocker = _sampler.snapshot
    return blocker if monotonic() - sampled < 10 else "HOST_TELEMETRY_UNAVAILABLE"

