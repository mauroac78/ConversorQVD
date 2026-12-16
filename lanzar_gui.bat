@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"

if exist "%~dp0Portable\ConversorQVD\ConversorQVD.exe" (
    start "" "%~dp0Portable\ConversorQVD\ConversorQVD.exe" %*
    exit /b 0
)

set "PYTHON_EXE=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%PYTHON_EXE%" set "PYTHON_EXE=C:\ProgramData\anaconda3\pythonw.exe"
if not exist "%PYTHON_EXE%" set "PYTHON_EXE=C:\ProgramData\anaconda3\python.exe"
if not exist "%PYTHON_EXE%" (
    for /f "delims=" %%P in ('where pythonw 2^>nul') do (
        set "PYTHON_EXE=%%P"
        goto :found_python
    )
    for /f "delims=" %%P in ('where python 2^>nul') do (
        set "PYTHON_EXE=%%P"
        goto :found_python
    )
    echo [ERROR] No se encontro Python ni el ejecutable portable.
    pause
    exit /b 1
)

:found_python
start "" "%PYTHON_EXE%" "%~dp0conversor_qvd_gui.py" %*
exit /b 0
