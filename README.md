# modular-twin

Modular Twin is a Python workspace for digital twin simulation. The Python
package is named `modular_twin`.

## Setup

Run one of the following from the repository root. Python 3.12 or newer
with `venv` and `ensurepip` is required. Prefer 3.12 for future simulator
integration. Python alone is sufficient for the initial setup.

**Windows (PowerShell or Command Prompt)**

```bat
.\setup\setup.bat
.\.venv\Scripts\python.exe -c "import modular_twin; print(modular_twin.__file__)"
```

**Linux, macOS, or Git Bash**

```sh
./setup/setup.sh
if [ -f .venv/bin/activate ]; then
    . .venv/bin/activate
else
    . .venv/Scripts/activate  # Git Bash on Windows
fi
python -c "import modular_twin; print(modular_twin.__file__)"
```

The scripts create or reuse `.venv` at the repository root and install
dependencies from `requirements.txt` into that environment. The initial
dependency list is empty. Re-run setup after changing it.

Set `MODULAR_TWIN_PYTHON` to an interpreter path before the first setup to
select a specific Python version. To change versions or operating systems,
move the old `.venv` aside first. Never commit a virtual environment.

Activation is optional. Use `.\.venv\Scripts\Activate.ps1` in PowerShell,
`.venv\Scripts\activate.bat` in Command Prompt, or the shell command above.
MATLAB and Isaac Sim are separate installations and are not installed here.
