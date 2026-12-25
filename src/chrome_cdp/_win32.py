"""Windows process queries for Chrome supervision."""

from __future__ import annotations

import contextlib
import ctypes as ct
import sys
from collections.abc import Iterator
from ctypes import wintypes as wt

if sys.platform != "win32":
    raise ImportError("Windows process queries require Windows")


class _ProcessEntry(ct.Structure):
    _fields_ = [
        ("size", wt.DWORD),
        ("usage", wt.DWORD),
        ("pid", wt.DWORD),
        ("heap", ct.c_size_t),
        ("module", wt.DWORD),
        ("threads", wt.DWORD),
        ("parent", wt.DWORD),
        ("priority", wt.LONG),
        ("flags", wt.DWORD),
        ("exe", wt.WCHAR * 260),
    ]


class _MemoryCounters(ct.Structure):
    _fields_ = [
        ("size", wt.DWORD),
        ("faults", wt.DWORD),
        ("peak", ct.c_size_t),
        ("working_set", ct.c_size_t),
        ("pool_and_pagefile", ct.c_size_t * 6),
    ]


class _UnicodeString(ct.Structure):
    _fields_ = [("length", wt.USHORT), ("capacity", wt.USHORT), ("buffer", ct.c_void_p)]


_kernel = ct.WinDLL("kernel32", use_last_error=True)
_kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_kernel.OpenProcess.restype = wt.HANDLE
_kernel.CloseHandle.argtypes = [wt.HANDLE]
_kernel.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
_kernel.WaitForSingleObject.restype = wt.DWORD
_kernel.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
_kernel.CreateToolhelp32Snapshot.restype = wt.HANDLE
_kernel.Process32FirstW.argtypes = _kernel.Process32NextW.argtypes = [
    wt.HANDLE,
    ct.POINTER(_ProcessEntry),
]
_kernel.K32GetProcessMemoryInfo.argtypes = [wt.HANDLE, ct.POINTER(_MemoryCounters), wt.DWORD]
_kernel.LocalFree.argtypes = [wt.HLOCAL]
_kernel.LocalFree.restype = wt.HLOCAL
_parse = ct.WinDLL("shell32").CommandLineToArgvW
_parse.argtypes = [wt.LPCWSTR, ct.POINTER(ct.c_int)]
_parse.restype = ct.POINTER(wt.LPWSTR)
_query = getattr(ct.WinDLL("ntdll"), "NtQueryInformationProcess", None)
if _query is not None:
    _query.argtypes = [wt.HANDLE, wt.ULONG, ct.c_void_p, wt.ULONG, ct.POINTER(wt.ULONG)]
    _query.restype = wt.LONG
_QUERY_LIMITED = 0x1000
_SYNCHRONIZE = 0x00100000


@contextlib.contextmanager
def process_handle(pid: int, access: int = _SYNCHRONIZE) -> Iterator[int | None]:
    """Hold a reference to the same process throughout a query or shutdown."""
    handle = _kernel.OpenProcess(access, False, pid)
    try:
        yield handle
    finally:
        if handle:
            _kernel.CloseHandle(handle)


def alive(pid: int) -> bool:
    with process_handle(pid) as handle:
        if not handle:
            return ct.get_last_error() == 5  # Access denied isn't proof of exit.
        return bool(_kernel.WaitForSingleObject(handle, 0) == 258)  # WAIT_TIMEOUT


def command_line(pid: int) -> str | None:
    """Use ProcessCommandLineInformation when available. Fall back to CIM on failure."""
    if _query is None:
        return None
    with process_handle(pid, _QUERY_LIMITED) as handle:
        if not handle:
            return None
        # A UNICODE_STRING has a 16-bit byte count. Only read data in our own buffer.
        raw = ct.create_string_buffer(ct.sizeof(_UnicodeString) + 65536)
        used = wt.ULONG()
        if _query(handle, 60, raw, ct.sizeof(raw), ct.byref(used)) != 0:
            return None
        value = _UnicodeString.from_buffer(raw)
        start = (value.buffer or 0) - ct.addressof(raw)
        end = start + value.length
        if value.length % 2 or not (
            ct.sizeof(value) <= start < end <= used.value <= ct.sizeof(raw)
        ):
            return None
        return raw.raw[start:end].decode("utf-16-le", errors="surrogatepass")


def argv(command: str) -> list[str]:
    count = ct.c_int()
    args = _parse(command, ct.byref(count))
    if not args:
        return []
    try:
        return [args[i] for i in range(count.value)]
    finally:
        _kernel.LocalFree(args)


def descendants(pid: int) -> set[int] | None:
    """Collect descendants even if the parent exited before the snapshot."""
    snapshot = _kernel.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snapshot == wt.HANDLE(-1).value:
        return None
    children: dict[int, list[int]] = {}
    try:
        entry = _ProcessEntry()
        entry.size = ct.sizeof(entry)
        more = _kernel.Process32FirstW(snapshot, ct.byref(entry))
        while more:
            children.setdefault(entry.parent, []).append(entry.pid)
            more = _kernel.Process32NextW(snapshot, ct.byref(entry))
        if ct.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            return None
    finally:
        _kernel.CloseHandle(snapshot)
    seen = {pid}
    pending = [pid]
    while pending:
        for child in children.get(pending.pop(), ()):
            if child not in seen:
                pending.append(child)
                seen.add(child)
    return seen - {pid}


def tree_rss_kb(pid: int) -> int | None:
    children = descendants(pid)
    if children is None:
        return None
    total = 0
    counters = _MemoryCounters()
    counters.size = ct.sizeof(counters)
    for member in (pid, *children):
        with process_handle(member, _QUERY_LIMITED) as handle:
            if not handle:
                if member == pid or alive(member):
                    return None
                continue
            if not _kernel.K32GetProcessMemoryInfo(handle, ct.byref(counters), counters.size):
                return None
            total += counters.working_set
    return total // 1024
