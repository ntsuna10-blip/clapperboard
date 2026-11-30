"""Own Windows decoder descendants for the lifetime of a one-shot verifier process."""
import ctypes
from ctypes import wintypes
import os


def decoder_job_gone(operation):
    if os.name != "nt":
        return False
    import pywintypes
    import win32job

    try:
        job = win32job.OpenJobObject(4, False, "Global\\LS4Review-" + operation)
    except pywintypes.error as error:
        if error.winerror == 2:
            return True
        return False
    try:
        status = win32job.QueryInformationJobObject(job, win32job.JobObjectBasicAccountingInformation)
        return status["ActiveProcesses"] == 0
    except pywintypes.error:
        return False
    finally:
        job.Close()


def decoder_job_only_self(operation):
    """Confirm that the verifier is the only remaining process in its job."""
    if os.name != "nt":
        return False
    import pywintypes
    import win32job
    try:
        job = win32job.OpenJobObject(4, False, "Global\\LS4Review-" + operation)
    except pywintypes.error:
        return False
    try:
        status = win32job.QueryInformationJobObject(job, win32job.JobObjectBasicAccountingInformation)
        return status["ActiveProcesses"] == 1
    except pywintypes.error:
        return False
    finally:
        job.Close()


class BasicLimits(ctypes.Structure):
    _fields_ = [
        ("per_process_time", ctypes.c_int64), ("per_job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
        ("minimum_working_set", ctypes.c_size_t), ("maximum_working_set", ctypes.c_size_t),
        ("active_process_limit", wintypes.DWORD), ("affinity", ctypes.c_size_t),
        ("priority_class", wintypes.DWORD), ("scheduling_class", wintypes.DWORD),
    ]


class ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("basic", BasicLimits), ("io_counters", ctypes.c_uint64 * 6),
        ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
    ]


def attach_decoder_job(name=None):
    """Call only from the one-shot verifier before it can start descendants."""
    if os.name != "nt":
        return
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    job = kernel.CreateJobObjectW(None, name)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = ExtendedLimits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            or not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())):
        code = ctypes.get_last_error()
        kernel.CloseHandle(job)
        raise ctypes.WinError(code)
    # This handle is non-inheritable. Windows closes it on normal or abnormal verifier exit.
