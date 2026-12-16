@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"

set "PYTHON_EXE=%~dp0.venv\Scripts\python.exe"
if not exist "%PYTHON_EXE%" set "PYTHON_EXE=C:\ProgramData\anaconda3\python.exe"
if not exist "%PYTHON_EXE%" (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        set "PYTHON_EXE=%%P"
        goto :found_python
    )
    echo [ERROR] No se encontro Python. Crea .venv o verifica que Anaconda o python este en el PATH.
    if "%~1"=="" pause
    exit /b 1
)

:found_python
set "SCRIPT_PATH=%~dp0conversor_qvd.py"
if not exist "%SCRIPT_PATH%" (
    echo [ERROR] No se encontro "%SCRIPT_PATH%".
    if "%~1"=="" pause
    exit /b 1
)

"%PYTHON_EXE%" "%SCRIPT_PATH%" %*
set "EXIT_CODE=%ERRORLEVEL%"

if not defined QVD_NO_PAUSE (
    echo "%CMDCMDLINE:"='%" | findstr /i " /c " >nul
    if not errorlevel 1 (
        "%PYTHON_EXE%" -c "import ctypes,os;from ctypes import wintypes as w;P=type('P',(ctypes.Structure,),{'_fields_':[('s',w.DWORD),('u',w.DWORD),('p',w.DWORD),('h',ctypes.c_size_t),('m',w.DWORD),('t',w.DWORD),('pp',w.DWORD),('b',ctypes.c_long),('f',w.DWORD),('n',w.WCHAR*260)]});k=ctypes.windll.kernel32;h=k.CreateToolhelp32Snapshot(2,0);e=P(s=ctypes.sizeof(P));d={};[d.__setitem__(e.p,(e.pp,e.n.lower())) for _ in iter(lambda:k.Process32NextW(h,ctypes.byref(e)) if d else k.Process32FirstW(h,ctypes.byref(e)),0)];k.CloseHandle(h);gp=d.get(d.get(os.getppid(),(0,''))[0],(0,''))[1];raise SystemExit(0 if gp=='explorer.exe' else 1)" >nul 2>&1
        if not errorlevel 1 (
            echo.
            pause
        )
    )
)

exit /b %EXIT_CODE%
