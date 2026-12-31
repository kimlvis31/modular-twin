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
This reference crossing uses linear motion and geometry without external data.
For a local Isaac worker set `ISAAC_ROOT` to its standalone installation.

## Two machines

Use matching archives. Only the controller needs `setup/` and the plug-ins.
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
export ISAAC_ROOT="$HOME/isaacsim"
export MT_DATASETS="$HOME/datasets"
sh run-worker.sh --listen 100.64.0.10 --port 5607 --sessions 3 \
  --ca /etc/mt/ca.pem --cert /etc/mt/worker.pem --key /etc/mt/worker.key \
  --client-name controller.example
```

On the Windows controller, run setup once and then use PowerShell.

```powershell
$env:MT_CA = 'C:\certs\ca.pem'
$env:MT_CERT = 'C:\certs\controller.pem'
$env:MT_KEY = 'C:\certs\controller.key'
$env:MT_DATASETS = 'D:\datasets'
.\run.bat --warehouse scenarios/warehouse/dwm3001cdk.json --physics isaac --radio matlab --channel auto --receiver adaptive --remote worker.example --port 5607 --journal trial.sqlite
```

For a linear connection check, use `python3 -B src/physics_worker.py --engine linear`
with the same listener options, and `run.bat --simulate --remote worker.example`.
Each connection consumes a session. A replay render after a run uses another
session. Without a local worker, use `--remote` for simulation and rendering.
Reading recorded frames and inspecting plug-ins can run offline.

For A03, point `MT_DATASETS` on both machines at matching source exports.
The procedural warehouse uses `A03_CROSSStacks/1_layout.csv` and
`A03_CROSSStacks/2_orders.json`. Library scenes also need matching USD files.
The build includes the referenced A03 USD collection when present in the
source tree. External datasets, vendor runtimes, local outputs, virtual
environments and certificates are never included.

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
