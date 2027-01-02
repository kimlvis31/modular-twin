# modular-twin

[Experiments and event evaluation](docs/study.md) · [Site execution and hardware](docs/system.md) · [Firmware and radio events](docs/firmware.md) · [Interactive simulation](docs/interactive.md) · [Batch simulation from physical or sensor recordings](docs/batch.md) · [Event-driven base schedules and optional waveform export](docs/rt-capture.md)

Core code lives in `src/`, application plug-ins in `modules/`, execution providers in `engines/` and hardware profiles in `hardware/`. Run the setup script for your platform
from the repository root.

## Windows (PowerShell or Command Prompt)

```bat
.\setup\setup.bat
.\.venv\Scripts\python.exe --version
```

To activate the environment, run `.\.venv\Scripts\Activate.ps1` in PowerShell
or `.venv\Scripts\activate.bat` in Command Prompt.

## Linux, macOS, or Git Bash

```sh
./setup/setup.sh
if [ -f .venv/bin/activate ]; then
    . .venv/bin/activate
else
    . .venv/Scripts/activate  # Git Bash on Windows
fi
python --version
```

## Remote certificates

Double-click `setup\setup_certs.bat` on Windows or run `sh setup/setup_certs.sh`
on Linux. To [add a PC to an existing Worker](docs/deployment.md#add-another-controller-pc),
choose **2** on the new PC, **3** on the administrator PC, then **4** on the new PC.
For a new installation, follow [Worker enrollment](docs/deployment.md#certificate-setup).
Use `--help` for direct commands. Local child processes do not need certificates.

## Deployment

[Full, Controller and Worker packages](docs/deployment.md) share one source tree.
The controller runs the experiment and the worker runs physics and camera jobs.
The worker uses Isaac Sim's bundled Python. See the [source layout](docs/layout.md)
for the module boundaries.

## Warehouse experiments

[Run the DWM3001CDK profile](docs/dwm3001cdk.md) for channel 5/9 BPRF experiments,
matched receiver comparisons, measurement checks and workstation deployment.

[Packet experiments and evaluation metrics](docs/warehouse-research.md) cover Phases 24.1–24.9.

[Run the recoverable warehouse beta](docs/warehouse-beta.md) with SQLite checkpoints,
separate Isaac rendering, MATLAB three-leg ranging and Parquet or MP4 export.

Choose [A03 People](docs/warehouse.md#a03-people-with-uwb) in Simulate for
four forklifts and eight workers with MATLAB UWB ranging. The three
[base sites](docs/warehouse.md#base-site-schedules) each have 50 workers and 16 anchors.
New warehouse runs use SQLite. Select an object and its module in Sensors
to inspect the reports available at the selected decision time.

Run `.\run.bat --warehouse --physics isaac --desktop --record a03.mtr` to
capture the scene and switch between map and video in the local Qt viewer.
Reopen with `.\run.bat --replay a03.mtr`. Use `--warehouse --desktop` for a
map-only run or `--warehouse --dashboard a03.html` for an offline HTML export.
This profile reads the original exports from the local dataset directory.
The [warehouse guide](docs/warehouse.md) covers setup, the optional USD fleet,
paired policies, measurement assumptions, scenario editing and held-out checks.

## Run

From the repository root, use `.\run.bat` on Windows or `./run.sh` on
Linux, macOS and Git Bash. Both launch `src/main.py` with the project's
`.venv` and forward command-line arguments. No activation is needed.

With no options the launcher opens [Home](docs/warehouse.md#desktop).
Choose Replay to open a local recording or Simulate to run a warehouse experiment.
Use `--check` for the interpreter check alone. To exercise the 120-window
crossing scenario, choose a backend explicitly or use the linear reference
worker with MATLAB LOS ranging.

```bat
.\run.bat --compare
.\run.bat --simulate --physics isaac --radio matlab --channel ideal
.\run.bat --compare --physics isaac --radio matlab --channel los
.\run.bat --compare --physics isaac --radio matlab --channel los --receiver early
.\run.bat --simulate --policy fixed --delay-ms 40 --drop-every 2
```

`--simulate` runs one episode. `--compare` starts independent fixed and
adaptive episodes, checks their trajectories and prints both summaries.
`grants` lists zero-based window indices. `delivered` counts observations
consumed by the estimator. A last-window request can remain pending.
Use `--trace PATH` to create a new JSON Lines file in an existing directory.
It includes private ground truth for evaluation. Never feed the trace into
a decision module. An absent close record marks an incomplete episode.

The sample uses 60 Hz, one forklift and one worker represented by dynamic
boxes moving at constant velocity in zero gravity. It tests the feedback
path without vehicle dynamics, a site map or contact events. Isaac runs
headless. Set `ISAAC_ROOT` and `MATLAB_ROOT` for non-default installations.
The Windows defaults are `C:\isaacsim` and `C:\Program Files\MATLAB\R2026b`.
MATLAB Engine uses one session per command. Industrial channels require
Communications Toolbox, Signal Processing Toolbox and DSP System Toolbox.

| Radio option | Interpretation |
| --- | --- |
| `--radio matlab --channel ideal` | Synthetic symmetric DS-TWR with unequal turnaround delays |
| `--radio matlab --channel los` or `nlos` | Industrial HRP channel, quantized geometric delay and strongest correlation peak |

For the latter two industrial paths a single quasi-static propagation
estimate is reused for three legs. The receiver knows the waveform.
Multipath peaks can overestimate range. The default `--receiver peak`
selects the strongest correlation peak. The exploratory `--receiver early`
uses the earliest local peak at least 20% as large in the nonnegative
delay region. This threshold was introduced after the first LOS run
did not switch periods. Neither receiver is calibrated to hardware.
The model has no packet decoder,
clock drift, measured calibration or collision model. Airtime is the
sum of three nominal frame durations per attempt in waveform mode only.
The ideal modes omit airtime. No energy estimate is inferred.
The 5 ms default report delay and optional periodic loss are synthetic.
One slot opens 4 ms after a boundary. A grant exceeding its slot is
counted as an overrun. At 60 Hz the pose used is the left boundary sample.

## Verification

```bat
.\.venv\Scripts\python.exe -B tests\run_tests.py
.\.venv\Scripts\python.exe -B tests\run_tests.py --engines
```

The latter also launches the installed products, checks ideal and industrial
ranges and runs the real two-policy comparison with ideal timing and the exploratory LOS receiver. Waveform runs can take minutes.
No test requires a remote host.

## Modules

Run `.\run.bat --list-modules` or `./run.sh --list-modules` to list modules
without importing their Python code. Each folder under `modules/` contains:

- `metadata.json` declares the folder ID, display name, version, status and
  input/output ports. Each port maps a local name to a versioned schema ID.
- `module.py` defines `Module`, which owns the algorithm and its state.
- `adapter.py` defines `Adapter(module)`. Its `step(inputs)` maps input port
  values to the algorithm's arguments and returns values by output port.

Calling `discover()[module_id].load()` creates a new instance of the selected
module and adapter. Load only trusted code. Port connections belong to the
scenario. The engine does not hard-code a module order or a research topic.

The example provides replaceable **baselines**. P1 holds a range on a
one-dimensional radial axis for up to 350 ms. It cannot infer global position.
P2 labels proximity below 2.3 m as high and absent evidence as unknown.
P3 requests a slot every 6 windows in fixed mode or every 2 (high) / 9
(other) windows in adaptive mode. A bootstrap grant starts the loop.
These settings exercise scheduling only. No safety or energy claim follows.

## Distributed execution design

Local execution uses authenticated loopback TCP with the same frame types
as the remote worker. The remote path requires independently provisioned
certificates and has not been validated across machines.

[Core v1 specification](docs/core-v1.md) · [Example scenario](docs/uwb.scenario.json) · [Worker message schema](docs/worker-v1.schema.json)

```mermaid
flowchart LR
    subgraph PC["Controller PC"]
        C["DT Core · simulation clock"]
        U["UWB adapter → MATLAB Engine"]
        P["Estimation → risk → sensing policy"]
        E["Evaluation"]
        C -->|geometry and scheduled exchanges| U
        U -->|reports available at simulation time| C
        C -->|observations only| P
        P -->|future sensing requests| C
        C -->|ground truth and predictions| E
    end
    subgraph H["This PC or a workstation"]
        W["Physics worker · Isaac Sim standalone"]
    end
    C -->|advance to boundary| W
    W -->|timestamped poses and events| C
```

### Placement

A scenario binds module ports to streams and assigns each instance an executor.
Keep placement out of the algorithm and its metadata. The core schedules by
ports and deadlines. The example above is one scenario.

| Executor | Ownership | Data exchange |
| --- | --- | --- |
| In process | Core instantiates the adapter | Direct calls |
| Local worker | Core starts and stops its own child | TCP on loopback |
| Remote worker | Workstation starts the worker and owns its lifetime | Same messages over authenticated, encrypted transport |

On this PC the planned physics worker uses `C:\isaacsim\python.bat` and the
MATLAB adapter uses the R2026b Engine API from the project Python process.
To move physics to another machine, deploy the worker and matching scene
assets there, then change only its executor and endpoint in the run configuration.
The remote launcher owns its installation path. Exchange version, scene hash,
units, coordinate frame and time resolution before a run. Reject mismatches.
Keep rendering and optional video streaming outside the synchronization barrier.

### Remote deployment

Install the same revision and Isaac Sim version on the workstation.
Use an authorized interface and a CA dedicated to the two peers. The
server certificate must identify the host and the controller certificate
must include the exact DNS subject alternative name passed as `--client-name`.
Start one worker per episode from the workstation repository root.

```bat
C:\isaacsim\python.bat -B src\physics_worker.py --engine isaac --listen WORKSTATION_IP --port 5607 --ca CA_FILE --cert SERVER_CERT --key SERVER_KEY --client-name CONTROLLER_DNS
```

On the controller set `MT_CA`, `MT_CERT` and `MT_KEY` to the CA, client
certificate and private key file paths outside the repository. Use
`--simulate --physics isaac --remote WORKSTATION_DNS --port 5607`
with the desired radio. The worker exits on close or session failure.
Restart both ends with a new run after a lost connection.

### Time and failure handling

The coordinator owns integer simulation time in nanoseconds. A run pins
engine versions, seeds, physics step and synchronization policy. The scenario
chooses a synchronization window aligned with the physics grid. Faster radio
events keep their own timestamps within a window.

1. At boundary `t`, deliver reports with `available_ns <= t`. Execute due
   modules in dependency order. Record `measured_ns` separately. Queue requests
   only for times at or after their modeled effective time.
2. Freeze the current requests and advance physics over `[t, t_next)`.
   Obtain timestamped poses at the resolution needed for the scheduled
   exchanges. Use only scene state appropriate to each event time.
3. Simulate radio exchanges in the same interval. Queue observations for
   delivery at their modeled arrival times. Ground truth stays on the
   simulation and evaluation paths. Choose a smaller window before
   the run if the application needs an earlier response.
4. Commit `t_next` once every required participant has completed its work.
   Log wall-clock latency separately. A slow PC link must not change UWB
   measurements or simulated packet delays.

Use length-prefixed frames with a protocol version, run ID, step ID, worker ID,
operation, interval and schema ID. A worker acknowledges each completed step
and caches its result until commit. Ignore stale replies and fail on conflicts.
A repeated request for the same step must return the cached result without
advancing physics twice. On timeout, pause the run. After loss of worker
state, restart the episode with a new run ID and the original seeds.

**Acceptance checks.** Replay one seeded scene on loopback and on the workstation.
Compare event order, IDs and simulated times exactly, and physical state within
declared numeric tolerances. Inject a late or duplicate reply and disconnect a
worker. Check that no step commits twice and that a missing result blocks
advancement. Sweep the window length and report accuracy and wall-clock cost.

The barrier follows [ROS-NetSim, Section V and Algorithm 1](https://arxiv.org/pdf/2101.10113#page=5).
The order of operations above is specific to the UWB scenario. For a second
example of different physics and radio rates, see
[Isaac-Net, Section II-I](https://arxiv.org/html/2610.02370v1).

## What setup does

1. Reuses the project's `.venv` if present. Setup stops if it is incomplete
   or incompatible. It never replaces an existing environment.
2. To create a new environment, checks for 64-bit Python 3.12 with `venv`
   and `ensurepip` in `.tools/python/` and on your machine. To choose a
   specific interpreter, set `MODULAR_TWIN_PYTHON` to its absolute path.
3. If no suitable interpreter is found, downloads a checksum-verified
   [uv 0.14.0](https://github.com/astral-sh/uv/releases/tag/0.14.0) to
   `.tools/uv/` and installs Python 3.12 in `.tools/python/`. This requires
   internet access. Setup leaves the system Python, PATH and Windows
   registry unchanged.
4. Creates `.venv` if needed and installs packages from `requirements.txt`.
   Run setup again when dependencies change.

The automatic download supports x86-64 and ARM64. Windows uses PowerShell,
including when launched from Git Bash. Linux and macOS need `curl`, `tar`
and either `sha256sum` or `shasum`.

Git ignores both `.tools/` and `.venv/`. Keep `.tools/python/` in place
while the environment uses it. MATLAB and Isaac Sim are installed separately.
