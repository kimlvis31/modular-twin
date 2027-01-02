"""Discover module metadata and load a selected module and its adapter on demand."""

from dataclasses import dataclass
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import sys


MODULES = Path(__file__).resolve().parents[2] / "modules"


@dataclass(frozen=True)
class ModuleSpec:
    directory: Path
    metadata: dict

    def load(self):
        """Create a fresh algorithm instance with its own adapter."""
        algorithm = self._import("module").Module()
        return self._import("adapter").Adapter(algorithm)

    def _import(self, stem):
        name = f"_modular_twin_{self.directory.parent.name}_{self.directory.name}_{stem}"
        if name in sys.modules:
            return sys.modules[name]
        spec = spec_from_file_location(name, self.directory / f"{stem}.py")
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load {stem}.py in {self.directory}")
        module = module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            del sys.modules[name]
            raise
        return module


def discover():
    """Read manifests without importing algorithm code or its dependencies."""
    registry = {}
    for manifest in sorted(MODULES.glob("*/metadata.json")):
        directory = manifest.parent
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("id") != directory.name:
                raise ValueError("id must match the module directory name")
            for field in ("name", "version", "status"):
                if not isinstance(data.get(field), str) or not data[field].strip():
                    raise ValueError(f"missing or invalid {field}")
            for field in ("inputs", "outputs"):
                ports = data.get(field)
                if not isinstance(ports, dict) or not all(
                    port and isinstance(schema, str) and schema for port, schema in ports.items()
                ):
                    raise ValueError(f"{field} must map port names to schema IDs")
            for filename in ("module.py", "adapter.py"):
                if not (directory / filename).is_file():
                    raise ValueError(f"missing {filename}")
        except (OSError, ValueError) as error:
            raise ValueError(f"{manifest}: {error}") from error
        registry[data["id"]] = ModuleSpec(directory, data)
    return registry
