"""Windows job object used by the GPU lease owner."""
import ctypes as c
from ctypes import wintypes as w
from concurrent.futures import Future
from contextlib import contextmanager
import msvcrt
from threading import Thread
import time


class _Limits(c.Structure):
    _fields_ = [("process_time", c.c_int64), ("job_time", c.c_int64), ("flags", w.DWORD),
                ("min_working_set", c.c_size_t), ("max_working_set", c.c_size_t),
                ("process_limit", w.DWORD), ("affinity", c.c_size_t),
                ("priority", w.DWORD), ("scheduling", w.DWORD)]


class _ExtendedLimits(c.Structure):
    _fields_ = [("basic", _Limits), ("io", c.c_uint64 * 6), ("memory", c.c_size_t * 4)]


class _Accounting(c.Structure):
    _fields_ = [("times", c.c_int64 * 4), ("page_faults", w.DWORD), ("total_processes", w.DWORD),
                ("active_processes", w.DWORD), ("terminated_processes", w.DWORD)]


kernel = c.WinDLL("kernel32", use_last_error=True)


def _api(name, result, *arguments):
    function = getattr(kernel, name)
    function.restype = result
    function.argtypes = arguments
    return function


_create = _api("CreateJobObjectW", w.HANDLE, c.c_void_p, w.LPCWSTR)
_open_job = _api("OpenJobObjectW", w.HANDLE, w.DWORD, w.BOOL, w.LPCWSTR)
_set = _api("SetInformationJobObject", w.BOOL, w.HANDLE, c.c_int, c.c_void_p, w.DWORD)
_query = _api("QueryInformationJobObject", w.BOOL, w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.c_void_p)
_open = _api("OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
_assign = _api("AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
_terminate = _api("TerminateJobObject", w.BOOL, w.HANDLE, w.UINT)
_close = _api("CloseHandle", w.BOOL, w.HANDLE)
_wait = _api("WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
_in_job = _api("IsProcessInJob", w.BOOL, w.HANDLE, w.HANDLE, c.POINTER(w.BOOL))


class _Overlapped(c.Structure):
    _fields_ = [("internal", c.c_size_t), ("internal_high", c.c_size_t),
                ("offset", w.DWORD), ("offset_high", w.DWORD), ("event", w.HANDLE)]


_lock_file = _api("LockFileEx", w.BOOL, w.HANDLE, w.DWORD, w.DWORD, w.DWORD, w.DWORD, c.POINTER(_Overlapped))


def guard_processes(guard):
    """Return the PIDs with open handles to this guard, including recovery handles."""
    # FileProcessIdsUsingFileInformation (47) returns a count and pointer-sized PIDs.
    class ProcessIds(c.Structure):
        _fields_ = [("count", w.ULONG), ("pids", c.c_size_t * 1)]

    query = c.WinDLL("ntdll").NtQueryInformationFile
    query.argtypes = [w.HANDLE, c.c_void_p, c.c_void_p, w.ULONG, c.c_int]
    query.restype = c.c_long
    status = (c.c_size_t * 2)()
    size = 256
    while size <= 65536:
        buf = c.create_string_buffer(size)
        result = query(msvcrt.get_osfhandle(guard.fileno()), status, buf, size, 47)
        if result == 0:
            count = ProcessIds.from_buffer(buf).count
            return set((c.c_size_t * count).from_buffer(buf, ProcessIds.pids.offset))
        if result & 0xffffffff not in (0xc0000004, 0x80000005, 0xc0000023):
            break
        size *= 2
    return set()


def _share_guard(guard):
    # Shared locks on byte zero exclude every legacy exclusive GPU guard.
    if not _lock_file(msvcrt.get_osfhandle(guard.fileno()), 1, 0, 1, 0, c.byref(_Overlapped())):
        raise c.WinError(c.get_last_error())


def reserve_guard(guard):
    # Serialize admissions on byte one while converting byte zero to shared ownership.
    guard.seek(1)
    msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
    guard.seek(0)
    msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
    guard.seek(0)
    msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)
    _share_guard(guard)


@contextmanager
def recover_on_owner_exit(owner, path, job_name):
    # The requester and supervisor hold the same job and lock byte. Whichever
    # survives a hard stop drains the job before releasing its share.
    with ProcessJob(job_name, existing=True) as job, open(path, "a+b") as guard:
        _share_guard(guard)
        drained = Future()

        def drain():
            try:
                owner.wait()
                job.stop()
                guard.close()
            except BaseException as exc:
                drained.set_exception(exc)
            else:
                drained.set_result(None)

        Thread(target=drain, name="GPU job recovery", daemon=True).start()
        try:
            yield
        finally:
            owner.stdin.close()
            drained.result()


def watch_parent(pid, stopped):
    # The process handle refers to this process instance even if its PID is reused.
    parent = _open(0x100000, False, pid)  # SYNCHRONIZE
    if not parent:
        stopped.set()
        return
    try:
        while not stopped.is_set():
            if _wait(parent, 250) != 0x102:  # WAIT_TIMEOUT
                stopped.set()
                return
    finally:
        _close(parent)


class ProcessJob:
    def __init__(self, name=None, *, existing=False, kill_on_close=True):
        self.name = name
        self.existing = existing
        self._close_flag = 0x2000 if kill_on_close else 0  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE

    def __enter__(self):
        # SET_ATTRIBUTES | QUERY | TERMINATE for the requester's recovery handle.
        self.handle = _open_job(0xE, False, self.name) if self.existing else _create(None, self.name)
        if not self.handle:
            raise c.WinError(c.get_last_error())
        if self.existing or not self._close_flag:
            return self
        limits = _ExtendedLimits()
        limits.basic.flags = self._close_flag
        if not _set(self.handle, 9, c.byref(limits), c.sizeof(limits)):
            error = c.WinError(c.get_last_error())
            _close(self.handle)
            raise error
        return self

    def __exit__(self, *exc):
        _close(self.handle)

    def assign(self, pid):
        process = _open(0x101, False, pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if not process:
            raise c.WinError(c.get_last_error())
        try:
            if not _assign(self.handle, process):
                raise c.WinError(c.get_last_error())
        finally:
            _close(process)

    def _members(self):
        capacity = 16
        while True:
            class ProcessIds(c.Structure):
                _fields_ = [("assigned", w.DWORD), ("count", w.DWORD), ("ids", c.c_size_t * capacity)]
            members = ProcessIds()
            if _query(self.handle, 3, c.byref(members), c.sizeof(members), None):
                return members.ids[:members.count]
            if c.get_last_error() != 234:  # ERROR_MORE_DATA
                raise c.WinError(c.get_last_error())
            capacity = max(2 * capacity, members.assigned)

    def stop(self):
        # Stop forks, then pin each process instance. Accounting may reach zero
        # before the process handles signal that teardown has completed.
        limits = _ExtendedLimits()
        limits.basic.flags = self._close_flag | 0x8  # JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        limits.basic.process_limit = 1
        if not _set(self.handle, 9, c.byref(limits), c.sizeof(limits)):
            raise c.WinError(c.get_last_error())
        handles = []
        try:
            for pid in self._members():
                process = _open(0x101000, False, pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
                if not process:
                    if c.get_last_error() == 87:  # Already exited.
                        continue
                    raise c.WinError(c.get_last_error())
                handles.append(process)
                member = w.BOOL()
                if not _in_job(process, self.handle, c.byref(member)):
                    raise c.WinError(c.get_last_error())
                if not member.value:  # PID has already been reused.
                    _close(handles.pop())
            self._terminate_all()
            for process in handles:
                if _wait(process, 0xFFFFFFFF) != 0:
                    raise c.WinError(c.get_last_error())
        finally:
            for process in handles:
                _close(process)

    def _terminate_all(self):
        if not _terminate(self.handle, 1):
            raise c.WinError(c.get_last_error())
        info = _Accounting()
        while True:
            if not _query(self.handle, 1, c.byref(info), c.sizeof(info), None):
                raise c.WinError(c.get_last_error())
            if not info.active_processes:
                return
            time.sleep(0.02)
