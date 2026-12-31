# Warehouse experiments

Run commands from the repository root. Substitute `./run.sh` on a POSIX shell.
The original exports stay outside this repository. By default the loader reads
`../datasets`. Set `MT_DATASETS` to an absolute dataset directory on each
machine to override it. Preserve the folder names and UTF-8 CSV/JSON files.

## Native replay

Run setup after updating to install PySide6 Essentials in the project environment.

```bat
.\run.bat --warehouse --physics isaac --desktop --record a03.mtr
.\run.bat --replay a03.mtr
```

The first command saves a new recording, closes workers and opens the Qt viewer.
The second opens a recording directly without a browser, simulator or datasets.
The gzip JSON file (`mt.replay.v1`) contains evaluation truth. Keep it local.

- For the detailed local USD scene replace `--warehouse` with
  `--warehouse scenarios/warehouse/fleet.json`. The worker needs the asset
  library. The default scenario uses procedural geometry.
- With Isaac, `--desktop` automatically captures 1280×720 JPEGs at the start of
  each sampled window (10 images per simulated second by default). For unattended
  capture use `--warehouse --physics isaac --camera --record a03.mtr`.
  Rendering adds GPU, transfer and memory costs. Images stay out of the JSONL.
- Switch **2D map** and **Isaac Sim** without changing time, speed, pair or
  policy. The camera always follows forklift 1. Full-plan mode uses the map.
- Use `--warehouse --desktop` for a map-only preview. The optional HTML
  dashboard also supports `--camera` with Isaac.

## First run

```bat
.\run.bat --audit-data
.\run.bat --warehouse --plan-only
.\run.bat --warehouse --dashboard a03.html --trace a03.jsonl
.\run.bat --warehouse scenarios/warehouse/fleet.json --physics isaac --radio matlab --channel ideal --dashboard fleet.html
```

The dashboard and trace require new files. Keep them local as both contain
evaluation truth. Open the HTML in a browser. The recorded window can be
scrubbed, replayed at several speeds, filtered by seed, policy or pair and
zoomed around the selected vehicle. The full plan view interpolates the
dispatch plan outside the sampled window and suppresses radio readings.
Exports over 2,400 windows downsample the visual frames. The JSONL contains
all committed windows. A missing close row means the attempt is incomplete.

The editor lists compatible registered modules. It downloads a new configuration.
Run `--warehouse PATH_TO_EDITED_JSON` to execute it. Simulation is offline.
Changing a replay setting never rewrites an experiment. Use `--view` with
`--physics isaac` to render the kinematic stage on the worker machine.

## Inputs and replay

| Source | Included in this build | Remaining evidence |
| --- | --- | --- |
| A03_CROSSStacks | Full layout, paired dock requests, one cargo or first hour of requests | Confirm left-to-right dock numbering and validate physical handling |
| A02_WEPAStacks | Inventory ledger, layout counts, simultaneous outbound burst | Traffic, storage assignment and restacking simulation |
| A05_Footwear_WMS | Wave filtering, location join and example audit | Surveyed transform to CAD and walkable paths |

[Single shipment](../scenarios/warehouse/a03.json) uses procedural geometry.
[First hour](../scenarios/warehouse/fleet.json) references the local USD library
in `assets/warehouse`. The library is optional when using procedural geometry.
The remote path uses the same authentication and launcher as the
[original worker](../README.md#remote-deployment). Install identical A03
inputs and selected assets at both ends. Input file, schedule and selected USD
hashes must match at open. One worker serves one experiment including all paired
policies. Multi-host performance requires a separate run.

A03 rows start at the top, columns at the left. Each cell is 1.1 m square.
Dock IDs run from 1 to 19 on the inbound edge and 20 to 40 on the outbound
edge. Order indices are zero-based. The first cargo arrives at dock 6 at
0 s, is staged at row 33, column 30 and has a request for dock 21 at 1,740 s.
No startup inventory is added to this isolated workload.

Use `jobs: "first"` or `"hour"`. The full schedule is built first.
`start_s` and `seconds` select a time slice. Radio, estimator and tag counters
start fresh at its left edge. Set start to zero and use the planned end time
from `--plan-only` to run the entire operation. Initial reservations begin
on the first sampled window. No radio history is inferred from earlier motion.

The dispatcher visits requests in chronological order, breaks ties by inbound
then row index, and reserves a truck until return. Each route moves one grid
cell per second along traversable cells. Each transfer takes two seconds.
Reserving both endpoints prevents same-cell moves and swaps between trucks.
This is a discrete occupancy model. It does not enforce a full swept volume,
minimum turn radius, rack clearance or pedestrian avoidance. Human patrols are
synthetic. Shipped cargo leaves the scene. Pick and drop are timed handoffs.
Vehicle motion follows scripted transforms in both backends. Isaac steps its
clock and reads authored USD poses. Validate speed, braking, wheel, fork and
pallet contact separately before interpreting motion as physical evidence.

## Measurement and scheduling

A run advances at 60 physics ticks per second. The decision rate divides 60.
Each pair loads separate adapters with their own state from the scenario.
The example P1 uses a radial coordinate, P2 a proximity band and P3 a window
period. At 10 decisions/s a 6-window request period is 600 ms. The 60 Hz
crossing scenario uses a different period in seconds.

All configured policies and seeds share one physical trajectory. The controller
executes each condition's decision with previously delivered data and computes
observations only for already scheduled requests. In a window, slot 0 starts
at 1 ms. Slots are 1 ms apart. Requests use deterministic slot draws keyed by
pair, seed and window. A tag can service one peer in a slot. A busy pair is
deferred or rejected. Simultaneous disjoint transmissions on this single
channel collide. Failed polls may retry in later slots before the deadline.
This abstraction omits capture, frequency reuse, power detection and decoding.
Tag power inputs are illustrative. Energy includes idle current plus TX/RX
increments for one poll on failure or three frames on success. It excludes
processor, sleep transitions, receive timeouts and battery degradation.

Use `--radio matlab --channel auto` to choose LOS/NLOS from antenna-to-antenna
intersection with configured screen bounds, stored pallets and other actors.
Each screen is an axis-aligned box in metres, ordered xmin, ymin, zmin, xmax,
ymax, zmax. Exclusion of the transmitting and receiving bodies is explicit.
Blockers are simplified boxes. USD materials and reflected ray paths are not
evaluated. The exposed `loss` and `occluded_loss` probabilities add synthetic
dropouts. `--channel ideal` keeps the ideal ranging function even if these
dropouts are enabled. The fixed los/nlos options override channel selection.
Only timestamped range reports reach the estimator. Geometric reference
distances, loss causes and blocker identities remain in the evaluation trace.

## Evidence

Compare the physical and decision hashes only for identical inputs. A random
run ID, startup and throughput are deliberately excluded from these hashes.
The manifest includes the input files, chosen scene, modules and local code.
The summary distinguishes received reports from completed but queued reports.
`mae_m` and `rmse_m` are calculated on successful simulated exchanges against
the mounted-antenna geometry. They do not establish agreement with hardware.

For a held-out reference comparison use `--validate-links PATH.csv` with
columns `run,attempt,split,truth_m,observed_m,simulated_m`. Keep one row for
every attempted transmission. Use an empty field for a missing measurement.
Use `calibration` or `holdout` consistently within each run. Duplicate attempt
keys and shared run IDs across splits are rejected. Reports give success
fractions over all holdout attempts and residuals over the available pairs.
Verify alignment, units, missing attempts and split independence before use.
No pass/fail threshold is imposed on field data.

Run `.venv\Scripts\python.exe -B tests\run_tests.py --engines` for the
original and warehouse regressions. Warehouse tests require the local data.
For engine-free tests omit `--engines`. The industrial waveform checks can
take several minutes.
