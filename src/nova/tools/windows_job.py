"""Windows kill-on-close job for owned foreground process trees."""
import ctypes
from ctypes import wintypes as W


class _Accounting(ctypes.Structure):
    _fields_ = [
        ('TotalUserTime', ctypes.c_longlong),
        ('TotalKernelTime', ctypes.c_longlong),
        ('ThisPeriodTotalUserTime', ctypes.c_longlong),
        ('ThisPeriodTotalKernelTime', ctypes.c_longlong),
        ('TotalPageFaultCount', W.DWORD),
        ('TotalProcesses', W.DWORD),
        ('ActiveProcesses', W.DWORD),
        ('TotalTerminatedProcesses', W.DWORD),
    ]


class WindowsJob:
    def __init__(self):
        class IO(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in (
                'ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount',
                'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]

        class Basic(ctypes.Structure):
            _fields_ = [('ProcessTime', ctypes.c_longlong), ('JobTime', ctypes.c_longlong),
                        ('Flags', W.DWORD), ('MinWorking', ctypes.c_size_t),
                        ('MaxWorking', ctypes.c_size_t), ('Active', W.DWORD),
                        ('Affinity', ctypes.c_size_t), ('Priority', W.DWORD),
                        ('Scheduling', W.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [('Basic', Basic), ('IO', IO),
                        ('ProcessMemory', ctypes.c_size_t), ('JobMemory', ctypes.c_size_t),
                        ('PeakProcess', ctypes.c_size_t), ('PeakJob', ctypes.c_size_t)]

        self.api = ctypes.WinDLL('kernel32', use_last_error=True)
        for name, restype, args in [
            ('CreateJobObjectW', W.HANDLE, [ctypes.c_void_p, W.LPCWSTR]),
            ('SetInformationJobObject', W.BOOL, [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD]),
            ('QueryInformationJobObject', W.BOOL, [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD, ctypes.c_void_p]),
            ('TerminateJobObject', W.BOOL, [W.HANDLE, W.UINT]),
            ('OpenProcess', W.HANDLE, [W.DWORD, W.BOOL, W.DWORD]),
            ('AssignProcessToJobObject', W.BOOL, [W.HANDLE, W.HANDLE]),
            ('CloseHandle', W.BOOL, [W.HANDLE])]:
            fn = getattr(self.api, name)
            fn.restype, fn.argtypes = restype, args
        self.assigned = False
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        info = Extended()
        info.Basic.Flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.api.SetInformationJobObject(self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def assign(self, pid):
        process = self.api.OpenProcess(0x0100 | 0x0001, False, pid)
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not self.api.AssignProcessToJobObject(self.handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
            self.assigned = True
        finally:
            self.api.CloseHandle(process)

    def active_processes(self) -> int | None:
        if not self.handle:
            return None
        acct = _Accounting()
        if not self.api.QueryInformationJobObject(self.handle, 1, ctypes.byref(acct), ctypes.sizeof(acct), None):
            return None
        return int(acct.ActiveProcesses)

    def terminate(self, exit_code: int = 1) -> bool:
        if not self.handle:
            return False
        return bool(self.api.TerminateJobObject(self.handle, int(exit_code)))

    def close(self) -> bool:
        if not self.handle:
            return True
        handle = self.handle
        self.handle = None
        return bool(self.api.CloseHandle(handle))
