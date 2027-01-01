"""Busca versiones nuevas de ConversorQVD en GitHub y actualiza la versión portable.

Flujo: `fetch_latest` averigua la última versión publicada; `download_asset` baja el ZIP y comprueba su SHA-256 contra
el de la ficha que se publica al lado (`<zip>.json`) o, si no está, contra el que informa la API de GitHub; `prepare_update` lo descomprime y valida; `launch_updater` deja
corriendo un script de PowerShell que espera a que la aplicación se cierre, reemplaza los archivos del
programa (guardando antes una copia para restaurarlos si algo falla; lo demás no se toca) y la vuelve a abrir. El resultado
queda en `RESULT_FILE`, que la aplicación lee al volver a abrirse.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

REPO = "mauroac78/ConversorQVD"
RELEASES_API = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
DOWNLOADS = f"https://github.com/{REPO}/releases/download"
ASSET_PATTERN = re.compile(r"^ConversorQVD-(\d+\.\d+\.\d+)-portable-win64\.zip$")
EXE_NAME = "ConversorQVD.exe"
GUIDE_NAME = "Guia_de_uso_ConversorQVD.html"
WORK_DIR = Path(tempfile.gettempdir()) / "ConversorQVD_actualizacion"
RESULT_FILE = Path(tempfile.gettempdir()) / "ConversorQVD_actualizacion.json"
LOG_FILE = Path(tempfile.gettempdir()) / "ConversorQVD_actualizacion.log"
USER_AGENT = "ConversorQVD-actualizador"
WAIT_NOTICE_SECONDS = 5.0  # sin recibir datos, para avisar que se está esperando
RETRY_SECONDS = 2.0
WAITING_TEXT = (
    "Esperando a que la red entregue el archivo…\nAlgunas redes lo revisan antes: puede tardar unos minutos."
)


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


def asset_name(version: str) -> str:
    return f"ConversorQVD-{version}-portable-win64.zip"


def sheet_name(version: str) -> str:
    """La ficha de la versión: un JSON chico publicado junto al ZIP, con su SHA-256, su tamaño y las novedades."""
    return asset_name(version).removesuffix(".zip") + ".json"


def make_sheet(version: str, zip_path: Path, notes: str) -> dict:
    """La escribe `compilar_portable.py --zip` y la lee `release_from_sheet`."""
    digest = hashlib.sha256()
    with zip_path.open("rb") as fp:
        while block := fp.read(1 << 20):
            digest.update(block)
    return {"version": version, "archivo": zip_path.name, "bytes": zip_path.stat().st_size, "sha256": digest.hexdigest(), "novedades": notes}


def release_from_sheet(version: str, data: object) -> ReleaseInfo:
    """El ZIP se baja siempre de la versión `version`: la ficha no puede mandar a otra dirección."""
    wrong = UpdateError("La ficha de la última versión publicada no se entiende. No se instala nada.")
    if not isinstance(data, dict) or data.get("version") != version or data.get("archivo") != asset_name(version):
        raise wrong
    sha, size, notes = data.get("sha256"), data.get("bytes"), data.get("novedades", "")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha) or type(size) is not int or size <= 0 or not isinstance(notes, str):
        raise wrong
    return ReleaseInfo(version, notes, f"https://github.com/{REPO}/releases/tag/v{version}", asset_name(version),
                       f"{DOWNLOADS}/v{version}/{asset_name(version)}", size, sha)


def fetch_latest(timeout: float = 15.0) -> ReleaseInfo:
    """La última versión publicada. Usa la API de GitHub solo si esa versión no trae su ficha: la API admite pocas
    consultas por hora y por conexión. Si el límite se agotó, devuelve la versión sin `asset_url`: no se puede instalar sola.
    """
    version = latest_version(timeout)
    if version:
        try:
            request = urllib.request.Request(f"{DOWNLOADS}/v{version}/{sheet_name(version)}", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return release_from_sheet(version, json.loads(response.read(1 << 20)))
        except urllib.error.HTTPError as exc:  # no tiene ficha: las versiones anteriores a la 1.9.0
            exc.close()
        except (OSError, ValueError):
            pass
    try:
        return _fetch_from_api(timeout)
    except _ApiLimit:
        if version:
            return ReleaseInfo(version, "", RELEASES_PAGE, "", "", 0, "")
        raise


class _ApiLimit(UpdateError):
    """GitHub no acepta más consultas de esta conexión por un rato."""


def _fetch_from_api(timeout: float) -> ReleaseInfo:
    request = urllib.request.Request(
        RELEASES_API, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code in (403, 429):
            raise _ApiLimit(
                "GitHub no acepta más consultas desde esta conexión por ahora. Probá de nuevo en una hora o entrá a la página de descarga."
            ) from exc
        raise UpdateError(f"GitHub respondió con un error ({exc.code}). Probá de nuevo más tarde.") from exc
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


class _Cut(Exception):
    """La descarga se cortó. `retry` dice si vale la pena volver a intentar."""

    def __init__(self, message: str, retry: bool = True) -> None:
        super().__init__(message)
        self.retry = retry


def _read_url(url: str, timeout: float, out: "queue.Queue", stop: threading.Event) -> None:
    """Lee `url` en un hilo propio y deja en `out` ('size', n), ('data', bloque), ('end', None) o ('error', _Cut)."""

    def put(kind: str, value: object) -> bool:
        while not stop.is_set():
            try:
                out.put((kind, value), timeout=0.25)
                return True
            except queue.Full:
                continue
        return False

    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            put("size", int(response.headers.get("Content-Length") or 0))
            while True:
                block = response.read1(1 << 18)  # entrega lo que haya, sin esperar a completar el bloque
                if not block:
                    break
                if not put("data", block):
                    return
        put("end", None)
    except urllib.error.HTTPError as exc:
        put("error", _Cut(f"GitHub respondió {exc.code}", retry=exc.code >= 500))
    except (OSError, http.client.HTTPException) as exc:
        put("error", _Cut(str(exc) or type(exc).__name__))
    except Exception as exc:  # si el hilo terminara callado, la descarga quedaría esperando
        put("error", _Cut(f"{type(exc).__name__}: {exc}", retry=False))


def _download_once(
    info: ReleaseInfo, partial: Path, progress: Callable[[int, int], None], waiting: Callable[[], None],
    cancelled: Callable[[], bool], timeout: float,
) -> Optional[str]:
    """Un intento. Devuelve el SHA-256 de lo que bajó, o None si se canceló; lanza `_Cut` si se corta."""
    blocks: queue.Queue = queue.Queue(maxsize=16)
    stop = threading.Event()
    threading.Thread(target=_read_url, args=(info.asset_url, timeout, blocks, stop), daemon=True).start()
    digest, done, total = hashlib.sha256(), 0, info.size
    last, told = time.monotonic(), False
    try:
        with partial.open("wb") as out:
            while True:
                if cancelled():
                    return None  # el hilo que lee puede seguir esperando a la red: se abandona
                try:
                    kind, value = blocks.get(timeout=0.2)
                except queue.Empty:
                    if not told and time.monotonic() - last >= WAIT_NOTICE_SECONDS:
                        told = True
                        waiting()
                    continue
                last, told = time.monotonic(), False
                if kind == "size":
                    total = value or total
                elif kind == "data":
                    out.write(value)
                    digest.update(value)
                    done += len(value)
                    progress(done, total)
                elif kind == "error":
                    raise value
                else:
                    if total and done < total:
                        raise _Cut(f"llegaron {done} de {total} bytes")
                    return digest.hexdigest()
    finally:
        stop.set()


def download_asset(
    info: ReleaseInfo,
    dest: Path,
    progress: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout: float = 300.0,
    status: Optional[Callable[[str], None]] = None,
    attempts: int = 3,
) -> bool:
    """Baja el ZIP a `dest` y comprueba el SHA-256. False si se canceló; UpdateError si no coincide.

    El filtro web de algunas redes retiene el archivo para revisarlo y pasa más de un minuto sin entregar nada: por
    eso `timeout`, que es el máximo sin recibir datos, es largo. `status` recibe el aviso de que está esperando o de
    que se reintenta. Al cancelar vuelve enseguida, aunque la red no conteste.
    """
    cancel_event = cancel_event or threading.Event()
    tell = status or (lambda _text: None)
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(dest.suffix + ".part")
    try:
        for attempt in range(1, attempts + 1):
            try:
                digest = _download_once(
                    info, partial, progress or (lambda _done, _total: None), lambda: tell(WAITING_TEXT),
                    cancel_event.is_set, timeout,
                )
                break
            except _Cut as exc:
                if attempt == attempts or not exc.retry:
                    raise UpdateError(
                        f"Se cortó la descarga. Probá de nuevo más tarde o bajala con el navegador. ({exc})"
                    ) from exc
                tell(f"Se cortó la descarga. Intento {attempt + 1} de {attempts}…")
                cancel_event.wait(RETRY_SECONDS)
        if digest is None:
            return False
        if digest != info.sha256:
            raise UpdateError("El archivo descargado no coincide con el publicado (SHA-256 distinto). No se instaló nada.")
        partial.replace(dest)
        return True
    except OSError as exc:
        raise UpdateError(f"No se pudo guardar la descarga: {exc.strerror or exc}.") from exc
    finally:
        partial.unlink(missing_ok=True)


def check_writable(app_dir: Path) -> None:
    """La actualización reemplaza la carpeta del programa y deja la anterior al lado: tiene que poder escribirse en las dos."""
    folder = app_dir
    try:
        for folder in (app_dir, app_dir.parent):
            os.rmdir(tempfile.mkdtemp(prefix=".prueba_escritura_", dir=folder))
    except OSError as exc:
        raise UpdateError(
            f"No se puede escribir en la carpeta {folder}. "
            "Copiá la del programa a un lugar propio, como Documentos, o descargá la versión nueva a mano."
        ) from exc


def prepare_update(zip_path: Path, work_dir: Path) -> Path:
    """Descomprime el ZIP y devuelve la carpeta con el programa nuevo, después de validarla."""
    # Carpeta nueva cada vez: si de un intento anterior quedó un archivo en uso, no se mezcla con esta versión.
    work_dir.mkdir(parents=True, exist_ok=True)
    target = Path(tempfile.mkdtemp(prefix="nueva_", dir=work_dir))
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


OWN_ITEMS = (EXE_NAME, "ConversorQVD-consola.exe", GUIDE_NAME, "Licencias", "_internal")  # lo que trae el programa en su carpeta
BACKUP_SUFFIX = ".anterior"


def left_behind(backup: Path) -> list[Path]:
    """Archivos de la persona que quedaron en la copia anterior y ya no están en la carpeta del programa.

    Hasta la 1.4.0, actualizar vaciaba la carpeta del programa: lo ajeno quedaba solo en esa copia.
    """
    app_dir = backup.with_name(backup.name.removesuffix(BACKUP_SUFFIX))
    own = {n.casefold() for n in OWN_ITEMS}
    try:
        return sorted(p for p in backup.iterdir() if p.name.casefold() not in own and not (app_dir / p.name).exists())
    except OSError:
        return []


def bring_back(items: list[Path]) -> list[Path]:
    """Mueve lo que devolvió `left_behind` a la carpeta del programa, sin pisar nada. Devuelve lo que no se pudo."""
    failed = []
    for item in items:
        dest = item.parent.with_name(item.parent.name.removesuffix(BACKUP_SUFFIX)) / item.name
        try:
            item.rename(dest)  # las dos carpetas están juntas: no copia; en Windows, falla si el destino existe
        except OSError:
            failed.append(item)
    return failed


UPDATER_SCRIPT = r"""
param([int]$ProcessId, [string]$AppDir, [string]$NewDir, [string]$Version, [string]$ResultFile, [string]$LogFile,
      [string]$Own, [switch]$NoRelaunch)
$ErrorActionPreference = 'Stop'
$log = $LogFile
function Write-Log([string]$text) { Add-Content -LiteralPath $log -Value ("{0:HH:mm:ss} {1}" -f (Get-Date), $text) -Encoding UTF8 }
function Save-Result([string]$status, [string]$detail) {
    @{ status = $status; version = $Version; detail = $detail; log = $log } | ConvertTo-Json |
        Set-Content -LiteralPath $ResultFile -Encoding UTF8
}
# Copia un archivo o una carpeta del programa. Devuelve si salió bien.
function Copy-Part([string]$name, [string]$from, [string]$to) {
    $source = Join-Path $from $name
    if (Test-Path -LiteralPath $source -PathType Container) {
        & robocopy $source (Join-Path $to $name) /MIR /R:5 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
    } else {
        & robocopy $from $to $name /IS /IT /R:5 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
    }
    return ($LASTEXITCODE -lt 8)
}
$backup = "$AppDir.anterior"
$fresh = "$AppDir.copia_$([guid]::NewGuid().ToString('N'))"  # un nombre que no puede ser de una carpeta de la persona
$closed = $false
$broken = $false  # quedó una mezcla de versiones: no se abre
try {
    Write-Log "Esperando que se cierre ConversorQVD (proceso $ProcessId)."
    $p = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if ($p) { if (-not $p.WaitForExit(120000)) { throw 'La aplicación no se cerró en 2 minutos.' } }
    $closed = $true
    Start-Sleep -Milliseconds 500
    # Solo se toca lo que es del programa: en su carpeta puede haber archivos de la persona.
    $new = @(Get-ChildItem -LiteralPath $NewDir -Force | ForEach-Object { $_.Name })
    $parts = @(@($Own -split '\|') + $new | Sort-Object -Unique | Where-Object { Test-Path -LiteralPath (Join-Path $AppDir $_) })
    Write-Log "Copia de seguridad en $backup."
    # La copia que ya había se reemplaza recién cuando la nueva está completa.
    New-Item -ItemType Directory -Path $fresh | Out-Null
    foreach ($name in $parts) {
        if (-not (Copy-Part $name $AppDir $fresh)) { throw "No se pudo hacer la copia de seguridad de $name. No se cambió nada." }
    }
    if (-not (Test-Path -LiteralPath $backup)) { New-Item -ItemType Directory -Path $backup | Out-Null }
    foreach ($name in $parts) {
        $old = Join-Path $backup $name
        if (Test-Path -LiteralPath $old) { Remove-Item -LiteralPath $old -Recurse -Force }
        Move-Item -LiteralPath (Join-Path $fresh $name) -Destination $old
    }
    Remove-Item -LiteralPath $fresh -Recurse -Force
    Write-Log "Instalando la versión $Version."
    foreach ($name in $new) {
        if (Copy-Part $name $NewDir $AppDir) { continue }
        Write-Log "No se pudo copiar $name. Restaurando la versión anterior."
        # Lo que esta versión agregó y la anterior no tenía.
        foreach ($extra in $new) {
            $added = Join-Path $AppDir $extra
            if (($parts -notcontains $extra) -and (Test-Path -LiteralPath $added)) { Remove-Item -LiteralPath $added -Recurse -Force -ErrorAction SilentlyContinue }
        }
        $bad = @($parts | Where-Object { -not (Copy-Part $_ $backup $AppDir) })
        if ($bad.Count) {
            $broken = $true
            throw "No se pudo copiar $name, y tampoco restaurar $($bad -join ', '). La versión anterior está completa en $backup."
        }
        throw "No se pudo copiar $name. Se restauró la versión anterior."
    }
    # La copia no se borra: permite volver a la versión anterior. La reemplaza la próxima actualización.
    Save-Result 'ok' $backup
    Write-Log "Actualización terminada. La versión anterior quedó en $backup."
} catch {
    Write-Log "Error: $($_.Exception.Message)"
    Save-Result 'error' $_.Exception.Message
    Remove-Item -LiteralPath $fresh -Recurse -Force -ErrorAction SilentlyContinue
}
if ($closed -and -not $broken -and -not $NoRelaunch) { Start-Process -FilePath (Join-Path $AppDir 'ConversorQVD.exe') -WorkingDirectory $AppDir }
"""


def launch_updater(
    app_dir: Path, new_dir: Path, version: str, pid: int, work_dir: Path = WORK_DIR, relaunch: bool = True
) -> subprocess.Popen:
    """Deja corriendo, sin ventana, el script que reemplaza el programa cuando la aplicación se cierra."""
    work_dir.mkdir(parents=True, exist_ok=True)
    script = work_dir / "actualizar.ps1"
    script.write_text(UPDATER_SCRIPT, encoding="utf-8-sig")
    RESULT_FILE.unlink(missing_ok=True)
    LOG_FILE.unlink(missing_ok=True)
    args = [
        "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script),
        "-ProcessId", str(pid), "-AppDir", str(app_dir), "-NewDir", str(new_dir), "-Version", version,
        "-ResultFile", str(RESULT_FILE), "-LogFile", str(LOG_FILE), "-Own", "|".join(OWN_ITEMS),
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
