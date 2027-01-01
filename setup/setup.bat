@echo off
setlocal EnableExtensions DisableDelayedExpansion
call :setup
set "RESULT=%errorlevel%"
if "%~1"=="" pause
exit /b %RESULT%

:setup
for %%D in ("%~dp0..") do set "ROOT=%%~fD"
set "SETUP_SCRIPT=%~dp0setup.py"
set "TOOLS=%ROOT%\.tools"
set "INSTALLED="
set "UV=%TOOLS%\uv\bin\uv.exe"
set "CHECK=import sys, venv, ensurepip; sys.exit(sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32)"

if exist "%ROOT%\.venv" (
    if not exist "%ROOT%\.venv\Scripts\python.exe" (
        echo Existing .venv is incomplete or for another OS. Check it before retrying. 1>&2
        goto failed
    )
    set "PY=%ROOT%\.venv\Scripts\python.exe"
    goto run
)
if defined MODULAR_TWIN_PYTHON (
    set "PY=%MODULAR_TWIN_PYTHON%"
    goto run
)

rem Check the project runtime before searching the launcher and PATH.
:find_local
for /d %%D in ("%TOOLS%\python\cpython-3.12*") do (
    if exist "%%D\python.exe" (
        "%%D\python.exe" -I -c "%CHECK%" >nul 2>&1
        if not errorlevel 1 (
            set "PY=%%D\python.exe"
            goto run
        )
    )
)
if defined INSTALLED (
    echo Could not find a usable 64-bit Python 3.12 in "%TOOLS%\python". 1>&2
    goto failed
)
set "PYLAUNCHER_ALLOW_INSTALL="
set "PYLAUNCHER_ALWAYS_INSTALL="
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
py -3.12 -I -c "%CHECK%" >nul 2>&1
if not errorlevel 1 goto launcher
rem Skip Microsoft Store placeholders that can open the Store instead of Python.
for /f "delims=" %%P in ('where.exe python3.12.exe python3.exe python.exe 2^>nul ^| findstr.exe /i /v /l "Microsoft\WindowsApps"') do (
    "%%P" -I -c "%CHECK%" >nul 2>&1
    if not errorlevel 1 (
        set "PY=%%P"
        goto run
    )
)

echo Installing Python 3.12 in "%TOOLS%\python"...
if not exist "%UV%" (
    call :download_uv
    if errorlevel 1 goto failed
)
"%UV%" python install 3.12 --install-dir "%TOOLS%\python" --no-bin --no-registry --no-config --cache-dir "%TOOLS%\cache"
if errorlevel 1 goto failed
set "INSTALLED=1"
goto find_local

:launcher
py -3.12 -I "%SETUP_SCRIPT%"
exit /b %errorlevel%

:failed
exit /b 1

:run
"%PY%" -I "%SETUP_SCRIPT%"
exit /b %errorlevel%

:download_uv
set "ARCH=%PROCESSOR_ARCHITECTURE%"
if defined PROCESSOR_ARCHITEW6432 set "ARCH=%PROCESSOR_ARCHITEW6432%"
if /i "%ARCH%"=="AMD64" (
    set "TARGET=x86_64"
    set "SHA256=4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f"
) else if /i "%ARCH%"=="ARM64" (
    set "TARGET=aarch64"
    set "SHA256=8499027486706f43a068b484e8ff22cc2eafe84d9207da46de848832544ff404"
) else (
    echo Unsupported architecture. Set MODULAR_TWIN_PYTHON to a 64-bit Python 3.12 executable. 1>&2
    goto failed
)
set "URL=https://github.com/astral-sh/uv/releases/download/0.14.0/uv-%TARGET%-pc-windows-msvc.zip"
powershell.exe -NoProfile -NonInteractive -Command ^
    "$ErrorActionPreference = 'Stop';" ^
    "Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem;" ^
    "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12;" ^
    "$bytes = (New-Object Net.WebClient).DownloadData($env:URL);" ^
    "$hash = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($bytes)).Replace('-', '');" ^
    "if ($hash -ne $env:SHA256) { throw 'uv archive checksum mismatch' };" ^
    "$zip = [IO.Compression.ZipArchive]::new([IO.MemoryStream]::new($bytes));" ^
    "[void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($env:UV));" ^
    "[IO.Compression.ZipFileExtensions]::ExtractToFile($zip.GetEntry('uv.exe'), $env:UV)"
exit /b %errorlevel%
