"""Genera la versión portable de ConversorQVD para Windows.

Uso:  py -3.11 compilar_portable.py [--prueba archivo.qvd]

Crea un entorno aislado en la carpeta temporal, compila y deja el resultado en
%TEMP%\\cqvd_build\\dist\\ConversorQVD. No modifica la carpeta Portable del proyecto.
El número de versión sale de `__version__` en conversor_qvd.py.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

BIBLIOTECAS = ["PyQt5==5.15.11", "pyarrow==26.0.1", "duckdb==2.0.1", "numpy==2.4.6", "zlib-ng==1.1.0"]
PAQUETES = ["pyinstaller==6.22.3", *BIBLIOTECAS]
RAIZ = Path(__file__).resolve().parent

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


def main() -> int:
    parser = argparse.ArgumentParser(description="Genera la versión portable de ConversorQVD.")
    parser.add_argument("--prueba", type=Path, help="QVD chico para probar el ejecutable al terminar (solo se lee).")
    args = parser.parse_args()

    fuente = (RAIZ / "conversor_qvd.py").read_text(encoding="utf-8")
    version = re.search(r'^__version__ = "(\d+)\.(\d+)\.(\d+)"', fuente, re.M)
    if version is None:
        print("No se encontró __version__ en conversor_qvd.py.", file=sys.stderr)
        return 1
    numeros = tuple(int(x) for x in version.groups())

    base = Path(tempfile.gettempdir()) / "cqvd_build"
    py = base / "venv" / "Scripts" / "python.exe"
    if not py.exists():
        venv.create(base / "venv", with_pip=True)
    subprocess.run([py, "-m", "pip", "install", "--only-binary=:all:", "--quiet", *PAQUETES], check=True)

    info = base / "version_info.txt"
    info.write_text(INFO_VERSION.format(t=(*numeros, 0), v=".".join(map(str, numeros))), encoding="utf-8")
    subprocess.run(
        [
            py, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--windowed", "--log-level", "WARN",
            "--name", "ConversorQVD",
            "--icon", RAIZ / "assets" / "conversor_qvd.ico",
            "--version-file", info,
            "--add-data", f"{RAIZ / 'assets'};assets",
            "--distpath", base / "dist", "--workpath", base / "work", "--specpath", base / "work",
            RAIZ / "conversor_qvd_gui.py",
        ],
        check=True,
    )
    exe = base / "dist" / "ConversorQVD" / "ConversorQVD.exe"
    # La guía de uso acompaña siempre al .exe: sin ella no se entrega el portable.
    guia = RAIZ / "Guia_de_uso_ConversorQVD.html"
    if not guia.is_file():
        print(f"Falta {guia.name} en {RAIZ}: el portable tiene que llevar la guía de uso.", file=sys.stderr)
        return 1
    shutil.copy2(guia, exe.parent / guia.name)
    aligerar(exe.parent / "_internal")
    controlar_peso(exe.parent)
    if args.prueba:
        subprocess.run([exe, "--smoke-test", args.prueba.resolve()], check=True, timeout=120)
        print("Prueba integrada: OK")
    print(f"ConversorQVD {'.'.join(map(str, numeros))} listo en: {exe.parent}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
