"""Create or reuse the project environment without touching global packages."""

import os
from pathlib import Path
import subprocess
import sys
import venv


ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".venv"
PYTHON = ENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
REQUIREMENTS = ROOT / "requirements.txt"


def main():
    if sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32:
        sys.exit(
            f"64-bit Python 3.12 required. Found {sys.version.split()[0]} at {sys.executable}. "
            "Move any incompatible .venv aside and select a 3.12 interpreter."
        )
    if ENV.exists():
        if not (ENV / "pyvenv.cfg").is_file() or not PYTHON.is_file():
            sys.exit("Existing .venv is incomplete or for another OS. Move it aside first.")
    else:
        print(f"Creating {ENV}", flush=True)
        venv.EnvBuilder(with_pip=True).create(ENV)

    if not Path(sys.prefix).samefile(ENV):
        if "--in-venv" in sys.argv:
            sys.exit("The selected interpreter does not belong to this project's .venv.")
        sys.exit(subprocess.call([PYTHON, "-I", __file__, "--in-venv"], cwd=ROOT))

    pip = [PYTHON, "-I", "-m", "pip", "--require-virtualenv", "--disable-pip-version-check"]
    # --require-virtualenv prevents pip from falling back to a global install.
    subprocess.run([PYTHON, "-I", "--version"], check=True, cwd=ROOT)
    subprocess.run([*pip, "--version"], check=True, cwd=ROOT)
    lines = REQUIREMENTS.read_text(encoding="utf-8").splitlines()
    if any(line.partition("#")[0].strip() for line in lines):
        subprocess.run([*pip, "install", "-r", REQUIREMENTS], check=True, cwd=ROOT)
    print("Modular Twin environment ready.")


if __name__ == "__main__":
    main()
