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

    if "--list-modules" in sys.argv[1:]:
        from module_registry import discover

        try:
            modules = discover()
        except ValueError as error:
            sys.exit(str(error))
        for module_id, spec in modules.items():
            info = spec.metadata
            print(f"{module_id}  {info['name']}  {info['version']}  [{info['status']}]")


if __name__ == "__main__":
    main()
