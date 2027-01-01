"""Exercise certificate issuance without a real SSH connection or production CA."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import setup_certs as certs
sys.path.insert(0, str(ROOT / "src"))
from common.contracts import FRAME
from common.protocol import Client
from viewer.hour_remote import registered_targets
from tls_fixture import TEST_CLIENT


@unittest.skipUnless(os.getenv("MT_TEST_DIR") and certs.OPENSSL, "set MT_TEST_DIR and MT_OPENSSL")
class Certificates(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=os.environ["MT_TEST_DIR"], prefix="certificate check ")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.ca = self.root / "authority"
        self.client = self.root / "client"
        self.worker = self.root / "modular-twin" / "certs"
        self.enterContext(patch.object(certs.getpass, "getpass", return_value=secrets.token_hex(18)))
        self.enterContext(patch("builtins.input", return_value="y"))
        self.cli("init")
        self.assertIn(b"ENCRYPTED PRIVATE KEY", (self.ca / "ca.key").read_bytes())

    def cli(self, *args, worker=False, folder=None, authority=None):
        folder = folder or (self.worker if worker else self.client)
        argv = ["setup_certs", "--dir", str(folder), "--authority", str(authority or self.ca), *map(str, args)]
        with patch.object(sys, "argv", argv), redirect_stdout(StringIO()) as out:
            certs.main()
        return out.getvalue()

    def handshake(self, host, authenticated=True):
        # Real Python TLS state machines over memory BIOs, with no open port.
        client = ssl.create_default_context(cafile=str(self.client / "ca.pem"))
        if authenticated:
            client.load_cert_chain(self.client / "controller.pem", self.client / "controller.key")
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(self.worker / "worker.pem", self.worker / "worker.key")
        server.verify_mode = ssl.CERT_REQUIRED
        server.load_verify_locations(self.worker / "ca.pem")
        a, b = ssl.MemoryBIO(), ssl.MemoryBIO()
        c = client.wrap_bio(a, b, server_hostname=host)
        s = server.wrap_bio(b, a, server_side=True)
        for _ in range(10):
            try:
                c.do_handshake()
                s.do_handshake()
                self.assertIn(("DNS", "controller"), s.getpeercert()["subjectAltName"])
                return
            except ssl.SSLWantReadError:
                try:
                    s.do_handshake()
                except ssl.SSLWantReadError:
                    pass
        self.fail("TLS handshake did not complete")

    def simulate(self, use_directory=False):
        worker = self.worker
        cmd = [sys.executable, "-B", "-u", ROOT / "src/physics_worker.py", "--engine", "linear",
               "--listen", "127.0.0.1", "--port", "0", "--ca", worker / "ca.pem",
               "--cert", worker / "worker.pem", "--key", worker / "worker.key",
               "--client-name", "controller", "--sessions", "2"]
        env = dict(os.environ, MT_CA=str(self.client / "ca.pem"), MT_CERT=str(self.client / "controller.pem"),
                   MT_KEY=str(self.client / "controller.key"))
        if use_directory:
            for key in ("MT_CA", "MT_CERT", "MT_KEY"):
                del env[key]
            env["MT_CERT_DIR"] = str(self.client)
        with subprocess.Popen(cmd, cwd=self.root, stdout=subprocess.PIPE, text=True) as server:
            try:
                line = server.stdout.readline()
                self.assertIn("Worker listening", line)
                # The first mutually authenticated connection has the wrong
                # source signature. The next connection must still complete.
                ctx = ssl.create_default_context(cafile=self.client / "ca.pem")
                ctx.load_cert_chain(self.client / "controller.pem", self.client / "controller.key")
                with socket.create_connection(("127.0.0.1", int(line.split()[-1])), timeout=10) as raw:
                    with ctx.wrap_socket(raw, server_hostname="127.0.0.1") as sock:
                        payload = dict(engine="linear", engine_version="1", frame=FRAME,
                                       worker_signature="wrong", ticks_per_window=1, physics_hz=60)
                        with self.assertRaisesRegex(RuntimeError, "ENGINE_FAILED"):
                            Client(sock, "mismatch", "sim").call("open", payload=payload)
                client = [sys.executable, "-B", *TEST_CLIENT, "--simulate",
                          "--remote", "127.0.0.1", "--port", line.split()[-1]]
                result = subprocess.run(client, cwd=ROOT, env=env, capture_output=True, timeout=45)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(server.wait(timeout=15), 0)
            finally:
                if server.poll() is None:
                    server.terminate()

    def test_guided_home(self):
        fresh = self.root / "unconfigured"
        no_ca = self.root / "no issuer"
        with patch("builtins.input", side_effect=["0"]):
            home = self.cli(folder=fresh, authority=no_ca)
        self.assertIn("Start with 2", home)
        self.assertIn("Choose 5 only", home)
        self.assertNotIn("Manual Worker setup", home)
        self.assertNotIn(str(no_ca), home)
        with patch("builtins.input", side_effect=["a", "", "", "/back", "4", "0"]):
            out = self.cli(folder=fresh, authority=no_ca)
        self.assertIn("All tasks", out)
        self.assertIn("Step 1 of 3", out)
        self.assertIn("If you have no request yet, choose 2", out)
        self.assertFalse(fresh.exists())
        self.assertFalse(no_ca.exists())
        with patch("builtins.input", side_effect=["", "", str(self.client / "controller.csr"), "0"]):
            out = self.cli()
        self.assertIn("administrator PC", out)
        self.assertIn("That is this PC's request", out)
        self.assertFalse((self.client / "outgoing").exists())

    def test_controller_menu(self):
        self.cli("request", "--name", "worker.example", worker=True)
        self.cli("approve", self.worker / "worker.csr", "--ip", "127.0.0.1")
        ca = self.ca / "ca.pem"
        pin = certs.ca_id(ca.read_bytes())
        self.cli("install", "--ca", ca, "--cert", self.ca / "issued/worker.example.pem",
                 "--fingerprint", pin, worker=True)
        protected = {p: p.read_bytes() for d in (self.worker, self.client, self.ca)
                     for p in d.iterdir() if p.is_file()}
        pc = self.root / "second PC"
        no_ca = self.root / "no authority"
        with patch("builtins.input", side_effect=["invalid", "2", "/back", "", "", "0"]):
            out = self.cli(folder=pc, authority=no_ca)
        self.assertIn("Choose a number", out)
        self.assertIn("Cancelled", out)
        self.assertIn("Step 1 of 3", out)
        self.assertIn("administrator PC, open setup_certs and choose 3", out)
        self.assertIn("Keep controller.key on this PC", out)
        request = pc / "controller.csr"
        self.assertIn(str(request), out)
        self.assertNotIn(b"PRIVATE KEY", request.read_bytes())
        self.assertNotEqual((pc / "controller.key").read_bytes(), (self.client / "controller.key").read_bytes())
        with patch("builtins.input", side_effect=["", "", f'"{request}"', "missing", "1", "y", "0"]):
            signed = self.cli()
        self.assertIn("Step 2 of 3", signed)
        self.assertIn("Choose a listed Worker", signed)
        self.assertIn("new PC, open setup_certs and choose 4", signed)
        response, = (self.client / "outgoing").glob("*.pem")
        self.assertIn(str(response), signed)
        self.assertIn(pin, signed)
        self.assertNotIn(b"PRIVATE KEY", response.read_bytes())
        self.assertEqual(response.read_bytes().count(b"BEGIN CERTIFICATE"), 3)
        with patch("builtins.input", side_effect=["", str(request), str(response), "short", pin, "", "", "0"]):
            out = self.cli(folder=pc, authority=no_ca)
        self.assertIn("This PC has a request", out)
        self.assertIn("Step 3 of 3", out)
        self.assertIn("Choose a .pem file", out)
        self.assertIn("Expected 64 hexadecimal characters", out)
        self.assertIn("already has a Controller certificate", out)
        self.assertIn("Installed Controller", out)
        self.assertIn("VALID", out)
        self.assertFalse(no_ca.exists())
        self.assertEqual([n for n, _ in registered_targets(no_ca, pc)], ["Local", "worker.example"])
        self.assertEqual([n for n, _ in registered_targets(self.ca, pc)], ["Local", "worker.example"])
        self.handshake("worker.example")
        with patch.object(self, "client", pc):
            self.handshake("worker.example")
            self.simulate(use_directory=True)
        for p, original in protected.items():
            self.assertEqual(p.read_bytes(), original)

    def test_existing_menu_actions(self):
        admin = self.root / "another admin"
        authority = self.root / "another authority"
        with patch("builtins.input", side_effect=["5", "y", "", "", "6", "y", "0"]):
            out = self.cli(folder=admin, authority=authority)
        self.assertIn("Renewed controller", out)
        with patch("builtins.input", side_effect=["8", "worker.example", "0"]):
            self.cli(worker=True)
        request = self.worker / "worker.csr"
        with patch("builtins.input", side_effect=["9", "does-not-exist", str(request), "127.0.0.1", "y", "0"]):
            self.assertIn("Signed certificate", self.cli())
        ca = self.ca / "ca.pem"
        signed = self.ca / "issued/worker.example.pem"
        with patch("builtins.input", side_effect=["10", str(ca), str(signed), certs.ca_id(ca.read_bytes()), "0"]):
            self.assertIn("Installed worker", self.cli(worker=True))
        self.handshake("127.0.0.1")
        with patch("builtins.input", side_effect=["7", "lab", "", "127.0.0.1", "0"]), \
                patch.object(certs, "ssh", side_effect=ValueError("offline")) as ssh:
            self.assertIn("offline", self.cli())
            self.assertEqual(ssh.call_args.kwargs["name"], "lab")

    def test_controller_rejections_and_renewal(self):
        pc = self.root / "new"
        other = self.root / "unrelated"
        for machine in (pc, other):
            self.cli("controller-request", folder=machine)
        csr = pc / "controller.csr"
        with patch("builtins.input", return_value="n"), self.assertRaises(ValueError):
            self.cli("controller-approve", csr)
        with self.assertRaises(ValueError):
            self.cli("controller-approve", csr, "--name", "unexpected")
        self.assertFalse((self.client / "outgoing").exists())
        self.cli("controller-approve", csr)
        response, = (self.client / "outgoing").glob("*.pem")
        ca = (self.ca / "ca.pem").read_bytes()
        pin = certs.ca_id(ca)
        action = ("controller-install", response, "--fingerprint")
        with self.assertRaises(ValueError):
            self.cli(*action, "wrong", folder=pc)
        with self.assertRaises(ssl.SSLError):
            self.cli(*action, pin, folder=other)
        self.assertFalse((other / "ca.pem").exists())
        original = response.read_bytes()
        for invalid in (original + b"garbage", original + (self.client / "controller.pem").read_bytes()):
            response.write_bytes(invalid)
            with self.assertRaises(ValueError):
                self.cli(*action, pin, folder=pc)
        self.assertFalse((pc / "ca.pem").exists())
        response.write_bytes(original)
        self.cli(*action, pin, folder=pc)
        key = (pc / "controller.key").read_bytes()
        old = (pc / "controller.pem").read_bytes()
        self.cli("controller-request", folder=pc)
        self.cli("controller-approve", csr)
        self.cli(*action, pin, folder=pc)
        self.assertEqual(key, (pc / "controller.key").read_bytes())
        self.assertNotEqual(old, (pc / "controller.pem").read_bytes())
        self.assertEqual(len(list((self.ca / "controllers").glob("*.pem"))), 1)

    def test_manual(self):
        self.cli("request", "--name", "worker.example", worker=True)
        request = self.worker / "worker.csr"
        with patch("builtins.input", return_value="n"), self.assertRaises(ValueError):
            self.cli("approve", request)
        signed = self.ca / "issued" / "worker.example.pem"
        self.assertFalse(signed.exists())
        self.cli("approve", request, "--ip", "127.0.0.1")
        ca = self.ca / "ca.pem"
        install = ("install", "--cert", signed, "--ca", ca, "--fingerprint")
        with self.assertRaises(ValueError):
            self.cli(*install, "incorrect", worker=True)
        self.assertFalse((self.worker / "ca.pem").exists())
        with self.assertRaises(ValueError):
            self.cli("install", "--ca", ca, "--cert", self.client / "controller.pem",
                     "--fingerprint", certs.ca_id(ca.read_bytes()), worker=True)
        self.assertFalse((self.worker / "ca.pem").exists())
        self.cli(*install, certs.ca_id(ca.read_bytes()), worker=True)
        self.handshake("worker.example")
        self.handshake("127.0.0.1")
        other = self.root / "untrusted"
        with redirect_stdout(StringIO()):
            certs.init(other, self.root / "other-ca", "other")
        with patch.object(self, "client", other), self.assertRaises(ssl.SSLCertVerificationError):
            self.handshake("worker.example")
        self.simulate()
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.handshake("other.example")
        with self.assertRaises(ssl.SSLError):
            self.handshake("worker.example", authenticated=False)
        self.assertIn("worker.example.pem", self.cli("status"))
        old = (self.client / "controller.pem").read_bytes()
        with self.assertRaises(ValueError):
            self.cli("init")
        with patch.object(certs.getpass, "getpass", return_value="wrong"), self.assertRaises(ValueError):
            self.cli("renew")
        self.assertEqual(old, (self.client / "controller.pem").read_bytes())
        self.cli("renew")
        self.assertNotEqual(old, (self.client / "controller.pem").read_bytes())
        self.handshake("worker.example")

    def test_ssh(self):
        release = self.worker.parent / "worker"
        release.mkdir(parents=True)
        (release / "release.json").write_text(json.dumps({"role": "worker"}))
        run = subprocess.run
        calls = []

        def transport(cmd, **kw):
            if cmd[0] != "ssh":
                return run(cmd, **kw)
            self.assertIn("StrictHostKeyChecking=yes", cmd)
            self.assertEqual(cmd[-2:], ["lab", "python3 -I -B -"])
            self.assertNotIn(b"-----BEGIN PRIVATE KEY", kw["input"])
            self.assertNotIn(b"-----BEGIN ENCRYPTED PRIVATE KEY", kw["input"])
            calls.append(cmd)
            env = dict(os.environ, HOME=str(self.root), USERPROFILE=str(self.root))
            result = run([sys.executable, "-I", "-B", "-"], env=env, **kw)
            self.assertNotIn(b"PRIVATE KEY", result.stdout)
            return result

        with patch.object(certs.subprocess, "run", side_effect=transport):
            self.cli("register", "lab", "--name", "lab.example")
            self.handshake("lab.example")
            key = (self.worker / "worker.key").read_bytes()
            old = (self.worker / "worker.pem").read_bytes()
            self.cli("register", "lab", "--name", "lab.example")
            self.assertEqual(key, (self.worker / "worker.key").read_bytes())
            self.assertNotEqual(old, (self.worker / "worker.pem").read_bytes())
            with self.assertRaises(ValueError):
                certs.ssh("-oProxyCommand=invalid")
        self.assertEqual(len(calls), 4)
        self.assertFalse((self.worker / "ca.key").exists())
        self.assertFalse((self.ca / "worker.key").exists())
        self.handshake("lab.example")
