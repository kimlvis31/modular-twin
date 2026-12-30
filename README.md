# modular-twin

Simulation source code lives in `src/`. Run the setup script for your platform
from the repository root.

## Windows (PowerShell or Command Prompt)

```bat
.\setup\setup.bat
.\.venv\Scripts\python.exe --version
```

To activate the environment, run `.\.venv\Scripts\Activate.ps1` in PowerShell
or `.venv\Scripts\activate.bat` in Command Prompt.

## Linux, macOS, or Git Bash

```sh
./setup/setup.sh
if [ -f .venv/bin/activate ]; then
    . .venv/bin/activate
else
    . .venv/Scripts/activate  # Git Bash on Windows
fi
python --version
```

## Run

From the repository root, use `.\run.bat` on Windows or `./run.sh` on
Linux, macOS and Git Bash. Both launch `src/main.py` with the project's
`.venv` and forward command-line arguments. No activation is needed.

The current entry point checks the environment and prints the Python version
and interpreter path. It does not start a simulation.

## What setup does

1. Reuses the project's `.venv` if present. Setup stops if it is incomplete
   or incompatible. It never replaces an existing environment.
2. To create a new environment, checks for 64-bit Python 3.12 with `venv`
   and `ensurepip` in `.tools/python/` and on your machine. To choose a
   specific interpreter, set `MODULAR_TWIN_PYTHON` to its absolute path.
3. If no suitable interpreter is found, downloads a checksum-verified
   [uv 0.14.0](https://github.com/astral-sh/uv/releases/tag/0.14.0) to
   `.tools/uv/` and installs Python 3.12 in `.tools/python/`. This requires
   internet access. Setup leaves the system Python, PATH and Windows
   registry unchanged.
4. Creates `.venv` if needed and installs packages from `requirements.txt`.
   Run setup again when dependencies change.

The automatic download supports x86-64 and ARM64. Windows uses PowerShell,
including when launched from Git Bash. Linux and macOS need `curl`, `tar`
and either `sha256sum` or `shasum`.

Git ignores both `.tools/` and `.venv/`. Keep `.tools/python/` in place
while the environment uses it. MATLAB and Isaac Sim are installed separately.
