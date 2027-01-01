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
            password = getpass.getpass("New CA passphrase > " if new else "Administrator CA passphrase > ")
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
    print(f"\nReview access for {name} for {DAYS} days.")
    print(f"Public key SHA-256\n{key_id}")
    print("Compare this value with the one on the new PC by phone or in person.")
    print("If they match, type y and enter the CA passphrase you set on this PC.")
    approve("Grant this PC access?")
    _, cert = sign(authority, csr, "controller", [], None, name)
    # Keep client certificates out of the directory used for Worker discovery.
    save(directory(authority / "controllers") / (key_id + ".pem"), cert, replace=True)
    response = directory(directory(folder) / "outgoing") / f"controller-{key_id[:16]}.pem"
    save(response, b"".join([cert, ca, *workers]), replace=True)
    print(f"\nApproval complete. Send only this file back to the new PC.\n{response}")
    print(f"\nGive the new PC user this CA SHA-256 separately, by phone or in person.\n{ca_id(ca)}")


def install_controller(args, folder):
    # The file contains public PEM blocks in order: client, CA, optional Workers.
    data = args.response.read_bytes().replace(b"\r\n", b"\n").strip() + b"\n"
    blocks = re.findall(rb"-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]+"
                        rb"-----END CERTIFICATE-----\n", data)
    require(len(blocks) >= 2 and b"".join(blocks) == data, "Expected a Controller response PEM.")
    cert, ca, *workers = blocks
    require(ca_id(ca) == args.fingerprint.lower(),
            "CA fingerprint mismatch. Confirm the CA SHA-256 with the administrator and check the response file.")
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
    print("Certificate setup is complete. The Worker connection has not been tested.")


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
        print(f"\nRequest ready. Send only this file to the administrator PC.\n{folder / (role + '.csr')}")
        print(f"\nCompare this public key SHA-256 with the administrator by phone or in person.\n{inspect_request(csr)[1]}")
        print(f"Keep {role}.key on this PC. Never send the entire folder.")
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


MENU = {
    "1": ("status", "Check certificate expiry dates and the CA fingerprint"),
    "2": ("controller-request", "Request access to an existing Worker from this PC"),
    "3": ("controller-approve", "Approve a request from another PC (.csr)"),
    "4": ("controller-install", "Install the approval file from the administrator (.pem)"),
    "5": ("init", "Set up the first administrator PC for a new system"),
    "6": ("renew", "Renew this administrator PC's certificate"),
    "7": ("register", "Register or renew a Worker over SSH"),
    "8": ("request", "Worker machine - create a request for the administrator"),
    "9": ("approve", "Administrator PC - sign a Worker request"),
    "10": ("install", "Worker machine - install the signed certificate"),
}


def home_screen(folder, authority):
    """Suggest a starting point from local files only. Never contact a Worker here."""
    print("\n  Modular Twin  /  Certificate setup")
    print("  " + "-" * 58)
    if (authority / "ca.key").is_file() and (authority / "ca.pem").is_file():
        print("  This is an administrator PC. Adding another PC?")
        print("  On the new PC, open setup_certs and choose 2 first.")
        print("  Once you receive controller.csr, approve it here.")
        options = ("3", "7", "1")
    elif (folder / "worker.key").is_file() and not (folder / "controller.key").is_file():
        if (folder / "worker.pem").is_file():
            print("  This machine has a Worker certificate.")
            print("  To add a PC, start setup_certs on that PC and choose 2.")
            options = ("1", "8")
        else:
            print("  Waiting for the administrator to sign the Worker request.")
            print(f"  Send this file for approval with option 9 on the administrator PC.\n  {folder / 'worker.csr'}")
            options = ("10", "8")
    elif (folder / "controller.pem").is_file() and (folder / "controller.key").is_file():
        print("  This PC already has a Controller certificate.")
        print("  To renew it, use 2 here, 3 on the administrator PC, then 4 here.")
        options = ("1", "2", "4")
    elif (folder / "controller.csr").is_file() and (folder / "controller.key").is_file():
        print("  This PC has a request. Send only this file to the administrator.")
        print(f"  {folder / 'controller.csr'}")
        print("  Ask them to choose 3 on their PC. When you get the .pem file")
        print("  and a separate CA SHA-256 fingerprint, choose 4 here.")
        options = ("4", "2")
    elif any((folder / f"controller.{ext}").exists() for ext in ("pem", "key", "csr")):
        print("  Controller setup is incomplete. Check the files in")
        print(f"  {folder}")
        print("  If the private key is missing, contact your administrator.")
        options = ("1", "2")
    else:
        print("  Want to use a Worker that someone has already set up?")
        print("  Start with 2 on this PC. You will send a request to the PC")
        print("  that first set up the Worker, then install its reply here.")
        print("\n  Choose 5 only if you are setting up a brand-new system.")
        options = ("2", "5")
    print()
    for number in options:
        print(f"  [{number}]  {MENU[number][1]}")
    print("\n  [A]  All tasks and file locations     [0]  Exit")
    return options[0]


def all_tasks(folder, authority):
    print("\n  Modular Twin  /  All tasks")
    for number, (_, label) in MENU.items():
        if number == "2":
            print("\n  Add a PC to an existing Worker")
        elif number == "5":
            print("\n  Administrator tools")
        elif number == "8":
            print("\n  Manual Worker setup without SSH")
        print(f"  [{number:>2}]  {label}")
    print(f"\n  Certificates    {folder}\n  CA files        {authority}")
    print("\n  [Enter]  Back     [0]  Exit")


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


def ask_path(label, suffix):
    while True:
        path = Path(ask(label).strip('"').strip("'")).expanduser()
        if path.suffix.lower() != suffix:
            print(f"Choose a {suffix} file. Never select a .key file.")
        elif path.is_file():
            return path
        else:
            print("File not found. Paste the full path, including the filename.")


def ask_fingerprint():
    print("Ask the administrator for the CA SHA-256 separately from the file.")
    print("Use the 64-character value shown on the administrator PC after approval.")
    while True:
        value = ask("Paste the CA SHA-256").replace(":", "").replace(" ", "")
        if re.fullmatch("[a-fA-F0-9]{64}", value):
            return value
        print("Expected 64 hexadecimal characters. Paste just the value, without its label.")


def questions(command, folder, authority):
    args = argparse.Namespace(command=command)
    print("  Press Enter for a default in brackets. Type /back to cancel.\n")
    if command in ("controller-approve", "approve", "register", "renew"):
        require((authority / "ca.key").is_file() and (authority / "ca.pem").is_file(),
                "Open setup_certs on the PC that first set up the Worker. Keep the CA key there.")
    if command == "controller-request":
        print("Step 1 of 3  /  On the PC that needs access")
        print("This creates a request file. You will send it to the administrator.")
        if (folder / "controller.key").is_file():
            print("Your existing key stays on this PC and will be reused.")
    if command == "controller-approve":
        print("Step 2 of 3  /  On the original administrator PC")
        print("Have the new PC's controller.csr and your CA passphrase ready.")
        print("Keep the received file in Downloads so it cannot replace your own request.")
    if command == "init":
        print("This creates a new CA. To join an existing Worker choose 2 instead.")
        approve("Create a new CA on this PC?")
        print("Choose a new CA passphrase with at least 12 characters.")
    if command in ("init", "controller-request", "controller-approve"):
        print("Press Enter to use 'controller' for Replay or a standard Worker.")
        print("Only change this if your administrator gave you a custom client name.")
        args.name = ask("Client name configured on the Worker", "controller")
    if command in ("controller-approve", "approve"):
        print("Paste the full path or drag the received file into this window.")
        args.request = ask_path("Request file (.csr)", ".csr")
        if command == "controller-approve":
            require(args.request.resolve() != (folder / "controller.csr").resolve(),
                    "That is this PC's request. Select the request sent from the new PC.")
    if command == "controller-approve":
        names = sorted(p.stem for p in (authority / "issued").glob("*.pem"))
        args.worker = []
        if names:
            print("\nWhich Workers should appear in Replay on the new PC?")
            for i, name in enumerate(names, 1):
                print(f"  [{i}] {name}")
            print("  [0] Skip Replay setup. This list does not restrict access.")
            choices = {str(i): name for i, name in enumerate(names, 1)}
            while True:
                selected = ask("Worker numbers or names, separated by commas", "1" if len(names) == 1 else None)
                if selected in ("0", "-"):
                    break
                args.worker = [choices.get(n.strip(), n.strip()) for n in selected.split(",")]
                if all(n in names for n in args.worker):
                    break
                print("Choose a listed Worker, or enter 0 to skip.")
    if command in ("install", "controller-install"):
        role = "worker" if command == "install" else "controller"
        require(all((folder / (role + ext)).is_file() for ext in (".csr", ".key")),
                "Return to the PC that created controller.csr. If you have no request yet, choose 2."
                if role == "controller" else "Create a request on the Worker machine with option 8 first.")
        if role == "controller":
            print("Step 3 of 3  /  Back on the PC that made the request")
            print("Use the .pem file the administrator sent back after approving your request.")
            print("Paste the full path or drag the file into this window.")
            args.response = ask_path("Approval file (.pem)", ".pem")
        else:
            print("Use the two public files returned by the administrator in option 9.")
            args.ca = ask_path("CA certificate (.pem)", ".pem")
            args.cert = ask_path("Signed Worker certificate (.pem)", ".pem")
        args.fingerprint = ask_fingerprint()
        if (folder / (role + ".pem")).exists():
            approve(f"Replace the installed {role} certificate using the existing key?")
    if command == "register":
        print("Use an SSH host you have already connected to from this PC.")
        print("The Worker will create its own key. You will approve its request here.")
        args.host = ask("Verified SSH alias or user@host")
        args.name = ask("Worker DNS name", args.host.split("@")[-1])
    if command == "request":
        print("Enter the name the Controller will use to reach this Worker.")
        args.name = ask("Worker DNS name")
    if command in ("approve", "register"):
        print("If clients connect by IP, include each address they use, including on renewal.")
        args.ip = ask("Worker IP addresses separated by spaces (Enter to skip)", "").split()
        extensions(getattr(args, "name", "worker"), args.ip, "worker")
    if command == "renew":
        approve("Renew the local Controller using its existing key?")
    return args


def menu(folder, authority):
    next_steps = {
        "controller-request": "On the administrator PC, open setup_certs and choose 3.\n"
                              "Return to this PC with the signed .pem file and choose 4.",
        "controller-approve": "On the new PC, open setup_certs and choose 4.\n"
                              "Keep the .mt-ca folder and passphrase on this PC.",
        "controller-install": "Choose 1 to check expiry. Reopen Replay to see the selected Workers.",
        "init": "For an existing SSH connection to a Worker, choose 7 here.\n"
                "For manual setup, choose 8 on the Worker machine.",
        "renew": "Choose 1 to check the new expiry date.",
        "register": "The Worker is registered. Start its listener when you want to run a simulation.",
        "request": "On the administrator PC, open setup_certs and choose 9.",
        "approve": "Send both public .pem files to the Worker. Confirm the CA SHA-256 separately.\n"
                   "On the Worker machine, choose 10.",
        "install": "Restart the Worker listener to load its certificate.",
    }
    while True:
        try:
            default = home_screen(folder, authority)
            choice = input(f"\n  Choose a task or press Enter for [{default}] > ").strip().lower() or default
            if choice == "a":
                all_tasks(folder, authority)
                choice = input("\n  Choose a number > ").strip().lower()
                if not choice or choice == "/back":
                    continue
            if choice in ("0", "q", "exit"):
                return
            if choice not in MENU:
                print("Choose a number from 0 to 10, or A for all tasks.")
                continue
            command, label = MENU[choice]
            print(f"\n  {label}")
            execute(questions(command, folder, authority), folder, authority)
            if command in next_steps:
                print("\nNext step\n" + next_steps[command])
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
