# Modular Twin deployment

Use one source checkout for development. Each release tag builds three ZIPs.
Extract each archive into its own empty directory. Check the archive against
`SHA256SUMS` before use. The metadata in `release.json` records the role,
version, compatible worker code and hashes of the packaged files.

| Archive | Runs here | Runtime |
| --- | --- | --- |
| Full | Controller plus local or remote worker | Project Python 3.12, optional MATLAB and Isaac Sim |
| Controller | Experiments, UWB, plug-ins, replay and results | Project Python 3.12, MATLAB for waveform runs |
| Worker | Scene stepping and camera rendering | Isaac Sim 6.3.0 bundled Python, or standard Python for linear checks |

## Single machine

From the Full directory, run `setup/setup.bat` then `run.bat --simulate`
on Windows, or `sh setup/setup.sh` then `sh run.sh --simulate` on Linux.
This reference crossing uses linear motion and requires MATLAB for UWB ranging.
For a local Isaac worker set `ISAAC_ROOT` to its standalone installation.

## Certificate setup

Run the commands from the extracted package root. On Linux use
`sh setup/setup_certs.sh` in place of `.\setup\setup_certs.bat`.
All three packages include the certificate tool. It uses Python 3.12 and
the OpenSSL 3 CLI. The Windows launcher prefers the project environment.
Set `MODULAR_TWIN_PYTHON` to choose an interpreter when there is no environment.
Set `MT_OPENSSL` to an executable if OpenSSL is missing from PATH. Windows
also checks the default Git for Windows installation.

Double-click `setup\setup_certs.bat` or run either launcher without a command for
the menu. The first screen suggests the next task based on files on this PC.
Press Enter to open it or **A** to see every task and the certificate paths.
You can still enter any task number directly. Paste a full path at file prompts,
use `/back` at text prompts to cancel, or choose **0** to exit. Choose **1** for
expiry dates. The initial CA setup is **5**, administrator renewal is **6**,
SSH registration is **7** and manual Worker enrollment uses **8–10**.

### Add another Controller PC

Use the updated certificate tool on both PCs. An existing v0.2.1 Worker can keep
its CA and server certificate. Each PC generates its own private key. Keep the
default client name `controller` for Replay and the default Worker configuration.
If a simulation Worker uses a different `--client-name`, supply that name on both PCs.

1. **New PC, option 2.** Send only `certs/controller.csr` to the administrator.
   Keep `controller.key` on this PC. Confirm the displayed public key SHA-256
   with the administrator over a separate trusted channel.
2. **Administrator PC, option 3.** Open the received request from a separate
   folder so it cannot overwrite your own request. Select the replay targets,
   check the name and fingerprint, approve, then enter the CA passphrase.
   Send only the displayed `certs/outgoing/controller-….pem` file back. It
   contains the public client, CA and selected Worker certificates.
   Confirm the CA SHA-256 separately. Keep `.mt-ca` on the administrator PC.
3. **New PC, option 4.** Select the response and enter the CA SHA-256. Choose
   **1** to check expiry. For remote Replay, configure a verified SSH alias
   matching each selected target on the new PC and reopen the viewer.

The target list controls discovery only. Access depends on the Worker's CA and
accepted client name. Repeat **2–4** for renewal on an additional PC. The same
private key is reused. Neither PC needs to re-register the Worker.

The corresponding commands are shown below. Replace the example paths,
Worker name and fingerprint with the displayed values.

```powershell
# New PC
.\setup\setup_certs.bat controller-request
# Administrator PC
.\setup\setup_certs.bat controller-approve .\incoming\controller.csr --worker lab-worker
# New PC
.\setup\setup_certs.bat controller-install .\incoming\response.pem --fingerprint CA_SHA256
```

Repeat `--worker` for multiple registered targets or omit it for simulation only.

### Create the controller identity once

```powershell
.\setup\setup_certs.bat init
.\setup\setup_certs.bat status
```

Use a private terminal. Choose a new passphrase of at least 12 characters.
The encrypted issuer key lives in `.mt-ca/ca.key`. Keep this directory on
the administrator machine. The controller uses `certs/ca.pem`,
`certs/controller.pem` and `certs/controller.key`. Its default DNS identity
is `controller`. Set the worker's `--client-name` to that exact identity.
The runtime key files are unencrypted for unattended startup. Restrict
Windows directory permissions to the owner. On Linux use mode 700 for
the directories. Keep credentials outside shared or synchronized folders.

For persistent storage across upgrades, set `MT_CA_DIR` and `MT_CERT_DIR`
before initialization or pass `--authority PATH` and `--dir PATH` before
the command. Choose separate empty directories. These settings apply to
the setup tool. Remote simulation and Replay use `MT_CERT_DIR` or the project
`certs` directory. Explicit `MT_CA`, `MT_CERT` and `MT_KEY` override simulation paths.
Never send a private key or add it to a release.

### Enroll a Linux worker over SSH

Install the Worker under `~/modular-twin/worker` on the remote machine.
Verify its SSH host key independently and configure noninteractive SSH
authentication first. The remote machine needs Python 3 and OpenSSL 3.
The enrollment helper runs over SSH from memory. It also works with
the original v0.1.0 Worker, which predates the setup scripts.

```powershell
.\setup\setup_certs.bat register lab-worker --name worker.example --ip 100.64.0.10
```

Replace the SSH alias, client-facing DNS name and example IP. Use the DNS
name passed to `--remote` or add its literal IP with `--ip`. Repeat `--ip`
for additional interfaces. An SSH alias alone may not resolve in the
controller process. No Tailscale dependency is required.

The worker creates or reuses its private key under `~/modular-twin/certs`.
Review the identity, addresses and public key fingerprint before signing.
Declining leaves the key and unsigned request on the worker. Approval
returns the CA certificate and the signed server certificate over SSH.
The worker checks the CA, identity, server purpose and key match before
installation. Registration does not open a port or start a simulation.
Check the actual connection with the linear run in the next section.

### Enroll without SSH

1. On the worker run `sh setup/setup_certs.sh --dir ../certs request --name worker.example`.
   Transfer only `worker.csr` to the administrator. Confirm the public key
   fingerprint through an independent trusted channel.
2. On the administrator machine run
   `.\setup\setup_certs.bat approve .\worker.csr --ip 100.64.0.10`.
   Return only the printed public certificate files to the worker.
3. Check the CA SHA-256 fingerprint with the administrator independently.
   Substitute that value for `CA_SHA256` in the command below.

```sh
sh setup/setup_certs.sh --dir ../certs install --ca ca.pem --cert worker.example.pem --fingerprint CA_SHA256
sh setup/setup_certs.sh --dir ../certs status
```

### Expiry and renewal

The CA lasts 3,650 days and leaf certificates last 365 days.
`status` reports expiry dates for local certificates and the latest issued
copy of each worker certificate. It flags fewer than 30 days remaining.
Run `renew` for the controller. Repeat registration or manual enrollment
with all required addresses for a worker. Renewal reuses the key. Restart
the listener to load the newly issued certificate.

The current runtime does not check revocation lists. Reissuing a certificate
does not invalidate its predecessor. If a key is lost or compromised, isolate
the endpoint, stop affected listeners and rotate trust and keys before reuse.

## Two machines

Use matching archives. Only the controller needs the full Python setup and plug-ins.
The worker starts from the standalone Isaac installation. No project virtual
environment or MATLAB installation is needed on the worker. Set `ISAAC_ROOT`
explicitly, or use `.tools/isaacsim` on Linux and `C:\isaacsim` on Windows.
The worker's launcher supplies `--engine isaac`. The direct entry point
`src/physics_worker.py` remains available for other launchers.

Configure a shared trusted CA and distinct server and client certificates.
Keep private keys on their respective hosts. The remote hostname must match
the server certificate, and the worker checks the client's DNS SAN. Bind to
the intended private interface and allow the controller only. Replace the
example names, IP and file paths below. SSH port forwarding is unnecessary
on a reachable private network.

On the Linux worker, run

```sh
cd "$HOME/modular-twin/worker"
export ISAAC_ROOT="$HOME/modular-twin/.tools/isaacsim"
export MT_DATASETS="$HOME/modular-twin/datasets"
sh run-worker.sh --listen 100.64.0.10 --port 5607 --sessions 3 \
  --ca ../certs/ca.pem --cert ../certs/worker.pem --key ../certs/worker.key \
  --client-name controller
```

On the Windows controller, run setup once and then use PowerShell.

```powershell
$env:MT_CA = (Resolve-Path .\certs\ca.pem).Path
$env:MT_CERT = (Resolve-Path .\certs\controller.pem).Path
$env:MT_KEY = (Resolve-Path .\certs\controller.key).Path
$env:MT_DATASETS = 'D:\datasets'
.\run.bat --warehouse scenarios/warehouse/dwm3001cdk.json --physics isaac --radio matlab --channel auto --receiver adaptive --remote worker.example --port 5607 --journal trial.sqlite
```

For a linear connection check, use `python3 -B src/physics_worker.py --engine linear`
with the same listener options, and `run.bat --simulate --remote worker.example`.
Each connection attempt, including a rejected one, consumes a session.
A replay render after a run uses another session. With `--sessions` above
one, the listener runs successive Isaac sessions in separate child processes.
Allow time for initial RTX shader compilation and shutdown when measuring
cold starts. Wait for the listener before connecting. Without a local worker, use `--remote` for simulation and rendering.
Reading recorded frames and inspecting plug-ins can run offline.

For A03, point `MT_DATASETS` on both machines at matching source exports.
The procedural warehouse uses `A03_CROSSStacks/1_layout.csv` and
`A03_CROSSStacks/2_orders.json`. Library scenes also need matching USD files.
The build includes the referenced A03 USD collection when present in the
source tree. External datasets, vendor runtimes, local outputs, virtual
environments and certificates are never included.

## Check a distributed run

Use the same release on both machines. Start with one short simulation and
reserve another session for the camera. On the controller, verify a
completed journal with `run.bat --verify-journal trial.sqlite`. To fetch
ten camera frames through a running Isaac listener, run

```powershell
.\run.bat --render-run trial.sqlite --first 0 --count 10 --record trial.mtr --remote worker.example --port 5607
.\run.bat --replay trial.mtr
```

Use `--reconnect 1` with a journal to resume once after a lost connection.
Each additional connection needs a worker session. A rejected client or a
version mismatch also consumes one attempt. Run further sessions only
after checking that the previous listener released its port.

Journal hashes cover the original numeric values. For a comparison across
operating systems, inspect step IDs, timestamps, positions, orientations
and decisions separately. A floating-point difference in a quaternion can
change the path hash even when positions and decisions match.

## Compatibility

The controller checks shared source and worker compatibility during the
opening handshake. A Controller ZIP uses the expected worker digest from its
own build. The running worker computes the actual digest from its installed
files. Rebuild both archives together after changing shared or worker code.
A source reorganization changes experiment manifests. Resume incomplete
journals with their original code revision. Completed journals remain readable.

## Building from a checkout

```sh
python -B packaging/build.py --version v0.1.0 --out dist/v0.1.0
```

Use a new or empty output directory. Edit `packaging/controller.json` and
`packaging/worker.json` to select role-specific files. Shared contract and
warehouse files come from `src/common/version.py`. `packaging/full.json`
combines both roles. Review workspace files before building locally. A tagged
GitHub build uses only files present at the tag. The release workflow prepares
a draft for review and leaves publication to the maintainer.
