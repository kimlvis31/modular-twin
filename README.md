# modular-twin

Engine code lives in `src/` and plug-ins live in `modules/`. Run the setup script for your platform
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

## Run

From the repository root, use `.\run.bat` on Windows or `./run.sh` on
Linux, macOS and Git Bash. Both launch `src/main.py` with the project's
`.venv` and forward command-line arguments. No activation is needed.

The current entry point checks the environment and prints the Python version
and interpreter path. It does not start a simulation.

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

The initial P1, P2 and P3 folders are scaffolds. Their ports are provisional,
schema IDs are descriptive, and their algorithms raise `NotImplementedError`
until implemented.

## Distributed execution design

**Design only.** The current CLI discovers modules. The coordinator, worker
transport and simulation loop described below are planned.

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

### Time and failure handling

The coordinator owns integer simulation time in nanoseconds. A run pins
engine versions, seeds, physics step and synchronization policy. The scenario
chooses a synchronization window aligned with the physics grid. Faster radio
events keep their own timestamps within a window.

1. At boundary `t`, deliver reports with `available_at <= t`. Execute due
   modules in dependency order. Record `measured_at` separately. Queue requests
   only for times at or after their modeled effective time.
2. Freeze the current requests and advance physics over `[t, t_next)`.
   Obtain timestamped poses at the resolution needed for the scheduled
   exchanges. Use only scene state appropriate to each event time.
3. Simulate radio exchanges in the same interval. Queue observations for
   delivery at their modeled arrival times. Ground truth stays on the
   simulation and evaluation paths. If control must react sooner, split the
   window at a supported boundary or explicitly model the control delay.
4. Commit `t_next` once every required participant has completed its work.
   Log wall-clock latency separately. A slow PC link must not change UWB
   measurements or simulated packet delays.

Use length-prefixed frames with a protocol version, run ID, step ID, worker ID,
operation, interval and schema ID. A worker acknowledges each completed step
and caches its result until commit. Reject stale or mismatched replies.
A repeated request for the same step must return the cached result without
advancing physics twice. On timeout, pause the run. After loss of worker
state, restore a common checkpoint or restart the episode.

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
