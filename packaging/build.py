"""Build reproducible role archives from the project tree. Standard library only."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))
from common.version import SHARED, WORKER, VERSIONS, source_digest, worker_signature

ROLES = ("controller", "worker", "full")
EXTENSIONS = {".py", ".m", ".json", ".md", ".sh", ".bat", ".html", ".txt", ".usda"}


def select(role):
    spec = json.loads((HERE / f"{role}.json").read_text(encoding="utf8"))
    paths = {"src/" + file for file in SHARED}
    paths.update(("LICENSE", "docs/deployment.md"))
    for parent in spec.get("combine", []):
        if role != "full" or parent not in ROLES[:2]:
            raise ValueError("Only Full can combine Controller and Worker")
        paths.update(select(parent))
    for pattern in spec["include"]:
        matches = [p for p in ROOT.glob(pattern) if p.is_file()]
        if not matches:
            raise ValueError(f"Missing {role} input: {pattern}")
        paths.update(p.relative_to(ROOT).as_posix() for p in matches)
    # Only the files checked by the library scenario, when distributed together.
    if (ROOT / "assets/warehouse/A03.usda").is_file():
        paths.add("assets/warehouse/A03.usda")
        for name in ("Forklift", "Worker", "Pallet", "Freight", "Inbound", "Outbound"):
            paths.add(f"assets/warehouse/library/{name}.usda")
    for name in paths:
        path = ROOT / name
        if (not path.is_file() or path.resolve() != path or
                any(part.startswith(".") or part in ("__pycache__", "outputs", "datasets")
                    for part in Path(name).parts) or
                (name != "LICENSE" and path.suffix not in EXTENSIONS)):
            raise ValueError(f"Invalid or missing release file: {name}")
    expected = {"src/" + f for f in WORKER}
    if role == "controller" and paths & expected:
        raise ValueError("Controller must not bundle worker code")
    implementation = {p for p in paths if p.startswith("src/worker/") or p == "src/physics_worker.py"}
    if role != "controller" and implementation != expected:
        raise ValueError("Update the worker signature list to match the package")
    return paths


def make_zip(role, version, out):
    paths = select(role)
    files = {}
    for name in sorted(paths):
        body = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
        if name.endswith(".bat"):
            body = body.replace(b"\n", b"\r\n")
        files[name] = body
    metadata = dict(role=role, version=version, engines=VERSIONS, worker_digest=source_digest(WORKER),
                    worker_signature=worker_signature(),
                    sha256={n: hashlib.sha256(b).hexdigest() for n, b in files.items()})
    files["release.json"] = (json.dumps(metadata, indent=2, sort_keys=True) + "\n").encode()
    filename = out / f"modular-twin-{role}-{version}.zip"
    with ZipFile(filename, "x") as archive:
        for name, data in files.items():
            entry = ZipInfo(name)  # fixed timestamp, independent of source mtimes
            entry.create_system = 3
            entry.external_attr = (0o100755 if name.endswith(".sh") else 0o100644) << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED)
    return filename


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--out", type=Path, required=True, help="A new or empty output directory")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}", args.version):
        parser.error("Use a short version without path separators")
    args.out.mkdir(parents=True, exist_ok=True)
    if any(args.out.iterdir()):
        parser.error("Choose a new or empty output directory")
    sums = []
    for role in ROLES:
        archive = make_zip(role, args.version, args.out)
        sums.append(hashlib.sha256(archive.read_bytes()).hexdigest() + "  " + archive.name)
        print(archive)
    (args.out / "SHA256SUMS").write_text("\n".join(sums) + "\n", encoding="ascii", newline="\n")


if __name__ == "__main__":
    main()
