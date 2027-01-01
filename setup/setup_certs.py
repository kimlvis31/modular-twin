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
    require(re.fullmatch(rb"\s*-----BEGIN CERTIFICATE REQUEST-----[A-Za-z0-9+/=\s]+"
                         rb"-----END CERTIFICATE REQUEST-----\s*", csr),
            "Select a single certificate request (.csr).")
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
        require(not trust.is_symlink() and trust.read_bytes().replace(b"\r\n", b"\n") == ca.replace(b"\r\n", b"\n"),
                "CA changed. Refusing replacement.")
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
    paths += sorted((authority / "controllers").glob("*.pem"))
    paths += sorted((folder / "workers").glob("*.pem"))
    found = False
    for path in paths:
        if path.is_file():
            found = True
            end = openssl("x509", "-in", path, "-enddate", "-noout").decode().strip().split("=", 1)[1]
            days = int((ssl.cert_time_to_seconds(end) - time.time()) // 86400)
            state = "EXPIRED" if days < 0 else "EXPIRING" if days < 30 else "VALID"
            print(f"{state:9} {days:5} days  {path}  {end}")
    if (folder / "ca.pem").is_file():
        print(f"CA SHA-256 {ca_id((folder / 'ca.pem').read_bytes())}")
    require(found, "No certificates found. Join an existing Worker or initialize a new CA.")


def worker_identity(ca, cert):
    subject = openssl("x509", "-noout", "-subject", "-nameopt", "RFC2253", data=cert).decode().strip()
    require(subject.startswith("subject=CN="), "Expected a Worker certificate.")
    name = identity(subject.split("=", 2)[2])
    openssl("verify", "-trusted", ca, "-purpose", "sslserver", "-verify_hostname", name, data=cert)
    return name


def approve_controller(args, folder, authority):
    csr = args.request.read_bytes()
    name, key_id = inspect_request(csr)
    require(name == identity(args.name), "Unexpected Controller identity. Check the Worker client name.")
    ca_path = authority / "ca.pem"
    ca = openssl("x509", "-in", ca_path)
    workers = []
    for target in dict.fromkeys(args.worker):
        target = identity(target)
        cert = openssl("x509", "-in", authority / "issued" / (target + ".pem"))
        require(worker_identity(ca_path, cert) == target, "Wrong Worker certificate.")
        workers.append(cert)
        print(f"Include replay target {target}")
    print(f"Controller {name} | {DAYS} days | Public key SHA-256 {key_id}")
    approve("Does this match the requesting PC and do you approve client access?")
    _, cert = sign(authority, csr, "controller", [], None, name)
    # Keep client certificates out of the directory used for Worker discovery.
    save(directory(authority / "controllers") / (key_id + ".pem"), cert, replace=True)
    response = directory(directory(folder) / "outgoing") / f"controller-{key_id[:16]}.pem"
    save(response, b"".join([cert, ca, *workers]), replace=True)
    print(f"Send only this public file to the new PC:\n{response}")
    print(f"Confirm CA SHA-256 separately:\n{ca_id(ca)}")


def install_controller(args, folder):
    # The file contains public PEM blocks in order: client, CA, optional Workers.
    data = args.response.read_bytes().replace(b"\r\n", b"\n").strip() + b"\n"
    blocks = re.findall(rb"-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]+"
                        rb"-----END CERTIFICATE-----\n", data)
    require(len(blocks) >= 2 and b"".join(blocks) == data, "Expected a Controller response PEM.")
    cert, ca, *workers = blocks
    require(ca_id(ca) == args.fingerprint.lower(), "Wrong CA fingerprint.")
    name, _ = inspect_request((folder / "controller.csr").read_bytes())
    targets = {}
    if workers:
        with tempfile.TemporaryDirectory(dir=folder) as scratch:
            chain = Path(scratch) / "ca.pem"
            chain.write_bytes(ca)
            for worker in workers:
                target = worker_identity(chain, worker)
                require(target not in targets, "Duplicate Worker in response.")
                targets[target] = worker
    install(folder, ca, cert, "controller", name)
    for target, worker in targets.items():
        save(directory(folder / "workers") / (target + ".pem"), worker, replace=True)
        print(f"Replay target {target} requires a matching SSH alias on this PC.")
    print(f"Installed Controller {name} in {folder}")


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


def execute(args, folder, authority):
    if args.command == "init":
        init(folder, authority, args.name)
    elif args.command == "status":
        status(folder, authority)
    elif args.command in ("request", "controller-request"):
        role = "worker" if args.command == "request" else "controller"
        name = args.name
        if role == "controller" and (folder / "controller.csr").exists():
            current, _ = inspect_request((folder / "controller.csr").read_bytes())
            require(current == identity(name), f"Existing Controller identity is {current}.")
        csr = create_request(folder, name, role)
        print(f"Send only this request to the administrator:\n{folder / (role + '.csr')}")
        print(f"Confirm public key SHA-256 separately:\n{inspect_request(csr)[1]}")
    elif args.command == "controller-approve":
        approve_controller(args, folder, authority)
    elif args.command == "controller-install":
        install_controller(args, folder)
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


MENU = (
    ("status", "Check certificate expiry and CA fingerprint"),
    ("controller-request", "New PC     | Create a Controller request"),
    ("controller-approve", "Admin PC   | Sign a Controller request"),
    ("controller-install", "New PC     | Install the signed response"),
    ("init", "Create a new CA and first Controller"),
    ("renew", "Renew this administrator's Controller"),
    ("register", "Register or renew a Worker over SSH"),
    ("request", "Worker     | Create a manual request"),
    ("approve", "Admin PC   | Sign a Worker request"),
    ("install", "Worker     | Install a signed certificate"),
)


class Cancelled(Exception):
    pass


def ask(label, default=None):
    while True:
        suffix = f" [{default}]" if default else ""
        value = input(f"{label}{suffix} > ").strip()
        if value.lower() == "/back":
            raise Cancelled
        if value or default is not None:
            return value or default
        print("Enter a value or type /back.")


def ask_path(label):
    while True:
        path = Path(ask(label).strip('"')).expanduser()
        if path.is_file():
            return path
        print("File not found. Paste the full path, including the filename.")


def questions(command, folder, authority):
    args = argparse.Namespace(command=command)
    if command in ("controller-approve", "approve", "register", "renew"):
        require((authority / "ca.key").is_file() and (authority / "ca.pem").is_file(),
                "Use the original administrator PC for this step. Do not copy the CA key.")
    if command == "init":
        print("This creates a new CA. To join an existing Worker choose 2 instead.")
        approve("Create a new CA on this PC?")
        print("Choose a new CA passphrase with at least 12 characters.")
    if command in ("init", "controller-request", "controller-approve"):
        args.name = ask("Client name accepted by the Worker (keep the default for replay)", "controller")
    if command in ("controller-approve", "approve"):
        print("Compare the public key fingerprint with the requester before signing.")
        args.request = ask_path("Request file (.csr)")
    if command == "controller-approve":
        names = sorted(p.stem for p in (authority / "issued").glob("*.pem"))
        args.worker = []
        if names:
            print("Available replay targets: " + ", ".join(names))
            selected = ask("Include targets by name, comma separated, or - for none",
                           names[0] if len(names) == 1 else "-")
            if selected != "-":
                args.worker = [n.strip() for n in selected.split(",")]
                require(all(n in names for n in args.worker), "Choose names from the displayed list.")
    if command in ("install", "controller-install"):
        role = "worker" if command == "install" else "controller"
        require(all((folder / (role + ext)).is_file() for ext in (".csr", ".key")),
                f"Create a {role} request on this PC first.")
        if role == "controller":
            args.response = ask_path("Signed Controller response (.pem)")
        else:
            args.ca = ask_path("CA certificate (.pem)")
            args.cert = ask_path("Signed Worker certificate (.pem)")
        args.fingerprint = ask("CA SHA-256 confirmed separately with the administrator")
        if (folder / (role + ".pem")).exists():
            approve(f"Replace the installed {role} certificate using the existing key?")
    if command == "register":
        args.host = ask("Verified SSH alias or user@host")
        args.name = ask("Worker DNS name", args.host.split("@")[-1])
    if command == "request":
        args.name = ask("Worker DNS name")
    if command in ("approve", "register"):
        args.ip = ask("Worker IP addresses separated by spaces (Enter to skip)", "").split()
        extensions(getattr(args, "name", "worker"), args.ip, "worker")
    if command == "renew":
        approve("Renew the local Controller using its existing key?")
    return args


def menu(folder, authority):
    print(f"Certificate directory: {folder}\nCA directory: {authority}")
    next_steps = {
        "controller-request": "Next: on the administrator PC choose 3. Keep controller.key on this PC.",
        "controller-approve": "Next: on the requesting PC choose 4. Keep the CA key here.",
        "controller-install": "Ready. Choose 1 to check expiry. Reopen Replay to see the new targets.",
        "request": "Next: on the administrator PC choose 9.",
        "approve": "Next: on the Worker choose 10.",
    }
    while True:
        print("\n  Modular Twin  |  Certificates")
        for number, (_, label) in enumerate(MENU, 1):
            if number == 2:
                print("\n  Join an existing Worker  (2 -> 3 -> 4)")
            elif number == 5:
                print("\n  Administrator")
            elif number == 8:
                print("\n  Manual Worker setup")
            print(f"  {number:2}  {label}")
        print("\n   0  Exit     /back  Cancel a prompt")
        try:
            choice = input("Select a number > ").strip()
            if choice.lower() in ("0", "q", "exit"):
                return
            if choice not in {str(i) for i in range(1, len(MENU) + 1)}:
                print("Choose a number from 0 to 10.")
                continue
            command, label = MENU[int(choice) - 1]
            print(f"\n{label}")
            execute(questions(command, folder, authority), folder, authority)
            if command in next_steps:
                print(next_steps[command])
        except Cancelled:
            print("Cancelled.")
            continue
        except EOFError:
            return
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            print(f"Could not complete this step: {error}")
        try:
            if input("\nEnter to return to the menu, or 0 to exit > ").strip() == "0":
                return
        except EOFError:
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__, prog="setup_certs")
    parser.add_argument("--dir", type=Path, default=Path(os.getenv("MT_CERT_DIR", ROOT / "certs")),
                        help="Runtime certificate directory")
    parser.add_argument("--authority", type=Path, default=Path(os.getenv("MT_CA_DIR", ROOT / ".mt-ca")),
                        help="Private issuer directory on the administrator machine")
    commands = parser.add_subparsers(dest="command", help="Omit to open the interactive menu")
    cmd = commands.add_parser("controller-request", help="Request access from an additional PC")
    cmd.add_argument("--name", default="controller")
    cmd = commands.add_parser("controller-approve", help="Sign a new Controller request on the CA machine")
    cmd.add_argument("request", type=Path)
    cmd.add_argument("--name", default="controller", help="Expected client DNS name")
    cmd.add_argument("--worker", action="append", default=[], help="Include a registered replay target (repeatable)")
    cmd = commands.add_parser("controller-install", help="Install the public response on the requesting PC")
    cmd.add_argument("response", type=Path)
    cmd.add_argument("--fingerprint", required=True, help="CA SHA-256 from the administrator")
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
    if args.command is None:
        menu(folder, authority)
    else:
        execute(args, folder, authority)


if __name__ == "__main__":
    try:
        if "ENROLLMENT" in globals():
            print(json.dumps(remote_task(ENROLLMENT)))
        else:
            main()
    except KeyboardInterrupt:
        sys.exit("Cancelled.")
    except (OSError, ValueError, EOFError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"Certificate setup failed. {error}")
