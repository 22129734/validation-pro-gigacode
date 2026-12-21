"""Memory limit applied inside the PDF worker before it reads document bytes."""

import os


_MEMORY_BYTES = 512 * 1024**2


def limit_worker_memory():
    if os.name == "nt":
        _limit_windows()
    else:
        import resource

        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        limit = min(hard, _MEMORY_BYTES) if hard != resource.RLIM_INFINITY else _MEMORY_BYTES
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))


def _limit_windows():
    import ctypes as ct
    from ctypes import wintypes as w

    class BasicLimits(ct.Structure):
        _fields_ = [
            ("process_time", ct.c_longlong), ("job_time", ct.c_longlong),
            ("flags", w.DWORD), ("min_working_set", ct.c_size_t),
            ("max_working_set", ct.c_size_t), ("active_processes", w.DWORD),
            ("affinity", ct.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD),
        ]

    class ExtendedLimits(ct.Structure):
        _fields_ = [
            ("basic", BasicLimits), ("io_counters", ct.c_ulonglong * 6),
            ("process_memory", ct.c_size_t), ("job_memory", ct.c_size_t),
            ("peak_process_memory", ct.c_size_t), ("peak_job_memory", ct.c_size_t),
        ]

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ct.c_void_p, w.LPCWSTR]
    kernel.CreateJobObjectW.restype = w.HANDLE
    kernel.SetInformationJobObject.argtypes = [w.HANDLE, ct.c_int, ct.c_void_p, w.DWORD]
    kernel.SetInformationJobObject.restype = w.BOOL
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    kernel.AssignProcessToJobObject.restype = w.BOOL
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.CloseHandle.restype = w.BOOL

    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ct.WinError(ct.get_last_error())
    try:
        limits = ExtendedLimits()
        limits.basic.flags = 0x0108  # PROCESS_MEMORY | ACTIVE_PROCESS
        limits.basic.active_processes = 1
        limits.process_memory = _MEMORY_BYTES
        if not kernel.SetInformationJobObject(job, 9, ct.byref(limits), ct.sizeof(limits)):
            raise ct.WinError(ct.get_last_error())
        if not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
            raise ct.WinError(ct.get_last_error())
    finally:
        kernel.CloseHandle(job)
