"""Modular Twin entry point."""

from pathlib import Path
import platform
import sys


def main():
    env = Path(__file__).resolve().parents[1] / ".venv"
    if sys.prefix == sys.base_prefix or Path(sys.prefix).resolve() != env.resolve():
        sys.exit("Use run.bat or ./run.sh to start Modular Twin in its project environment.")
    if sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32:
        sys.exit("Modular Twin requires 64-bit Python 3.12. Check your .venv.")

    print(f"Modular Twin | Python {platform.python_version()} (64-bit)")
    print(f"Interpreter: {sys.executable}")


if __name__ == "__main__":
    main()
