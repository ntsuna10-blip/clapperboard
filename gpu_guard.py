from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time
from uuid import UUID, uuid4

from host_admission import configured_host

RESERVE_MIB = 1024
TAIWAN = timezone(timedelta(hours=8))
QUIET_HOURS_POLICY = Path(__file__).resolve().parent / "data" / "quiet-hours-policy.json"


def quiet_hours_enforced() -> bool:
    try:
        with QUIET_HOURS_POLICY.open("rb") as policy:
            body = policy.read(1025)
        if len(body) > 1024:
            return True
        record = json.loads(body)
    except (OSError, ValueError):
        return True
    return not (isinstance(record, dict) and type(record.get("version")) is int
                and record["version"] == 1 and record.get("enforced") is False)


def within_quiet_window(timestamp: float, duration: int = 0) -> bool:
    local = datetime.fromtimestamp(timestamp, TAIWAN)
    if local.hour >= 22 or local.hour < 8:
        return True
    quiet_start = local.replace(hour=22, minute=0, second=0, microsecond=0)
    return local + timedelta(seconds=duration) >= quiet_start


def quiet_hours(timestamp: float, duration: int = 0) -> bool:
    return within_quiet_window(timestamp, duration) and quiet_hours_enforced()


@dataclass(frozen=True)
class GPUReading:
    total_mib: int
    free_mib: int


def read_gpu() -> GPUReading | None:
    program = shutil.which("nvidia-smi")
    if program is None:
        return None
    try:
        sample = subprocess.run(
            [program, "--id=0", "--query-gpu=memory.total,memory.free", "--format=csv,noheader,nounits"],
            encoding="ascii", capture_output=True, check=True, timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        total, free = map(int, sample.stdout.strip().split(","))
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return GPUReading(total, free) if 0 < total and 0 <= free <= total else None


class GPUResourceGuard:
    def __init__(self, db_uri: str, meter=read_gpu, clock=time.time, *, host=None):
        self.db_uri = db_uri
        self.meter = meter
        self.clock = clock
        self.host = host if host is not None else configured_host()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS gpu_operations_v1 (
                    operation_id TEXT PRIMARY KEY,
                    provider_job_id TEXT NOT NULL UNIQUE,
                    deadline REAL NOT NULL,
                    is_active INTEGER NOT NULL,
                    outcome TEXT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS gpu_reservation_parents_v1 (
                    operation_id TEXT PRIMARY KEY,
                    parent_operation_id TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS gpu_single_active_v1
                ON gpu_operations_v1(is_active) WHERE is_active = 1
            """)

    def connect(self):
        return sqlite3.connect(f"{self.db_uri}?mode=rw", uri=True)

    def active(self) -> dict | None:
        with closing(self.connect()) as db:
            row = db.execute("""
                SELECT COALESCE(parent_operation_id, operation_id), provider_job_id, deadline
                FROM gpu_operations_v1 LEFT JOIN gpu_reservation_parents_v1 USING (operation_id)
                WHERE is_active=1
            """).fetchone()
        if row is None:
            return None
        return {"operation_id": row[0], "provider_job_id": row[1],
                "state": "UNKNOWN" if self.clock() >= row[2] else "RESERVED"}

    def status(self) -> dict:
        enforced = quiet_hours_enforced()
        quiet = enforced and within_quiet_window(self.clock())
        reading = None if quiet else self.meter()
        status = {"max_heavy_jobs": 1, "reserve_mib": RESERVE_MIB, "active": self.active(),
                "quiet_hours": quiet, "quiet_hours_enforced": enforced, "quiet_window": "22:00–08:00 Asia/Taipei",
                "gpu": None if reading is None else {
                    "total_mib": reading.total_mib, "free_mib": reading.free_mib,
                }}
        if self.host is not None:
            status["host_admission"] = {"enabled": True, **self.host.status(),
                                        "admission_reason": self.host.pressure()}
        return status

    def admit(self, operation_id: str, provider_job_id: str, requested_mib: int, timeout_seconds: int) -> str:
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            return self.reserve(db, operation_id, provider_job_id, requested_mib, timeout_seconds)

    def admit_local_review(self, operation, parent=None, *, requested_mib=1, low_load_cpu=False, cpu_only=False, strict_empty=False):
        from windows_process_job import attach_decoder_job
        if low_load_cpu and requested_mib != 1:
            raise ValueError("Low-load CPU review cannot request GPU inference capacity")
        # This worker and its children are killed together on abnormal worker exit.
        if self.host is not None:
            self.host.wait_for_telemetry()
        attach_decoder_job("Global\\LS4Review-" + operation)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS local_review_leases_v1(operation_id TEXT PRIMARY KEY)")
            claim = self.reserve(db, operation, operation, requested_mib, 3600, parent=parent, low_load_cpu=low_load_cpu, cpu_only=cpu_only, strict_empty=strict_empty)
            if claim == "CLAIMED":
                db.execute("INSERT INTO local_review_leases_v1 VALUES (?)", (operation,))
            return claim

    def reconcile_local_review(self, db):
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='local_review_leases_v1'").fetchone():
            return
        active = db.execute("SELECT operation_id FROM gpu_operations_v1 JOIN local_review_leases_v1 "
                            "USING(operation_id) WHERE is_active=1").fetchone()
        if active:
            from windows_process_job import decoder_job_gone

            if decoder_job_gone(active[0]):
                self.release(db, active[0], active[0], "FAILED")

    def reserve(self, db, operation_id, provider_job_id, requested_mib, timeout_seconds, *, parent=None, low_load_cpu=False, cpu_only=False, strict_empty=False):
        identities = (operation_id, provider_job_id) if parent is None else (operation_id, provider_job_id, parent)
        if any(str(UUID(value)) != value for value in identities):
            raise ValueError("operation and provider IDs must be canonical UUIDs")
        if not 0 < requested_mib or not 0 < timeout_seconds <= 24 * 60 * 60:
            raise ValueError("invalid GPU reservation size or deadline")
        if low_load_cpu and requested_mib != 1:
            raise ValueError("Low-load CPU review cannot request GPU inference capacity")
        if db.execute("""
            SELECT 1 FROM gpu_operations_v1 WHERE operation_id=? OR provider_job_id=?
        """, (operation_id, provider_job_id)).fetchone():
            return "RECONCILE_ORIGINAL"
        if not strict_empty:
            self.reconcile_local_review(db)
        if db.execute("SELECT 1 FROM gpu_operations_v1 WHERE is_active=1").fetchone():
            return "GPU_BUSY"
        if not low_load_cpu and quiet_hours(self.clock(), timeout_seconds):
            return "QUIET_HOURS"
        if not cpu_only:
            reading = self.meter()
            if reading is None:
                return "GPU_UNKNOWN"
            if reading.free_mib < requested_mib + RESERVE_MIB:
                return "VRAM_LIMIT"
        now = self.clock()
        if not low_load_cpu and quiet_hours(now, timeout_seconds):
            return "QUIET_HOURS"
        if self.host is not None:
            if strict_empty:
                result = self.host.claim(self.db_uri, db, operation_id, provider_job_id, parent,
                                         "cpu" if cpu_only or low_load_cpu else "gpu", strict_empty=True)
            else:
                result = self.host.claim(self.db_uri, db, operation_id, provider_job_id, parent,
                                         "cpu" if cpu_only or low_load_cpu else "gpu")
            if result != "CLAIMED":
                return result
        db.execute("INSERT INTO gpu_operations_v1 VALUES (?, ?, ?, 1, NULL)",
                   (operation_id, provider_job_id, now + timeout_seconds))
        if parent is not None:
            db.execute("INSERT INTO gpu_reservation_parents_v1 VALUES (?, ?)", (operation_id, parent))
        return "CLAIMED"

    def resolve_terminal(self, operation_id: str, provider_job_id: str, outcome: str) -> bool:
        with closing(self.connect()) as db, db:
            return self.release(db, operation_id, provider_job_id, outcome)

    @staticmethod
    def release(db, operation_id, provider_job_id, outcome):
        if outcome not in {"COMPLETED", "FAILED", "CANCELLED", "REJECTED"}:
            raise ValueError("provider state is not confirmed terminal")
        changed = db.execute("""
            UPDATE gpu_operations_v1 SET is_active=0, outcome=?
            WHERE operation_id=? AND provider_job_id=? AND is_active=1
        """, (outcome, operation_id, provider_job_id))
        return changed.rowcount == 1


@contextmanager
def cpu_worker(data_dir, parent):
    """Admit a dedicated CPU worker and protect its subprocess tree on Windows."""
    from windows_process_job import attach_decoder_job

    host = configured_host()
    if host is None:
        attach_decoder_job()
        yield None
        return
    uri = (data_dir.resolve() / "receipts.sqlite3").as_uri()
    guard = GPUResourceGuard(uri, host=host)
    operation = str(uuid4())
    status = guard.admit_local_review(operation, parent, cpu_only=True)
    if status != "CLAIMED":
        yield status
        return
    if hasattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS"):
        import win32api
        import win32process
        win32process.SetPriorityClass(win32api.GetCurrentProcess(), subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    outcome = "FAILED"
    try:
        yield None
        outcome = "COMPLETED"
    finally:
        guard.resolve_terminal(operation, operation, outcome)
