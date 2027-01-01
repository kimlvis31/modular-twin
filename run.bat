@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" goto missing
"%PY%" -E -s "%~dp0src\main.py" %*
set "RESULT=%errorlevel%"
goto finish

:missing
echo Project environment missing. Run setup\setup.bat first. 1>&2
set "RESULT=1"

:finish
if "%~1"=="" pause
exit /b %RESULT%
