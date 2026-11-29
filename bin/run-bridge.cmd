@echo off
setlocal EnableDelayedExpansion

set "SCRIPT_DIR=%~dp0"
set "SERVER_PY=%SCRIPT_DIR%server.py"
set "PY_EXE="

if defined CODEX_AGY_PYTHON (
    if exist "%CODEX_AGY_PYTHON%" (
        "%CODEX_AGY_PYTHON%" -B -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
        if !errorlevel! equ 0 set "PY_EXE=%CODEX_AGY_PYTHON%"
    )
)

if not defined PY_EXE (
    for /f "delims=" %%P in ('where.exe python 2^>nul') do (
        if not defined PY_EXE (
            set "CAND=%%P"
            echo !CAND! | findstr /i "\\WindowsApps\\" >nul
            if !errorlevel! neq 0 (
                "!CAND!" -B -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
                if !errorlevel! equ 0 set "PY_EXE=!CAND!"
            )
        )
    )
)

if not defined PY_EXE (
    where.exe py >nul 2>nul
    if !errorlevel! equ 0 (
        for /f "delims=" %%E in ('py -3 -B -c "import sys; print(sys.executable if sys.version_info >= (3, 10) else '')" 2^>nul') do (
            if not defined PY_EXE if exist "%%E" set "PY_EXE=%%E"
        )
    )
)

if not defined PY_EXE (
    for /L %%V in (19,-1,10) do (
        if not defined PY_EXE (
            set "CAND_LOCAL=%LOCALAPPDATA%\Programs\Python\Python3%%V\python.exe"
            if exist "!CAND_LOCAL!" set "PY_EXE=!CAND_LOCAL!"
        )
        if not defined PY_EXE (
            set "CAND_ROOT=%SystemDrive%\Python3%%V\python.exe"
            if exist "!CAND_ROOT!" set "PY_EXE=!CAND_ROOT!"
        )
    )
)

if not defined PY_EXE (
    >&2 echo [codex-agy-bridge] Error: Python 3.10+ not found. Install Python ^>= 3.10 or set CODEX_AGY_PYTHON.
    exit /b 1
)

set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
"%PY_EXE%" -B -u "%SERVER_PY%" %*
exit /b %errorlevel%
