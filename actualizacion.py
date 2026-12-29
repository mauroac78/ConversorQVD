"""Busca versiones nuevas de ConversorQVD en GitHub y actualiza la versión portable.

Flujo: `fetch_latest` consulta el último release publicado; `download_asset` baja el ZIP y comprueba su
SHA-256 contra el que informa GitHub; `prepare_update` lo descomprime y valida; `launch_updater` deja
corriendo un script de PowerShell que espera a que la aplicación se cierre, reemplaza la carpeta del
programa (guardando antes una copia para restaurarla si algo falla) y la vuelve a abrir. El resultado
queda en `RESULT_FILE`, que la aplicación lee al volver a abrirse.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

REPO = "mauroac78/ConversorQVD"
RELEASES_API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
ASSET_PATTERN = re.compile(r"^ConversorQVD-(\d+\.\d+\.\d+)-portable-win64\.zip$")
EXE_NAME = "ConversorQVD.exe"
GUIDE_NAME = "Guia_de_uso_ConversorQVD.html"
WORK_DIR = Path(tempfile.gettempdir()) / "ConversorQVD_actualizacion"
RESULT_FILE = Path(tempfile.gettempdir()) / "ConversorQVD_actualizacion.json"
LOG_FILE = Path(tempfile.gettempdir()) / "ConversorQVD_actualizacion.log"
USER_AGENT = "ConversorQVD-actualizador"


class UpdateError(Exception):
    """Problema explicable en palabras de la persona usuaria."""


@dataclass
class ReleaseInfo:
    version: str
    notes: str
    page_url: str
    asset_name: str
    asset_url: str
    size: int
    sha256: str


def parse_version(text: str) -> tuple[int, ...]:
    """'v0.3.1' o '0.3.1' -> (0, 3, 1)."""
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    if match is None:
        raise UpdateError(f"No se reconoce el número de versión «{text}».")
    return tuple(int(x) for x in match.groups())


def is_newer(remote: str, local: str) -> bool:
    return parse_version(remote) > parse_version(local)


def release_from_json(data: dict) -> ReleaseInfo:
    """Elige el ZIP portable del release y su SHA-256; falla si falta alguno de los dos o si el ZIP es de otra versión."""
    for asset in data.get("assets", []):
        name = ASSET_PATTERN.match(asset.get("name", ""))
        if name:
            announced = ".".join(map(str, parse_version(data.get("tag_name", ""))))
            if name[1] != announced:
                raise UpdateError(
                    f"La versión publicada es la {announced}, pero su archivo es de la {name[1]}. No se instala nada."
                )
            digest = asset.get("digest") or ""
            if not digest.startswith("sha256:"):
                raise UpdateError("GitHub no informa el SHA-256 del archivo: no se puede comprobar la descarga.")
            return ReleaseInfo(
                version=announced,
                notes=data.get("body") or "",
                page_url=data.get("html_url") or RELEASES_PAGE,
                asset_name=asset["name"],
                asset_url=asset["browser_download_url"],
                size=int(asset.get("size") or 0),
                sha256=digest.split(":", 1)[1].lower(),
            )
    raise UpdateError("La última versión publicada no tiene el ZIP portable para Windows.")


def fetch_latest(timeout: float = 15.0) -> ReleaseInfo:
    request = urllib.request.Request(
        RELEASES_API, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.load(response)
    except OSError as exc:
        raise UpdateError(f"No se pudo consultar GitHub. Revisá la conexión a internet. ({exc})") from exc
    except ValueError as exc:
        raise UpdateError("GitHub respondió algo que no se pudo leer.") from exc
    return release_from_json(data)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def latest_version(timeout: float = 8.0) -> str:
    """Número de la última versión publicada, o '' si no se pudo saber. Es la consulta que se hace al abrir.

    Lee a dónde lleva la página de la última versión. No usa la API: GitHub la limita por hora y por conexión, y en una
    red de trabajo todas las PC comparten la misma.
    """
    request = urllib.request.Request(RELEASES_PAGE, headers={"User-Agent": USER_AGENT}, method="HEAD")
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout) as response:
            target = response.headers.get("Location")
    except urllib.error.HTTPError as exc:  # sin seguirla, la redirección llega como error
        target = exc.headers.get("Location")
        exc.close()
    except (OSError, ValueError):
        return ""
    match = re.search(r"/releases/tag/v?(\d+\.\d+\.\d+)$", target or "")
    return match[1] if match else ""


def download_asset(
    info: ReleaseInfo,
    dest: Path,
    progress: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout: float = 30.0,
) -> bool:
    """Baja el ZIP a `dest` y comprueba el SHA-256. False si se canceló; UpdateError si no coincide."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(dest.suffix + ".part")
    digest = hashlib.sha256()
    done = 0
    request = urllib.request.Request(info.asset_url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response, partial.open("wb") as out:
            total = int(response.headers.get("Content-Length") or info.size or 0)
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    break
                block = response.read(1 << 20)
                if not block:
                    break
                out.write(block)
                digest.update(block)
                done += len(block)
                if progress is not None:
                    progress(done, total)
    except OSError as exc:
        partial.unlink(missing_ok=True)
        raise UpdateError(f"Se cortó la descarga. Probá de nuevo más tarde. ({exc})") from exc
    if cancel_event is not None and cancel_event.is_set():
        partial.unlink(missing_ok=True)
        return False
    if digest.hexdigest() != info.sha256:
        partial.unlink(missing_ok=True)
        raise UpdateError("El archivo descargado no coincide con el publicado (SHA-256 distinto). No se instaló nada.")
    partial.replace(dest)
    return True


def check_writable(app_dir: Path) -> None:
    """La actualización reemplaza la carpeta del programa: tiene que poder escribirse."""
    probe = app_dir / f".prueba_escritura_{os.getpid()}"
    try:
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as exc:
        raise UpdateError(
            f"No se puede escribir en la carpeta del programa ({app_dir}). "
            "Copiala a una carpeta propia, como Documentos, o descargá la versión nueva a mano."
        ) from exc


def prepare_update(zip_path: Path, work_dir: Path) -> Path:
    """Descomprime el ZIP y devuelve la carpeta con el programa nuevo, después de validarla."""
    target = work_dir / "nueva"
    shutil.rmtree(target, ignore_errors=True)
    try:
        with zipfile.ZipFile(zip_path) as archive:
            for name in archive.namelist():
                resolved = (target / name).resolve()
                if target.resolve() not in resolved.parents and resolved != target.resolve():
                    raise UpdateError("El ZIP tiene rutas fuera de su carpeta: no se instala.")
            archive.extractall(target)
    except zipfile.BadZipFile as exc:
        raise UpdateError("El ZIP descargado está dañado.") from exc
    candidates = [p.parent for p in target.rglob(EXE_NAME)]
    if len(candidates) != 1:
        raise UpdateError(f"El ZIP no tiene un único {EXE_NAME}.")
    folder = candidates[0]
    for required in (GUIDE_NAME, "_internal"):
        if not (folder / required).exists():
            raise UpdateError(f"Al ZIP le falta {required}: no se instala.")
    return folder


UPDATER_SCRIPT = r"""
param([int]$ProcessId, [string]$AppDir, [string]$NewDir, [string]$Version, [string]$ResultFile, [string]$LogFile,
      [switch]$NoRelaunch)
$ErrorActionPreference = 'Stop'
$log = $LogFile
function Write-Log([string]$text) { Add-Content -LiteralPath $log -Value ("{0:HH:mm:ss} {1}" -f (Get-Date), $text) -Encoding UTF8 }
function Save-Result([string]$status, [string]$detail) {
    @{ status = $status; version = $Version; detail = $detail; log = $log } | ConvertTo-Json |
        Set-Content -LiteralPath $ResultFile -Encoding UTF8
}
$backup = "$AppDir.anterior"
try {
    Write-Log "Esperando que se cierre ConversorQVD (proceso $ProcessId)."
    $p = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if ($p) { if (-not $p.WaitForExit(120000)) { throw 'La aplicación no se cerró en 2 minutos.' } }
    Start-Sleep -Milliseconds 500
    if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Recurse -Force }
    Write-Log "Copia de seguridad en $backup."
    & robocopy $AppDir $backup /MIR /R:2 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "No se pudo hacer la copia de seguridad (robocopy $LASTEXITCODE)." }
    Write-Log "Instalando la versión $Version."
    & robocopy $NewDir $AppDir /MIR /R:5 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) {
        $code = $LASTEXITCODE
        Write-Log "Falló la instalación (robocopy $code). Restaurando la versión anterior."
        & robocopy $backup $AppDir /MIR /R:5 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
        throw "No se pudieron copiar los archivos nuevos (robocopy $code). Se restauró la versión anterior."
    }
    # La copia no se borra: permite volver a la versión anterior. La reemplaza la próxima actualización.
    Save-Result 'ok' $backup
    Write-Log "Actualización terminada. La versión anterior quedó en $backup."
} catch {
    Write-Log "Error: $($_.Exception.Message)"
    Save-Result 'error' $_.Exception.Message
}
if (-not $NoRelaunch) { Start-Process -FilePath (Join-Path $AppDir 'ConversorQVD.exe') -WorkingDirectory $AppDir }
"""


def launch_updater(
    app_dir: Path, new_dir: Path, version: str, pid: int, work_dir: Path = WORK_DIR, relaunch: bool = True
) -> subprocess.Popen:
    """Deja corriendo, sin ventana, el script que reemplaza la carpeta cuando la aplicación se cierra."""
    script = work_dir / "actualizar.ps1"
    script.write_text(UPDATER_SCRIPT, encoding="utf-8-sig")
    RESULT_FILE.unlink(missing_ok=True)
    LOG_FILE.unlink(missing_ok=True)
    args = [
        "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script),
        "-ProcessId", str(pid), "-AppDir", str(app_dir), "-NewDir", str(new_dir), "-Version", version,
        "-ResultFile", str(RESULT_FILE), "-LogFile", str(LOG_FILE),
    ]
    if not relaunch:
        args.append("-NoRelaunch")
    # Sin ventana y en un grupo propio, para que siga corriendo cuando la aplicación se cierre.
    # (Con DETACHED_PROCESS, PowerShell termina sin ejecutar el script.)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
    try:
        return subprocess.Popen(args, creationflags=flags | breakaway, close_fds=True)
    except OSError:  # el trabajo que contiene a la aplicación no permite separarse
        return subprocess.Popen(args, creationflags=flags, close_fds=True)


def read_result() -> Optional[dict]:
    """Resultado de la última actualización (una sola vez: después se borra junto con la descarga)."""
    try:
        data = json.loads(RESULT_FILE.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    RESULT_FILE.unlink(missing_ok=True)
    shutil.rmtree(WORK_DIR, ignore_errors=True)
    return data if isinstance(data, dict) else None
