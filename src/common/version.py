"""Identify the worker and shared sources even in a controller-only installation."""
import json
from pathlib import Path

from common.protocol import check, digest

VERSIONS = {"isaac": "6.3.0", "linear": "1"}
SRC = Path(__file__).resolve().parents[1]
# The release builder writes the expected worker digest into the controller archive.
SHARED = ("common/__init__.py", "common/contracts.py", "common/protocol.py", "common/version.py",
          "environments/__init__.py", "environments/warehouse/__init__.py",
          "environments/warehouse/usd_assets.py",
          "environments/warehouse/hour.py", "environments/warehouse/actuation.py",
          "environments/warehouse/geometry.py", "environments/warehouse/motion.py",
          "environments/warehouse/routes.py", "environments/warehouse/sources.py")
WORKER = ("physics_worker.py", "worker/__init__.py", "worker/main.py", "worker/physics.py",
          "worker/stage.py", "worker/camera.py")


def source_digest(paths, root=SRC):
    return digest([(name, (root / name).read_text(encoding="utf8")) for name in paths])


def worker_signature(root=SRC):
    shared = source_digest(SHARED, root)
    if (root / "worker").is_dir():
        implementation = source_digest(WORKER, root)
    else:
        release = root.parent / "release.json"
        check(release.is_file(), "Worker sources or controller release metadata required")
        meta = json.loads(release.read_text(encoding="utf8"))
        check(meta["role"] == "controller", "Incomplete worker installation")
        implementation = meta["worker_digest"]
    return digest([shared, implementation])
