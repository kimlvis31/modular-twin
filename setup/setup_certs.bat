@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "PY=%~dp0..\.venv\Scripts\python.exe"
if exist "%PY%" goto run
if defined MODULAR_TWIN_PYTHON (
    set "PY=%MODULAR_TWIN_PYTHON%"
    goto run
)
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
py -3.12 -I -B "%~dp0setup_certs.py" %*
goto finish

:run
"%PY%" -I -B "%~dp0setup_certs.py" %*

:finish
set "RESULT=%errorlevel%"
if "%~1"=="" if not "%RESULT%"=="0" pause
exit /b %RESULT%
