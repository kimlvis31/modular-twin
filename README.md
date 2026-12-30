# modular-twin

The repository root contains the project configuration. Simulation source code
lives under `src/` and the environment setup scripts live under `setup/`.

## Setup

Use 64-bit Python 3.12.x with `venv` and `ensurepip`. If you have an older
project environment built with another Python version, deactivate it and move
`.venv` aside before running setup. The scripts never replace an existing
environment or change your system Python.

**Windows (PowerShell or Command Prompt)**

```bat
.\setup\setup.bat
.\.venv\Scripts\python.exe --version
```

**Linux, macOS, or Git Bash**

```sh
./setup/setup.sh
if [ -f .venv/bin/activate ]; then
    . .venv/bin/activate
else
    . .venv/Scripts/activate  # Git Bash on Windows
fi
python --version
```

Run these commands from the repository root. To select an interpreter
explicitly, set `MODULAR_TWIN_PYTHON` to the path of its executable.
Setup creates or reuses `.venv` and installs dependencies listed in
`requirements.txt`. Re-run setup when dependencies change.

On Windows, use `.\.venv\Scripts\Activate.ps1` in PowerShell or
`.venv\Scripts\activate.bat` in Command Prompt to activate the environment.
MATLAB and Isaac Sim are installed separately.
