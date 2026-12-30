# Warehouse experiments with recovery and off-screen rendering

Run the setup script to install the pinned Qt, PyArrow and FFmpeg packages in .venv.
The base warehouse data is still required on each physics host. Commands below
run from the repository root. Replace `.\run.bat` with `./run.sh` on POSIX.

## Run and inspect

```bat
.\run.bat --warehouse scenarios/warehouse/beta.json --physics isaac --radio matlab --channel auto --receiver adaptive --journal trial.sqlite
.\run.bat --replay trial.sqlite --first 0 --count 100
.\run.bat --render-run trial.sqlite --record clip.mtr --first 0 --count 30
.\run.bat --render-run trial.sqlite --mp4 trial.mp4
.\run.bat --render-run trial.sqlite --parquet links.parquet
```

The first command records every committed interval without a camera. It uses
the built-in procedural scene. Change `assets` to `library` only where the
optional A03 USD files are available. The supplied numerical parameters are
illustrative, including clock skew, multipath gains, power levels, timing and
motion. The example uses the baseline algorithms. It is not a fitted hardware model.

For a fast 2D smoke run use `.\run.bat --warehouse --journal smoke.sqlite`.
Open journals in the Qt viewer in windows of up to 2,400 observations. The
window is selected by zero-based step number. The statistics refer to the
whole run. The journal retains every window, including failures and missing
observations. The compact .mtr and HTML exports produced during simulation
sample long runs. MP4 uses the original decision rate and all selected frames.
Parquet covers the full run, one row per decision window, condition and pair.
It distinguishes the currently available reading from attempts made in that
window. The SQLite steps table also includes evaluation truth and per-device
state intervals. Keep all these files local.

## Checkpoints and distributed runs

- Use a new .sqlite file on a local disk. Keep the WAL and shared-memory files
  with it while the writer is running. Use one controller per journal.
- Add `--resume` to the original command after interruption. The manifest,
  checkpoint and last 32 committed rows are checked before continuing.
  Run `.\run.bat --verify-journal trial.sqlite` for a complete history check.
  Changing code, assets, conditions or seeds requires a new journal.
- `--reconnect 2` permits two automatic restarts after connection loss.
  Do not combine recovery with an append-only JSONL trace. Worker or renderer
  errors are reported separately. A MATLAB exception can require a manual restart.
- Each transaction includes pending schedules, observations, accumulated
  statistics, energy and the adapters' explicit JSON state. Random draws are
  keyed by seed, link, scene time and stream for packet experiments. The worker seeks to the recorded tick
  in the kinematic trajectory. This does not restore a dynamic PhysX solver or
  a stateful third-party radio channel. External adapters must implement
  `save_state()` and `load_state(state)` for journal runs.
- Use the existing mutual TLS worker setup in the warehouse guide. Supply
  `--sessions N` on the worker to accept N sequential connections. Budget one
  per run, one per reconnect and one for each later render. Heartbeats at
  startup and once per simulated second report the maximum round-trip latency.
  Each session checks engine version, worker source and scene identity.
- `--watch-run trial.sqlite` starts an independent viewer and render worker.
  Start it after the journal is initialized. The watcher reads only the latest
  committed pose. Slow rendering skips frames. Use a separate listening port
  for a concurrent remote renderer. The journal stays on the controller.
- `--desktop` with Isaac requests post-run capture. If it fails, the controller
  reports `camera_error` and keeps the 2D result. `--view` explicitly enables
  the in-engine viewport and adds work during simulation.

## Scenario inputs

The optional blocks are demonstrated in [beta.json](../scenarios/warehouse/beta.json).

| Block | Meaning |
| --- | --- |
| timing | Integer milliseconds. Request periods round up to whole decisions. The summary flags periods longer than observation validity. An expired sample has a null reading and a recorded age. Omitting the block preserves the original window counts. |
| graph | Node names map to module IDs in modules. Each destination input maps to a typed source. External inputs are input.observations and input.resources. Expose requests and optionally states and risks as outputs. Cycles and mismatched ports fail before loading the adapters. |
| motion | A shared truck clock conservatively respects the slower of loaded and empty speed limits. Piecewise velocity ramps smooth corners. The clearance diagnostic evaluates oriented vehicle and person rectangles against each other, walls and queued cargo at physics ticks. It reports overlaps without altering the experiment. |
| radio_profile | Up to three decoded HPRF packets per exchange with time-indexed channel realizations, independent noise, per-device clock rates, residual antenna delays and timestamp jitter. Choose MATLAB and a non-ideal channel. |
| propagation | Statistical mode uses the industrial channel. Ray mode uses finite axis-aligned planes and signed amplitude gains. The two span intervals follow the remaining axes in x,y,z order. Direct obstruction applies attenuation. Occluded reflected segments are rejected. |
| mac | Per-slot interference and a configurable reception threshold. Sleep, wake, idle, TX, RX, timeout and processing durations are integrated over the decision window. Legacy experiments without this block use the original shared-slot collision model. |

The geometric channel supports one specular bounce per declared plane. It does
not infer materials from USD or compute diffraction. The shadow term is
interpolated and the statistical realization changes at coherence boundaries.
A failed packet ends the exchange and incurs a timeout at the last sender.
See the [packet experiment guide](warehouse-research.md) for timing,
failure reasons, shared budgets, evaluation denominators and recovery limits.
