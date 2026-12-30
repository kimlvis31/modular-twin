@echo off
setlocal
set "ROOT=%~dp0.."
set "BOOTSTRAP=%~dp0bootstrap.py"
if defined MODULAR_TWIN_PYTHON goto run
set "MODULAR_TWIN_PYTHON=%ROOT%\.venv\Scripts\python.exe"
if exist "%MODULAR_TWIN_PYTHON%" goto run
set "MODULAR_TWIN_PYTHON=%ROOT%\.tools\python\cpython-3.12-windows-x86_64-none\python.exe"
if exist "%MODULAR_TWIN_PYTHON%" goto run
py -3.12 -I -c "import sys" >nul 2>&1
if not errorlevel 1 (
    py -3.12 -I "%BOOTSTRAP%"
) else (
    python -I "%BOOTSTRAP%"
)
exit /b %errorlevel%

:run
"%MODULAR_TWIN_PYTHON%" -I "%BOOTSTRAP%"
exit /b %errorlevel%
