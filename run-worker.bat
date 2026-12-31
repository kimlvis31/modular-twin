@echo off
setlocal
if not defined ISAAC_ROOT set "ISAAC_ROOT=C:\isaacsim"
if not exist "%ISAAC_ROOT%\python.bat" (
    echo Set ISAAC_ROOT to an Isaac Sim 6.3.0 standalone installation. 1>&2
    exit /b 1
)
call "%ISAAC_ROOT%\python.bat" -B "%~dp0src\physics_worker.py" --engine isaac %*
exit /b %errorlevel%
