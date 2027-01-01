"""Distribution checks use isolated interpreters, no SDKs or private source datasets."""
import ast
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from uuid import uuid4
from zipfile import ZipFile

from tls_fixture import issue_certificates, TEST_CLIENT

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


class Distribution(unittest.TestCase):
    def test_dependencies(self):
        # Check nested and deferred imports as well as module-level imports.
        packages = {p.name for p in SRC.iterdir() if p.is_dir() and (p / "__init__.py").exists()}
        packages.update({"main", "physics_worker"})
        allowed = {"common": {"common"}, "core": {"common", "core"},
                   "worker": {"worker", "common", "environments"},
                   "environments": {"environments", "common"}}
        for path in SRC.rglob("*.py"):
            group = path.relative_to(SRC).parts[0]
            if group == "physics_worker.py":
                group = "worker"
            admitted = allowed.get(group, packages - {"worker", "physics_worker"})
            for node in ast.walk(ast.parse(path.read_text(encoding="utf8"))):
                if isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                elif isinstance(node, ast.Import):
                    names = [n.name for n in node.names]
                else:
                    continue
                for name in names:
                    dep = name.partition(".")[0]
                    if dep in packages:
                        self.assertIn(dep, admitted, f"{path}:{node.lineno} imports {name}")

    @unittest.skipUnless(os.environ.get("MT_TEST_DIR"), "provide scratch directory")
    def test_archives(self):
        folder = Path(os.environ["MT_TEST_DIR"]).resolve() / uuid4().hex
        folder.mkdir()
        def run(*args, cwd=folder, env=None):
            p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, env=env, timeout=90)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            return p.stdout
        for target in ("a", "b"):
            run(sys.executable, "-B", ROOT / "packaging/build.py", "--version", "v0-test", "--out", target)
        hashes = (folder / "a/SHA256SUMS").read_text().splitlines()
        self.assertEqual(len(hashes), 3)
        for line in hashes:
            checksum, name = line.split()
            for build in ("a", "b"):
                self.assertEqual(hashlib.sha256((folder / build / name).read_bytes()).hexdigest(), checksum)
        sets = {}
        for role in ("controller", "worker", "full"):
            with ZipFile(folder / "a" / f"modular-twin-{role}-v0-test.zip") as archive:
                meta = json.loads(archive.read("release.json"))
                self.assertEqual(meta["role"], role)
                sets[role] = set(archive.namelist()) - {"release.json"}
                self.assertEqual(sets[role], set(meta["sha256"]))
                for path, checksum in meta["sha256"].items():
                    self.assertEqual(hashlib.sha256(archive.read(path)).hexdigest(), checksum)
                    self.assertFalse(path.startswith(("tests/", ".tools/", ".venv/", "datasets/", "outputs/")))
                    self.assertFalse(path.endswith((".pem", ".key", ".sqlite")))
                archive.extractall(folder / role)
        self.assertEqual(sets["full"], sets["controller"] | sets["worker"])
        self.assertFalse(any(n.startswith(("src/worker/", "src/physics_worker.py")) for n in sets["controller"]))
        self.assertFalse(any(n.startswith(("src/controller/", "src/core/", "src/radio/",
                                           "src/viewer/", "src/network/", "modules/"))
                             for n in sets["worker"]))
        helpers = {"setup/setup_certs." + ext for ext in ("py", "sh", "bat")}
        self.assertEqual({p for p in sets["worker"] if p.startswith("setup/")}, helpers)
        for role in sets:
            self.assertTrue(helpers <= sets[role])
            self.assertFalse(any(p.endswith((".csr", ".srl", ".crl", ".p12", ".pfx"))
                                 or p.startswith(("certs/", ".mt-ca/")) for p in sets[role]))
            help_text = run(sys.executable, "-I", "-B", "setup/setup_certs.py", "--help", cwd=folder / role)
            self.assertIn("register", help_text)
        self.assertIn("src/radio/matlab/mt_dwm.m", sets["controller"])
        self.assertIn("src/viewer/studio.html", sets["full"])
        python = ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"
        for role in ("full","controller"):
            root = folder / role
            run(sys.executable, "-B", "-m", "venv", "--without-pip", root / ".venv")
            output = run(root / python, "-B", "src/main.py", "--list-modules", cwd=root)
            self.assertIn("p1", output)
        full = folder / "full"
        run(full / python, "-B", *TEST_CLIENT, "--simulate", cwd=full)
        worker = folder / "worker"
        run(sys.executable, "-B", "-S", "src/physics_worker.py", "--help", cwd=worker)
        # Installed signatures must agree, and edited worker code must change the digest.
        probe = ("import sys; sys.path.insert(0,'src'); "
                 "from common.version import worker_signature; print(worker_signature())")
        def signature(root):
            return run(sys.executable, "-I", "-B", "-c", probe, cwd=root).strip()
        baseline = signature(full)
        self.assertEqual(signature(folder / "controller"), baseline)
        self.assertEqual(signature(worker), baseline)
        if os.environ.get("MT_OPENSSL"):
            issue_certificates(folder)
            self.round_trip(folder, python, run)
        with (worker / "src/worker/stage.py").open("a", encoding="utf8") as changed:
            changed.write("\n# intentional mismatch in extracted test copy\n")
        self.assertNotEqual(signature(worker), baseline)
        reject = (
            "import sys; sys.path.insert(0,'src')\n"
            "from worker.main import factory, FRAME\n"
            "try:\n"
            "    factory('linear')(dict(frame=FRAME,engine='linear',engine_version='1',"
            "worker_signature=sys.argv[1]))\n"
            "except ValueError as exc:\n"
            "    assert str(exc)=='Worker code mismatch', str(exc)\n"
            "else:\n"
            "    raise AssertionError('Modified worker accepted')\n"
        )
        run(sys.executable, "-I", "-B", "-c", reject, baseline, cwd=worker)

    def round_trip(self, folder, python, run):
        worker = folder / "worker"
        control = folder / "controller"
        cmd = [sys.executable, "-B", "-u", "-S", worker / "src/physics_worker.py",
               "--engine", "linear", "--listen", "127.0.0.1", "--port", "0",
               "--ca", "ca.pem", "--cert", "localhost.pem", "--key", "localhost.key",
               "--client-name", "controller"]
        env = dict(os.environ, MT_CA=str(folder / "ca.pem"), MT_CERT=str(folder / "controller.pem"),
                   MT_KEY=str(folder / "controller.key"))
        with subprocess.Popen(cmd, cwd=folder, stdout=subprocess.PIPE, text=True) as server:
            try:
                line = server.stdout.readline()
                self.assertIn("Worker listening", line)
                run(control / python, "-B", *TEST_CLIENT, "--simulate", "--remote", "localhost",
                    "--port", line.split()[-1], cwd=control, env=env)
                self.assertEqual(server.wait(timeout=15), 0)
            finally:
                if server.poll() is None:
                    server.terminate()
