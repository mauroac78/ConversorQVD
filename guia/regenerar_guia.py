"""Regenera Guia_de_uso_ConversorQVD.html desde cero. Uso: python guia/regenerar_guia.py

1. `crear_ejemplo.py` arma PRODUCTOS.qvd, un QVD con datos inventados: las capturas nunca usan archivos reales.
2. `capturas.py` abre la aplicación desde el código, la recorre y guarda las capturas numeradas.
3. `generar_guia.py` arma un único HTML con las capturas incrustadas, en la raíz del proyecto.

`ayudantes.py` prepara las variantes del ejemplo y maneja la ventana sin intervención. Todo el trabajo
intermedio queda en una carpeta temporal que se borra al terminar. Necesita las dependencias de
`requirements.txt`. Después de regenerarla, conviene revisar las capturas antes de publicar: la guía viaja
junto al .exe.
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent


def paso(*args) -> None:
    subprocess.run([sys.executable, *map(str, args)], check=True, cwd=RAIZ)


def main() -> int:
    trabajo = Path(tempfile.mkdtemp(prefix="cqvd_guia_"))
    try:
        ejemplo = trabajo / "PRODUCTOS.qvd"
        paso(AQUI / "crear_ejemplo.py", ejemplo)
        paso(AQUI / "capturas.py", RAIZ, ejemplo, trabajo)
        paso(AQUI / "generar_guia.py", trabajo / "img", RAIZ / "Guia_de_uso_ConversorQVD.html")
    finally:
        shutil.rmtree(trabajo, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
