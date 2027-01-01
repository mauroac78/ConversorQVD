"""Genera la versión portable de ConversorQVD para Windows.

Uso:  py -3.11 compilar_portable.py [--prueba archivo.qvd] [--zip]

Crea un entorno aislado en la carpeta temporal, compila y deja el resultado en
%TEMP%\\cqvd_build\\dist\\ConversorQVD. No modifica la carpeta Portable del proyecto.
El número de versión sale de `__version__` en conversor_qvd.py.

Con --zip deja además, al lado, los dos archivos que lleva cada versión publicada: el ZIP y su ficha, un JSON con el
tamaño, el SHA-256 y las novedades, que lee el botón Actualizar. No publica nada.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import re
import shutil
import subprocess
import sys
import tempfile
import venv
import zipfile
from pathlib import Path

BIBLIOTECAS = ["PyQt5==5.15.11", "pyarrow==26.0.1", "duckdb==2.0.1", "numpy==2.4.6", "zlib-ng==1.1.0"]
PAQUETES = ["pyinstaller==6.22.3", *BIBLIOTECAS]
RAIZ = Path(__file__).resolve().parent

# Con qué licencia se distribuye cada parte del portable y dónde está su código. El texto de cada una va en Licencias.
TERCEROS = (
    ("PyQt5", "GPL v3", "https://www.riverbankcomputing.com/software/pyqt/"),
    ("PyQt5-Qt5", "LGPL v3", "https://download.qt.io/archive/qt/5.15/"),
    ("PyQt5-sip", "BSD de 2 cláusulas", "https://github.com/Python-SIP/sip"),
    ("pyarrow", "Apache 2.0", "https://github.com/apache/arrow"),
    ("duckdb", "MIT", "https://github.com/duckdb/duckdb-python"),
    ("numpy", "BSD de 3 cláusulas", "https://github.com/numpy/numpy"),
    ("zlib-ng", "PSF y zlib", "https://github.com/pycompression/python-zlib-ng"),
    ("pyinstaller", "GPL v2 con excepción para los programas que genera", "https://github.com/pyinstaller/pyinstaller"),
)

PESO_AVISO_MB, PESO_MAXIMO_MB = 300, 500

# Lo que PyInstaller copia y la aplicación no usa. Cada patrón tiene que encontrar algo: si una biblioteca
# cambia de estructura, la compilación se detiene en lugar de volver a engordar sin aviso.
SOBRANTES = (
    # PyArrow: servidores, nube y planes de otros motores.
    "pyarrow/*flight*", "pyarrow/*substrait*", "pyarrow/arrow_s3.dll", "pyarrow/_s3fs*",
    # PyArrow: archivos para programar y sus propias pruebas.
    "pyarrow/include", "pyarrow/includes", "pyarrow/src", "pyarrow/tests",
    "pyarrow/*.lib", "pyarrow/*.pxd", "pyarrow/*.pyx", "pyarrow/*.pxi",
    # Qt: gráficos 3D, QML y traducciones. La interfaz usa solo Qt Widgets.
    "PyQt5/Qt5/bin/opengl32sw.dll", "PyQt5/Qt5/bin/d3dcompiler_47.dll", "PyQt5/Qt5/bin/libGLESv2.dll",
    "PyQt5/Qt5/bin/libEGL.dll", "PyQt5/Qt5/bin/Qt5Quick.dll", "PyQt5/Qt5/bin/Qt5Qml*.dll",
    "PyQt5/Qt5/translations", "PyQt5/Qt5/plugins/platforms/qwebgl.dll",
)

INFO_VERSION = """VSVersionInfo(
  ffi=FixedFileInfo(filevers={t}, prodvers={t}, mask=0x3F, flags=0x0, OS=0x40004, fileType=0x1),
  kids=[
    StringFileInfo([StringTable('0C0A04B0', [
      StringStruct('FileDescription', 'ConversorQVD'),
      StringStruct('FileVersion', '{v}'),
      StringStruct('InternalName', 'ConversorQVD'),
      StringStruct('OriginalFilename', 'ConversorQVD.exe'),
      StringStruct('ProductName', 'ConversorQVD'),
      StringStruct('ProductVersion', '{v}')])]),
    VarFileInfo([VarStruct('Translation', [0x0C0A, 1200])])
  ]
)
"""


# Dos programas que comparten las mismas bibliotecas: la ventana y la línea de comandos.
RECETA_PYINSTALLER = """
ventana = Analysis([{gui!r}], datas=[({assets!r}, 'assets')])
consola = Analysis([{consola!r}], excludes=['PyQt5'])
exes = [
    EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name=nombre, console=con, icon={icono!r}, version=info, upx=False)
    for a, nombre, con, info in (
        (ventana, 'ConversorQVD', False, {info!r}), (consola, 'ConversorQVD-consola', True, {info_consola!r}),
    )
]
COLLECT(*exes, ventana.binaries, ventana.datas, consola.binaries, consola.datas, name='ConversorQVD', upx=False)
"""


def peso_mb(carpeta: Path) -> float:
    return sum(p.stat().st_size for p in carpeta.rglob("*") if p.is_file()) / 1e6


def aligerar(interno: Path, sobrantes: tuple[str, ...] = SOBRANTES) -> None:
    """Quita de `_internal` lo que no se usa."""
    for patron in sobrantes:
        hallados = list(interno.glob(patron))
        if not hallados:
            raise SystemExit(f"No se encontró {patron} en el portable: revisá SOBRANTES en compilar_portable.py.")
        for p in hallados:
            shutil.rmtree(p) if p.is_dir() else p.unlink()


def controlar_peso(carpeta: Path, aviso: float = PESO_AVISO_MB, maximo: float = PESO_MAXIMO_MB) -> float:
    """Informa el peso; avisa si es alto y se detiene si supera el máximo."""
    peso = peso_mb(carpeta)
    print(f"Peso del portable: {peso:.0f} MB (máximo {maximo:.0f} MB).")
    if peso > maximo:
        raise SystemExit("El portable supera el peso máximo: no se entrega.")
    if peso > aviso:
        print(f"[AVISO] El portable supera los {aviso:.0f} MB: revisá qué biblioteca creció.")
    return peso


def copiar_licencias(destino: Path, sitio: Path, python: Path) -> None:
    """Deja en `destino` la licencia del programa y la de cada biblioteca. Si falta alguna, no se entrega el portable."""
    destino.mkdir()
    shutil.copy2(RAIZ / "LICENSE", destino / "ConversorQVD - GPL v3.txt")
    shutil.copy2(python / "LICENSE.txt", destino / "Python.txt")

    def normal(nombre: str) -> str:
        return re.sub(r"[-_.]+", "-", nombre).lower()

    partes = {normal(d.metadata["Name"]): d for d in importlib.metadata.distributions(path=[str(sitio)])}
    filas = []
    for nombre, licencia, codigo in TERCEROS:
        parte = partes[normal(nombre)]
        textos = [p for p in parte.files or () if re.match(r"(licen[cs]e|copying|notice)", p.name, re.I)]
        for p in textos:
            # El nombre dice de qué parte es: algunas bibliotecas traen las de lo que incluyen.
            carpetas = [c for c in p.parent.parts if not c.endswith(".dist-info") and c != "licenses"]
            (destino / " - ".join([nombre, *carpetas, p.name + ("" if p.suffix in (".txt", ".md") else ".txt")])).write_bytes(
                Path(parte.locate_file(p)).read_bytes())
        if not textos and nombre != "PyQt5":  # su licencia es la misma GPL v3 del programa
            raise SystemExit(f"No se encontró la licencia de {nombre}: el portable tiene que llevarla.")
        filas.append(f"{parte.metadata['Name']} {parte.version}\r\n    Licencia: {licencia}\r\n    Código: {codigo}\r\n")
    (destino / "LEEME.txt").write_bytes((
        "ConversorQVD se distribuye con la licencia GPL v3.\r\nCódigo: https://github.com/mauroac78/ConversorQVD\r\n\r\n"
        f"Incluye Python {sys.version_info.major}.{sys.version_info.minor} (licencia PSF, https://www.python.org) y estas bibliotecas, sin cambios:\r\n\r\n"
        + "\r\n".join(filas)
    ).encode("utf-8-sig"))


def novedades(version: str, cambios: str) -> str:
    """La parte de CHANGELOG.md que corresponde a la versión."""
    hallado = re.search(rf"^## {re.escape(version)}\b[^\n]*\n(.*?)(?=^## |\Z)", cambios, re.M | re.S)
    if hallado is None or not hallado[1].strip():
        raise SystemExit(f"CHANGELOG.md no tiene las novedades de la {version}.")
    return hallado[1].strip()


def empaquetar(carpeta: Path, version: str) -> tuple[Path, Path]:
    """El ZIP y su ficha, al lado de la carpeta, con los nombres que busca el botón Actualizar."""
    import actualizacion

    destino, ficha = (carpeta.parent / nombre(version) for nombre in (actualizacion.asset_name, actualizacion.sheet_name))
    with zipfile.ZipFile(destino, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in sorted(carpeta.rglob("*")):
            if p.is_file():
                z.write(p, Path("ConversorQVD") / p.relative_to(carpeta))
    datos = actualizacion.make_sheet(version, destino, novedades(version, (RAIZ / "CHANGELOG.md").read_text(encoding="utf-8")))
    ficha.write_text(json.dumps(datos, indent=2, ensure_ascii=False), encoding="utf-8")
    # Lo mismo que va a hacer el botón Actualizar: si no lo acepta, no se entrega.
    info = actualizacion.release_from_sheet(version, json.loads(ficha.read_text(encoding="utf-8")))
    with tempfile.TemporaryDirectory() as prueba:
        actualizacion.prepare_update(destino, Path(prueba))
    print(f"{destino.name}: {info.size / 1e6:.0f} MB, SHA-256 {info.sha256}")
    return destino, ficha


def main() -> int:
    parser = argparse.ArgumentParser(description="Genera la versión portable de ConversorQVD.")
    parser.add_argument("--prueba", type=Path, help="QVD chico para probar el ejecutable al terminar (solo se lee).")
    parser.add_argument("--destino", type=Path, help="Otra carpeta para el resultado, por si la habitual está en uso.")
    parser.add_argument("--zip", action="store_true", help="Dejar también el ZIP y su ficha, listos para publicar.")
    args = parser.parse_args()

    fuente = (RAIZ / "conversor_qvd.py").read_text(encoding="utf-8")
    version = re.search(r'^__version__ = "(\d+)\.(\d+)\.(\d+)"', fuente, re.M)
    if version is None:
        print("No se encontró __version__ en conversor_qvd.py.", file=sys.stderr)
        return 1
    numeros = tuple(int(x) for x in version.groups())

    base = Path(tempfile.gettempdir()) / "cqvd_build"
    destino = args.destino.resolve() if args.destino else base / "dist"
    py = base / "venv" / "Scripts" / "python.exe"
    if not py.exists():
        venv.create(base / "venv", with_pip=True)
    subprocess.run([py, "-m", "pip", "install", "--only-binary=:all:", "--quiet", *PAQUETES], check=True)

    datos = INFO_VERSION.format(t=(*numeros, 0), v=".".join(map(str, numeros)))
    info, info_consola = base / "version_info.txt", base / "version_info_consola.txt"
    info.write_text(datos, encoding="utf-8")
    info_consola.write_text(
        datos.replace("'ConversorQVD.exe'", "'ConversorQVD-consola.exe'").replace(
            "'FileDescription', 'ConversorQVD'", "'FileDescription', 'ConversorQVD (línea de comandos)'"
        ),
        encoding="utf-8",
    )
    receta = base / "ConversorQVD.spec"
    receta.write_text(
        RECETA_PYINSTALLER.format(
            gui=str(RAIZ / "conversor_qvd_gui.py"), consola=str(RAIZ / "consola.py"), assets=str(RAIZ / "assets"),
            icono=str(RAIZ / "assets" / "conversor_qvd.ico"), info=str(info), info_consola=str(info_consola),
        ),
        encoding="utf-8",
    )
    subprocess.run(
        [
            py, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
            "--distpath", destino, "--workpath", base / "work", receta,
        ],
        check=True,
    )
    exe = destino / "ConversorQVD" / "ConversorQVD.exe"
    # La guía de uso acompaña siempre al .exe: sin ella no se entrega el portable.
    guia = RAIZ / "Guia_de_uso_ConversorQVD.html"
    if not guia.is_file():
        print(f"Falta {guia.name} en {RAIZ}: el portable tiene que llevar la guía de uso.", file=sys.stderr)
        return 1
    shutil.copy2(guia, exe.parent / guia.name)
    aligerar(exe.parent / "_internal")
    copiar_licencias(exe.parent / "Licencias", base / "venv" / "Lib" / "site-packages", Path(sys.base_prefix))
    controlar_peso(exe.parent)
    if args.prueba:
        subprocess.run([exe, "--smoke-test", args.prueba.resolve()], check=True, timeout=120)
        consola = exe.with_name("ConversorQVD-consola.exe")
        with tempfile.TemporaryDirectory() as salida:
            subprocess.run([consola, args.prueba.resolve(), "-o", salida, "--verify-full"], check=True, timeout=120)
        print("Prueba integrada: OK")
    if args.zip:
        empaquetar(exe.parent, ".".join(map(str, numeros)))
    print(f"ConversorQVD {'.'.join(map(str, numeros))} listo en: {exe.parent}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
