"""Ejecución segura y cancelable de procesos externos.

- Siempre con lista de argumentos (sin shell), por lo que rutas con espacios,
  acentos o comillas no permiten inyección de órdenes.
- Salida leída línea a línea en hilos separados (stdout y stderr) para no
  bloquear y para poder informar del progreso.
- Cancelación: se termina el árbol de procesos completo (yt-dlp lanza FFmpeg,
  por ejemplo). En Windows se usa ``taskkill /T /F``.
- En Windows se evita que aparezca una consola (CREATE_NO_WINDOW).
"""

from __future__ import annotations
from mis.i18n import tr

import collections
import logging
import os
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from mis.core.cancel import CancelToken
from mis.core.errors import CancelledError, DependencyError

log = logging.getLogger(__name__)

IS_WINDOWS = sys.platform.startswith("win")
CREATE_NO_WINDOW = 0x08000000

LineCallback = Callable[[str], None]


@dataclass
class ProcessResult:
    returncode: int
    stdout_tail: list[str] = field(default_factory=list)
    stderr_tail: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    def stderr_text(self) -> str:
        return "\n".join(self.stderr_tail)


def popen_kwargs() -> dict:
    kwargs: dict = {}
    if IS_WINDOWS:
        kwargs["creationflags"] = CREATE_NO_WINDOW
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        kwargs["startupinfo"] = si
    else:
        kwargs["start_new_session"] = True
    return kwargs


def child_env(extra: Mapping[str, str] | None = None, path_prepend: Iterable[str | Path] = ()) -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    prepend = [str(p) for p in path_prepend if p]
    if prepend:
        env["PATH"] = os.pathsep.join(prepend + [env.get("PATH", "")])
    if extra:
        env.update(extra)
    return env


def kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if IS_WINDOWS:
            # taskkill /T se lleva también los hijos, pero puede fallar sin avisar (proceso
            # recién creado, por ejemplo). Si sigue vivo, TerminateProcess directo: si no,
            # quien lee su salida se queda esperando para siempre.
            res = subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=15,
                **popen_kwargs(),
            )
            if res is not None and getattr(res, "returncode", 0):
                log.warning("taskkill %s → %s: %s", proc.pid, res.returncode,
                            (res.stdout or b"").decode("cp850", "replace").strip()[-300:])
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                log.warning("taskkill no ha cerrado %s; se termina directamente", proc.pid)
                proc.kill()
                try:
                    proc.wait(timeout=5)  # TerminateProcess no es instantáneo
                except subprocess.TimeoutExpired:
                    log.warning("El proceso %s no termina", proc.pid)
        else:
            import signal

            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                os.killpg(os.getpgid(proc.pid), signal.SIGCONT)  # si estaba en pausa, que reciba la señal
            except ProcessLookupError:
                return
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:  # pragma: no cover - mejor esfuerzo
        log.exception("No se pudo terminar el proceso %s", proc.pid)
        proc.kill()


def read_rest(stream, timeout: float = 5.0) -> bytes:
    """Lo que quede en una tubería de un proceso ya terminado, sin esperar para siempre.

    Si el proceso era un lanzador (los «shims» de Chocolatey o Scoop arrancan el ffmpeg
    real como hijo) y el hijo sigue vivo con la tubería abierta, ``read()`` no acabaría
    nunca. Se lee en un hilo aparte y, pasado ``timeout``, se abandona.
    """
    if stream is None:
        return b""
    out: list[bytes] = []
    t = threading.Thread(target=lambda: out.append(stream.read()), daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        log.warning("La salida del proceso sigue abierta tras cerrarlo; se deja de leer")
        return b""
    return out[0] if out else b""


def run_process(
    args: Sequence[str | Path],
    *,
    on_stdout: LineCallback | None = None,
    on_stderr: LineCallback | None = None,
    cancel: CancelToken | None = None,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    tail: int = 60,
    tool_name: str | None = None,
) -> ProcessResult:
    """Ejecuta ``args`` y devuelve el resultado. Lanza CancelledError si se cancela."""
    argv = [str(a) for a in args]
    name = tool_name or Path(argv[0]).name
    log.debug("Ejecutando: %s", argv)
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(cwd) if cwd else None,
            env=dict(env) if env is not None else child_env(),
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **popen_kwargs(),
        )
    except FileNotFoundError as exc:
        raise DependencyError(
            tr("No se encuentra el programa «{name}».", name = name),
            hint=tr("Revisa la ruta en Ajustes › Herramientas o ejecuta el Diagnóstico."),
            detail=str(exc),
        ) from exc
    except PermissionError as exc:
        raise DependencyError(
            tr("No se puede ejecutar «{name}» (permiso denegado).", name = name),
            hint=tr("Comprueba que la ruta apunta a un ejecutable y que tienes permisos."),
            detail=str(exc),
        ) from exc

    from mis.core import pause

    pause.register(proc)  # «Pausar» congela este proceso con sus hijos
    out_tail: collections.deque[str] = collections.deque(maxlen=tail)
    err_tail: collections.deque[str] = collections.deque(maxlen=tail)

    def pump(stream, store, callback):
        try:
            for raw in stream:
                line = raw.rstrip("\r\n")
                # Algunas herramientas usan \r para refrescar la misma línea.
                for part in line.split("\r"):
                    if not part:
                        continue
                    store.append(part)
                    if callback:
                        try:
                            callback(part)
                        except Exception:  # un callback no debe matar la lectura
                            log.exception("Error en callback de salida")
        finally:
            stream.close()

    threads = [
        threading.Thread(target=pump, args=(proc.stdout, out_tail, on_stdout), daemon=True),
        threading.Thread(target=pump, args=(proc.stderr, err_tail, on_stderr), daemon=True),
    ]
    for t in threads:
        t.start()

    cancelled = False
    while True:
        try:
            proc.wait(timeout=0.2)
            break
        except subprocess.TimeoutExpired:
            if cancel is not None and cancel.cancelled:
                cancelled = True
                kill_tree(proc)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:  # pragma: no cover
                    proc.kill()
                break
    pause.unregister(proc)
    for t in threads:
        t.join(timeout=5)
    if cancelled:
        raise CancelledError()
    return ProcessResult(proc.returncode, list(out_tail), list(err_tail))


def run_quick(args: Sequence[str | Path], timeout: float = 20, env: Mapping[str, str] | None = None) -> ProcessResult:
    """Ejecución corta (detección de versiones). No lanza excepción si falta el programa."""
    try:
        cp = subprocess.run(
            [str(a) for a in args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=dict(env) if env is not None else child_env(),
            stdin=subprocess.DEVNULL,
            **popen_kwargs(),
        )
    except (FileNotFoundError, PermissionError, OSError) as exc:
        return ProcessResult(127, [], [str(exc)])
    except subprocess.TimeoutExpired:
        return ProcessResult(124, [], ["Tiempo de espera agotado"])
    return ProcessResult(cp.returncode, cp.stdout.splitlines(), cp.stderr.splitlines())
