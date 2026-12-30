@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" goto missing
"%PY%" -E -s "%~dp0src\main.py" %*
exit /b %errorlevel%

:missing
echo Project environment missing. Run setup\setup.bat first. 1>&2
exit /b 1
