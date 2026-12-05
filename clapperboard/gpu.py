"""Admission and measurements for the existing local GPU guard (MiB, device 0)."""
from contextlib import contextmanager
import ctypes
import errno
import json
import os
from pathlib import Path
import subprocess
import time

from clapperboard import headless
from clapperboard.produce import ProduceError, _lock_guard

# (free VRAM MiB, available physical RAM MiB), including host offload.
REQUIREMENTS = {
    "comfyui": (4096, 8192),
    "ace-step": (4096, 8192),
    "observe": (4096, 4096),
    "blender": (1024, 2048),
    "mesh": (4096, 8192),
    "basalt-endpoint": (128, 512),  # Incremental request to a loaded model.
}
DEFAULT_WAIT = 900


def requirements(engine):
    if engine == "basalt":
        from clapperboard.ai_review import BASALT_ENGINE_ARGS as args

        def number(flag):
            return int(args[args.index(flag) + 1])

        return (number("--vram-reserve-mib") + 1024,
                number("--resident-budget-gib") * 1024 + number("--ram-reserve-mib"))
    return REQUIREMENTS[engine]


class GPUQueueTimeout(ProduceError):
    def __init__(self, reason, detail, wait_s):
        self.reason, self.detail, self.wait_s = reason, detail, wait_s
        super().__init__(f"GPU lease is {detail}; queue timed out after {wait_s:.3f}s ({reason})")


def device_fingerprint():
    """Identify the driver and visible device ordering without starting CUDA."""
    try:
        report = subprocess.run(["nvidia-smi", "--query-gpu=index,uuid,driver_version",
                                 "--format=csv,noheader,nounits"], check=True, capture_output=True,
                                encoding="ascii", timeout=3, **headless.options())
        rows = [tuple(value.strip() for value in line.split(",")) for line in report.stdout.splitlines()]
        if not rows or not all(len(row) == 3 and row[0].isdigit() and row[1].startswith("GPU-")
                               and row[2][:1].isdigit() for row in rows):
            return None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return {"devices": sorted(rows), "visibility": [os.getenv(name) for name in
            ("CUDA_VISIBLE_DEVICES", "NVIDIA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER")]}


def _busy_detail(guard):
    pids = set()
    try:
        if os.name == "nt":
            from clapperboard._win_job import guard_processes
            pids = guard_processes(guard) - {os.getpid()}
        else:
            stat = os.fstat(guard.fileno())
            key = f"{os.major(stat.st_dev):02x}:{os.minor(stat.st_dev):02x}:{stat.st_ino}"
            pids = {int(fields[4]) for line in Path("/proc/locks").read_text().splitlines()
                    if len(fields := line.split()) > 5 and fields[5] == key}
        guard.seek(2)
        record = json.loads(guard.read(256))
        if record["guard_pid"] in pids:
            return (f"busy (holder {record['engine']}, supervisor PID {record['guard_pid']}, "
                    f"requester PID {record['requester_pid']})")
    except (OSError, KeyError, TypeError, ValueError):
        pass
    if pids:
        return "busy (guard open by PID " + ", ".join(map(str, sorted(pids))) + ")"
    return "busy (holder PID unavailable)"


def memory_sample():
    if os.name == "nt":
        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
                (name, ctypes.c_uint64) for name in (
                    "total", "available", "total_page", "available_page", "total_virtual",
                    "available_virtual", "available_extended")]
        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise ctypes.WinError()
        ram_total, ram_free = status.total >> 20, status.available >> 20
    else:
        rows = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        ram_total, ram_free = (int(rows[k].split()[0]) // 1024 for k in ("MemTotal", "MemAvailable"))
    report = subprocess.run(["nvidia-smi", "--id=0", "--query-gpu=memory.free,memory.used",
                             "--format=csv,noheader,nounits"], check=True, capture_output=True,
                            encoding="ascii", timeout=3, **headless.options())
    free, used = map(int, report.stdout.strip().split(","))
    return {"vram_free_mib": free, "vram_used_mib": used,
            "ram_free_mib": ram_free, "ram_used_mib": ram_total - ram_free}


@contextmanager
def admit(path, engine, limits, timeout, stopped, on_wait=None, *, requester_pid=None):
    start = time.monotonic()
    previous = None
    if os.name == "nt":
        from clapperboard._win_job import reserve_guard
    else:
        reserve_guard = _lock_guard
    while not stopped.is_set():
        with Path(path).open("a+b") as guard:
            try:
                reserve_guard(guard)
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                reason, detail = "busy", _busy_detail(guard)
            else:
                try:
                    sample = memory_sample()
                except (OSError, ValueError, subprocess.SubprocessError, KeyError) as exc:
                    reason, detail = "probe", f"waiting for memory telemetry ({exc})"
                else:
                    for name, need in zip(("vram", "ram"), limits):
                        free = sample[f"{name}_free_mib"]
                        if free < need:
                            reason, detail = name, f"waiting for {name.upper()} ({free} MiB free, {need} MiB required)"
                            break
                    else:
                        # The two lock bytes fence the tree. Keep a fixed-size record
                        # beyond them without truncating or replacing the guard inode.
                        record = {"engine": engine, "guard_pid": os.getpid(),
                                  "requester_pid": requester_pid or os.getpid()}
                        with Path(path).open("r+b", buffering=0) as info:
                            info.seek(2)
                            info.write(json.dumps(record).encode("ascii").ljust(256))
                            try:
                                yield time.monotonic() - start, sample
                            finally:
                                info.seek(2)
                                info.write(b" " * 256)
                        return
        elapsed = time.monotonic() - start
        state = (reason, detail if reason == "busy" else None)
        if previous != state:
            if on_wait:
                on_wait({"reason": reason, "detail": detail, "wait_s": round(elapsed, 3)})
            previous = state
        if elapsed >= timeout:
            raise GPUQueueTimeout(reason, detail, elapsed)
        stopped.wait(min(0.5, timeout - elapsed))
    raise BrokenPipeError("Lease requester exited")


def gpu_lease(engine, *, timeout=DEFAULT_WAIT, vram_mib=None, ram_mib=None, metrics=None, on_wait=None):
    """Compatibility spelling for an engine session under the shared GPU guard."""
    from clapperboard.gpu_process import guarded_process
    return guarded_process(engine=engine, timeout=timeout, vram_mib=vram_mib,
                           ram_mib=ram_mib, metrics=metrics, on_wait=on_wait)
