"""Manage a private Modular Twin CA and role-specific mTLS certificates."""
import argparse
import getpass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import warnings

DAYS = 365
ROOT = Path(__file__).resolve().parent.parent
OPENSSL = os.environ.get("MT_OPENSSL") or shutil.which("openssl")
if not OPENSSL and os.name == "nt":
    OPENSSL = str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git/usr/bin/openssl.exe")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def openssl(*args, data=b""):
    require(OPENSSL, "Install OpenSSL 3 or set MT_OPENSSL to its executable.")
    result = subprocess.run([OPENSSL, *args], input=data, capture_output=True, timeout=30)
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip()
        raise ValueError(f"OpenSSL {args[0]} failed. {detail}")
    return result.stdout


def directory(path):
    require(not path.is_symlink(), f"Refusing symlink directory {path}")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        require(path.stat().st_mode & 0o077 == 0, f"Restrict {path} to the owner with chmod 700.")
    return path


def save(path, data, replace=False):
    # Publish only a complete file. Never replace a private key.
    require(not path.is_symlink(), f"Refusing symlink {path}")
    fd, filename = tempfile.mkstemp(dir=path.parent)
    temp = Path(filename)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if replace:
            os.replace(temp, path)
        else:
            os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def identity(name):
    name = name.lower()
    require(len(name) <= 64 and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                                    for part in name.split(".")), "Use a DNS name of up to 64 characters.")
    require(not re.fullmatch(r"[\d.]+", name), "Use a name for the identity and --ip for addresses.")
    return name


def extensions(name, ips, role):
    names = ["DNS:" + identity(name)] + ["IP:" + str(ipaddress.ip_address(ip)) for ip in ips]
    require(all("%" not in n for n in names), "Scoped addresses are unsupported.")
    usage = "serverAuth" if role == "worker" else "clientAuth"
    return ("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
            f"extendedKeyUsage={usage}\nsubjectAltName={','.join(names)}\n").encode()


def fingerprint(data):
    return hashlib.sha256(data).hexdigest()


def ca_id(ca):
    return fingerprint(ssl.PEM_cert_to_DER_cert(ca.decode("ascii")))


def secret(new=False):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            password = getpass.getpass("CA passphrase: ")
            if new:
                require(len(password) >= 12, "Use at least 12 characters.")
                require(password == getpass.getpass("Repeat CA passphrase: "), "Passphrases differ.")
        except getpass.GetPassWarning as exc:
            raise ValueError("A private terminal is required for CA signing.") from exc
    return password.encode() + b"\n"


def create_request(folder, name, role):
    name = identity(name)
    directory(folder)
    key = folder / (role + ".key")
    request = folder / (role + ".csr")
    require(not key.is_symlink(), "Refusing a symlinked private key.")
    if not key.exists():
        require(not request.exists() and not (folder / (role + ".pem")).exists(),
                "Existing identity has no private key. Restore the key or enroll in a new directory.")
        save(key, openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256"))
    csr = openssl("req", "-new", "-key", key, "-subj", "/CN=" + name)
    save(request, csr, replace=True)
    return csr


def inspect_request(csr):
    require(len(csr) < 16384, "Request is too large.")
    openssl("req", "-verify", "-noout", data=csr)
    subject = openssl("req", "-noout", "-subject", "-nameopt", "RFC2253", data=csr).decode().strip()
    require(subject.startswith("subject=CN="), "Expected a single DNS common name.")
    name = identity(subject.split("=", 2)[2])
    key = openssl("req", "-pubkey", "-noout", data=csr)
    return name, fingerprint(openssl("pkey", "-pubin", "-outform", "DER", data=key))


def approve(prompt):
    require(input(prompt + " [y/N] ").strip().lower() in ("y", "yes"), "Approval declined.")


def sign(authority, csr, role, ips, password, expected=None):
    directory(authority)
    name, key_id = inspect_request(csr)
    openssl("x509", "-in", authority / "ca.pem", "-noout", "-checkend", str(DAYS * 86400))
    require(not expected or name == expected, "Unexpected request identity.")
    ext = extensions(name, ips, role)
    if role == "worker":
        print(f"Worker {name} | {DAYS} days | Public key SHA-256 {key_id}")
        print(ext.decode().splitlines()[-1])
        if (authority / "issued" / (name + ".pem")).exists():
            print("Renewal replaces the saved certificate. Older certificates remain valid until expiry.")
        approve("Sign this worker request?")
    with tempfile.TemporaryDirectory(dir=authority) as scratch:
        path = Path(scratch)
        (path / "request.csr").write_bytes(csr)
        (path / "extensions").write_bytes(ext)
        cert = openssl("x509", "-req", "-in", path / "request.csr", "-extfile", path / "extensions",
                       "-CA", authority / "ca.pem", "-CAkey", authority / "ca.key",
                       "-set_serial", "0x" + secrets.token_hex(16), "-days", str(DAYS),
                       "-passin", "stdin", "-sha256", data=password or secret())
        purpose = "sslserver" if role == "worker" else "sslclient"
        openssl("verify", "-trusted", authority / "ca.pem", "-purpose", purpose,
                "-verify_hostname", name, data=cert)
    return name, cert


def install(folder, ca, cert, role, name):
    directory(folder)
    trust = folder / "ca.pem"
    if trust.exists():
        require(not trust.is_symlink() and trust.read_bytes() == ca, "CA changed. Refusing replacement.")
    require(ca.count(b"-----BEGIN") == cert.count(b"-----BEGIN") == 1, "Expected single certificates.")
    key = folder / (role + ".key")
    require(not key.is_symlink(), "Refusing a symlinked private key.")
    purpose = "sslserver" if role == "worker" else "sslclient"
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        chain = Path(scratch) / "ca.pem"
        leaf = Path(scratch) / "leaf.pem"
        chain.write_bytes(ca)
        leaf.write_bytes(cert)
        openssl("verify", "-trusted", chain, "-purpose", purpose, "-verify_hostname", name, leaf)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if role == "worker" else ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_cert_chain(leaf, key)
    if not trust.exists():
        save(trust, ca)
    save(folder / (role + ".pem"), cert, replace=True)


def init(folder, authority, name):
    name = identity(name)
    require((not authority.exists() or not any(authority.iterdir())) and
            (not folder.exists() or not any(folder.iterdir())), "Use empty CA and certificate directories.")
    password = secret(new=True)
    directory(authority)
    directory(folder)
    with tempfile.TemporaryDirectory(dir=authority) as scratch:
        path = Path(scratch)
        key = openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256",
                      "-aes-256-cbc", "-pass", "stdin", data=password)
        save(path / "ca.key", key)
        ca = openssl("req", "-x509", "-new", "-key", path / "ca.key", "-passin", "stdin",
                     "-subj", "/CN=Modular Twin CA", "-days", "3650", "-sha256",
                     "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                     "-addext", "keyUsage=critical,keyCertSign,cRLSign", data=password)
        save(path / "ca.pem", ca)
        client = directory(path / "client")
        csr = create_request(client, name, "controller")
        _, cert = sign(path, csr, "controller", [], password, name)
        install(client, ca, cert, "controller", name)
        for f in (path / "ca.key", path / "ca.pem"):
            save(authority / f.name, f.read_bytes())
        for f in client.iterdir():
            save(folder / f.name, f.read_bytes())
    print(f"CA SHA-256 {ca_id(ca)}\nController {name} installed in {folder}")


def status(folder, authority):
    paths = [folder / "ca.pem", folder / "controller.pem", folder / "worker.pem"]
    paths += sorted((authority / "issued").glob("*.pem"))
    found = False
    for path in paths:
        if path.is_file():
            found = True
            end = openssl("x509", "-in", path, "-enddate", "-noout").decode().strip().split("=", 1)[1]
            days = int((ssl.cert_time_to_seconds(end) - time.time()) // 86400)
            state = "EXPIRED" if days < 0 else "EXPIRING" if days < 30 else "VALID"
            print(f"{state:9} {days:5} days  {path}  {end}")
    require(found, "No certificates found.")

def remote_task(request):
    root = Path.home() / "modular-twin"
    worker = root / "worker"
    require(not root.is_symlink() and not worker.is_symlink(), "Unexpected remote directory.")
    release = json.loads((worker / "release.json").read_text(encoding="utf8"))
    require(release["role"] == "worker", "Expected a Worker release.")
    folder = root / "certs"
    name = identity(request["name"])
    if request["action"] == "request":
        if (folder / "ca.pem").exists():
            require(ca_id((folder / "ca.pem").read_bytes()) == request["ca_id"], "Worker trusts another CA.")
        return {"csr": create_request(folder, name, "worker").decode()}
    require(request["action"] == "install", "Unknown enrollment action.")
    install(folder, request["ca"].encode(), request["cert"].encode(), "worker", name)
    return {"installed": ca_id((folder / "worker.pem").read_bytes())}


def ssh(host, **request):
    # Send this helper over a verified SSH channel. No installer or secret crosses it.
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.@-]*", host), "Use an SSH host or alias.")
    program = "ENROLLMENT = " + repr(request) + "\n" + Path(__file__).read_text(encoding="utf8")
    result = subprocess.run(
        ["ssh", "-T", "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes",
         "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=15",
         host, "python3 -I -B -"], input=program.encode(), stdout=subprocess.PIPE,
        timeout=90, check=True)
    return json.loads(result.stdout)


def issue_worker(args, authority):
    ca = (authority / "ca.pem").read_bytes()
    if args.command == "register":
        expected = identity(args.name or args.host.split("@")[-1])
        print(f"SSH host {args.host} | Worker {expected}")
        csr = ssh(args.host, action="request", name=expected, ca_id=ca_id(ca))["csr"].encode()
    else:
        expected = None
        csr = args.request.read_bytes()
    name, cert = sign(authority, csr, "worker", args.ip, None, expected)
    issued = directory(authority / "issued") / (name + ".pem")
    if args.command == "register":
        result = ssh(args.host, action="install", name=name, cert=cert.decode(), ca=ca.decode())
        require(result["installed"] == ca_id(cert), "Installed certificate fingerprint differs.")
        print(f"Worker key and certificate verified on {args.host}. No listener was started.")
    save(issued, cert, replace=True)
    print(f"Signed certificate {issued}\nCA certificate {authority / 'ca.pem'}\nCA SHA-256 {ca_id(ca)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, prog="setup_certs")
    parser.add_argument("--dir", type=Path, default=Path(os.getenv("MT_CERT_DIR", ROOT / "certs")),
                        help="Runtime certificate directory")
    parser.add_argument("--authority", type=Path, default=Path(os.getenv("MT_CA_DIR", ROOT / ".mt-ca")),
                        help="Private issuer directory on the administrator machine")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Create an encrypted CA and controller identity").add_argument(
        "--name", default="controller")
    commands.add_parser("status", help="Show local and issued certificate expiry dates")
    commands.add_parser("renew", help="Renew this controller using its current key")
    request = commands.add_parser("request", help="Create worker.csr using a new or existing local key")
    request.add_argument("--name", required=True)
    for action in ("register", "approve"):
        cmd = commands.add_parser(action, help="Enroll or renew via SSH" if action == "register"
                                  else "Sign a manually transferred worker CSR")
        if action == "register":
            cmd.add_argument("host", help="Trusted OpenSSH alias on a Linux worker")
            cmd.add_argument("--name", help="DNS name used by the controller, defaults to the alias")
        else:
            cmd.add_argument("request", type=Path)
        cmd.add_argument("--ip", action="append", default=[], help="Additional IP SAN, repeat as needed")
    cmd = commands.add_parser("install", help="Verify and install a signed worker certificate")
    cmd.add_argument("--ca", required=True, type=Path)
    cmd.add_argument("--cert", required=True, type=Path)
    cmd.add_argument("--fingerprint", required=True, help="CA SHA-256 from the administrator")
    args = parser.parse_args()
    folder, authority = args.dir.absolute(), args.authority.absolute()
    require(not folder.is_symlink() and not authority.is_symlink(), "Use real directories.")
    require(not folder.resolve().is_relative_to(authority.resolve()) and
            not authority.resolve().is_relative_to(folder.resolve()), "Keep CA and runtime directories separate.")
    if args.command == "init":
        init(folder, authority, args.name)
    elif args.command == "status":
        status(folder, authority)
    elif args.command == "request":
        csr = create_request(folder, args.name, "worker")
        print(f"Request {folder / 'worker.csr'}\nPublic key SHA-256 {inspect_request(csr)[1]}")
    elif args.command == "install":
        ca = args.ca.read_bytes()
        require(ca_id(ca) == args.fingerprint.lower(), "Wrong CA fingerprint.")
        name, _ = inspect_request((folder / "worker.csr").read_bytes())
        install(folder, ca, args.cert.read_bytes(), "worker", name)
        print(f"Installed worker {name} in {folder}")
    elif args.command == "renew":
        csr = (folder / "controller.csr").read_bytes()
        name, cert = sign(authority, csr, "controller", [], None)
        install(folder, (authority / "ca.pem").read_bytes(), cert, "controller", name)
        print(f"Renewed controller {name}")
    else:
        issue_worker(args, authority)


if __name__ == "__main__":
    try:
        if "ENROLLMENT" in globals():
            print(json.dumps(remote_task(ENROLLMENT)))
        else:
            main()
    except (OSError, ValueError, EOFError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"Certificate setup failed. {error}")
