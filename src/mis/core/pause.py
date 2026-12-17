"""Pausa global del procesamiento («voy a usar el PC un rato»).

Al pausar se congelan en el sitio los procesos hijo en marcha (Whisper, FFmpeg, el
detector de risas…) con su árbol de descendientes: dejan de usar CPU al instante y al
reanudar siguen exactamente donde estaban, sin perder trabajo. Las colas no empiezan
nada nuevo mientras dure la pausa y las tareas largas de Python (descargas, resúmenes
por bloques) esperan en el siguiente punto seguro con :func:`wait_if_paused`.

En Windows se usa ``NtSuspendProcess``/``NtResumeProcess`` sobre cada proceso del árbol
(enumerado con Toolhelp32). En Linux/macOS, ``SIGSTOP``/``SIGCONT`` al grupo de procesos.
"""

from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
from typing import Callable

log = logging.getLogger(__name__)

IS_WINDOWS = os.name == "nt"
_lock = threading.RLock()
_paused = threading.Event()
_procs: set[subprocess.Popen] = set()
_listeners: list[Callable[[bool], None]] = []


def is_paused() -> bool:
    return _paused.is_set()


def add_listener(fn: Callable[[bool], None]) -> None:
    _listeners.append(fn)


def remove_listener(fn: Callable[[bool], None]) -> None:
    if fn in _listeners:
        _listeners.remove(fn)


def register(proc: subprocess.Popen) -> None:
    with _lock:
        _procs.add(proc)
        if _paused.is_set():  # empezó justo al pausar: se congela también
            _suspend(proc)


def unregister(proc: subprocess.Popen) -> None:
    with _lock:
        _procs.discard(proc)


def pause() -> None:
    with _lock:
        if _paused.is_set():
            return
        _paused.set()
        for p in list(_procs):
            _suspend(p)
    log.info("Procesamiento en pausa (%d procesos congelados)", len(_procs))
    _notify(True)


def resume() -> None:
    with _lock:
        if not _paused.is_set():
            return
        _paused.clear()
        for p in list(_procs):
            _resume(p)
    log.info("Procesamiento reanudado")
    _notify(False)


def toggle() -> bool:
    (resume if is_paused() else pause)()
    return is_paused()


def wait_if_paused(cancel=None, poll: float = 0.3) -> None:
    """Bloquea mientras haya pausa. Sale antes si se cancela la tarea."""
    while _paused.is_set():
        if cancel is not None and getattr(cancel, "cancelled", False):
            return
        time.sleep(poll)


def _notify(paused: bool) -> None:
    for fn in list(_listeners):
        try:
            fn(paused)
        except Exception:  # noqa: BLE001
            log.exception("Aviso de pausa")


# --- congelar / reanudar un árbol de procesos ------------------------------------
def _suspend(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if IS_WINDOWS:
            for pid in _windows_tree(proc.pid):
                _nt_call("NtSuspendProcess", pid)
        else:
            import signal

            os.killpg(os.getpgid(proc.pid), signal.SIGSTOP)
    except Exception:  # noqa: BLE001 - mejor esfuerzo: si no se puede, sigue trabajando
        log.exception("No se ha podido pausar el proceso %s", proc.pid)


def _resume(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if IS_WINDOWS:
            for pid in _windows_tree(proc.pid):
                _nt_call("NtResumeProcess", pid)
        else:
            import signal

            os.killpg(os.getpgid(proc.pid), signal.SIGCONT)
    except Exception:  # noqa: BLE001
        log.exception("No se ha podido reanudar el proceso %s", proc.pid)


def _nt_call(name: str, pid: int) -> None:  # pragma: no cover - solo Windows
    import ctypes

    PROCESS_SUSPEND_RESUME = 0x0800
    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(PROCESS_SUSPEND_RESUME, False, pid)
    if not handle:
        return
    try:
        getattr(ctypes.windll.ntdll, name)(handle)
    finally:
        k32.CloseHandle(handle)


def _windows_tree(root: int) -> list[int]:  # pragma: no cover - solo Windows
    """``root`` y todos sus descendientes (p. ej. yt-dlp → ffmpeg)."""
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    k32 = ctypes.windll.kernel32
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    children: dict[int, list[int]] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            children.setdefault(entry.th32ParentProcessID, []).append(entry.th32ProcessID)
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    def created(pid: int) -> int | None:
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            c, e, kt, ut = (wintypes.FILETIME() for _ in range(4))
            if not k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut)):
                return None
            return (c.dwHighDateTime << 32) | c.dwLowDateTime
        finally:
            k32.CloseHandle(h)

    out, todo = [], [(root, created(root) or 0)]
    while todo:
        pid, born = todo.pop()
        if pid in out:
            continue
        out.append(pid)
        for child in children.get(pid, []):
            child_born = created(child)
            # Un hijo de verdad nace después que su padre: así no se toca un proceso ajeno
            # cuyo «padre» era un PID reutilizado.
            if child_born is not None and child_born >= born:
                todo.append((child, child_born))
    return out


__all__ = ["pause", "resume", "toggle", "is_paused", "wait_if_paused", "register", "unregister",
           "add_listener", "remove_listener"]
