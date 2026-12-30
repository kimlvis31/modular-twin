@echo off
setlocal
set "BOOTSTRAP=%~dp0bootstrap.py"
if defined MODULAR_TWIN_PYTHON goto custom
if exist "%~dp0..\.venv\Scripts\python.exe" goto existing
py -3.12 -I -c "import sys" >nul 2>&1
if not errorlevel 1 goto preferred
python -I -c "import sys" >nul 2>&1
if not errorlevel 1 goto default_python
py -3 -I "%BOOTSTRAP%"
exit /b %errorlevel%

:custom
"%MODULAR_TWIN_PYTHON%" -I "%BOOTSTRAP%"
exit /b %errorlevel%

:existing
"%~dp0..\.venv\Scripts\python.exe" -I "%BOOTSTRAP%"
exit /b %errorlevel%

:preferred
py -3.12 -I "%BOOTSTRAP%"
exit /b %errorlevel%

:default_python
python -I "%BOOTSTRAP%"
exit /b %errorlevel%
