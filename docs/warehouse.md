# Warehouse experiments

Run commands from the repository root. Substitute `./run.sh` on a POSIX shell.
The original exports stay outside this repository. By default the loader reads
`../datasets`. Set `MT_DATASETS` to an absolute dataset directory on each
machine to override it. Preserve the folder names and UTF-8 CSV/JSON files.

## Desktop

Open `run.bat` or `./run.sh` without arguments. **Home** opens without loading
a recording or starting an engine. Choose **Replay** or **Simulate**. The
desktop runs one activity at a time. Leaving an active replay or simulation
asks for confirmation. **Stay** keeps the session. **Cancel and leave**
stops the activity before switching pages or closing. Simulation cancellation
is checked between steps and before saving. An in-flight engine call may
need to return first. Completed local recordings remain available.

The system bar contains a session-wide **Isaac Sim target** selector.
**Local** is the default. Worker names come from `.mt-ca/issued/*.pem`
(or `MT_CA_DIR/issued`). This list records enrollment, not live availability.
Use `ISAAC_ROOT` to override the default local installation. Changing the target
restarts the renderer only when the visible Ground Truth uses Isaac Sim.

### Simulate

Select a warehouse scenario, sensing mode and MATLAB profile. The controller
lists compatible installed modules per graph role using the input and output
ports in `modules/*/metadata.json`. **Reload modules** reloads the scenario
defaults and available modules. **Run simulation** runs the warehouse model
in a separate process with local linear physics. UWB simulation requires MATLAB. The current distribution includes one baseline for
each role. The scenario source file is unchanged.

New warehouse simulations write every accepted step to a local SQLite
journal under `outputs/`. Choose **Open in Replay** after completion.
Use `--journal PATH.sqlite` or `--record PATH.sqlite` to choose the file on
the command line. A requested `.mtr` is a separate, potentially sampled
export. Interrupted journals keep their checkpoints for `--resume` with
the same settings and code. The desktop opens completed runs.

#### Base site schedules

Select a2_base, a3_base (COL) or a5_base for a 3600-second schedule with
four forklifts and 50 workers. Added actors follow deterministic patrols.
The schedule is kinematic. Isaac Sim renders the USD timeline during replay.
Each forklift has four anchors arranged clockwise from the front left on a
0.90 m square at 2.10 m above the floor. Each worker has one tag. The 800
possible links share eight slots per 100 ms. These three base schedules require
the [dedicated Sionna RT environment](rt-capture.md). The MAC calls the channel
solver at confirmed packet timestamps, including retries and replies. The
controller rate sets decision boundaries only. A missing range is a valid
outcome. The viewer shows the full timeline for a partial schedule and
only displays sensor records through the last committed interval.

To generate these schedules in a fresh checkout with the source datasets
and USD assets, run the environments.warehouse.base module with src on
PYTHONPATH. Existing output directories are protected. Building the schedule
does not start MATLAB. Select a schedule in Simulate to record UWB.

#### A03 People with UWB

1. In **Simulate**, select **A03 People** and **COL** or **CTD** for
   the original eight-worker scenario. Four anchors per forklift give
   128 possible pairs. The controller can rebuild missing source schedules.
2. Select **Start** and **Duration** in seconds. For a quick check use
   start 2444, duration 1, adaptive sensing and MATLAB UWB channel 5.
   Radio state initializes at the start of the selected interval.
3. Choose DWM3001CDK channel 5 or 9 and the [MATLAB engine count](dwm3001cdk.md#matlab-execution-and-reproducibility).
   The original eight-worker profile uses a floor reflection plane and serialized
   radio slots. The metal panel belongs to the single-pair demonstration.
4. Choose the modules, run the simulation and open its SQLite result.
   The recording includes the schedule, motion samples, ranging attempts,
   received reports, decision inputs and module results. Movement follows
   the schedule at 60 Hz. P3 controls sensing. It does not steer the trucks.
   The range-only P1 baseline cannot place a worker on the map.

```powershell
.\run.bat --warehouse scenarios/warehouse/a03_people.json --storage COL --start-s 2444 --seconds 1 --sensing adaptive --radio matlab --channel auto --dwm-channel 5 --journal people.sqlite
.\run.bat --replay people.sqlite
```

The People replay clock uses the original warehouse time. The slider is
limited to the run interval. The sensor clock starts at zero. At the end
of the interval the last committed decision remains visible. The embedded
schedule supports Simple playback without the source files. Isaac Sim
requires the matching local `outputs/a03_people/<policy>/` schedule, USD
clip and referenced assets. Neither view reruns the radio backend.

### Replay

The recording selector in the second bar reads the local `outputs/` folder.
**Browse** opens a saved `schedule.json`, an MTR archive or a completed
SQLite journal. The default viewer reads the selected step on demand across the full run. Use Play/Pause, Stop, playback speed
and the scrubber in the timeline. The right side shows elapsed and total time.

The replay toolbar toggles four panels independently. Ground Truth sits
above Perceived in one resizable column. A single visible view uses the full
height. Log and Sensors have independent columns. The clock and playback
controls stay available when panels are hidden.

- **Ground Truth** displays the simulated state. For a schedule the upper-right
  button inside Ground Truth names the current view. Click **Simple** to launch Isaac Sim and **Isaac Sim**
  to return to Simple. Hiding Ground Truth stops that renderer. Showing it again
  restores the chosen mode. Connection failure returns the view to Simple.
- **Perceived** draws the supplied floor plan as a monochrome wireframe.
  Use the upper-left selector to switch between a 2D plan and a 3D orbit.
  Drag to pan in 2D. In 3D, drag to orbit or right-drag to pan. Scroll to
  zoom and double-click to reset. Grid walls use an illustrative 3 m height.
  Only located objects use color. Pins mark estimated XY, not measured height.
  An experiment shows the selected
  pair's controller readings, freshness, risk and ranging requests. A valid
  non-stale metric position in the world or map frame is required for a marker.
  The P1 radial estimate has no absolute location. A schedule contains no server
  observations. Simulated routes and poses are never used as estimates.
- **Log** shows the work orders and their status. For experiments it also
  contains totals across the entire run.
- **Sensors** groups field/value rows by device pair. It shows the UWB inputs of the selected condition at the current
  decision boundary. Select a physical object, then a mounted module.
  The dropdown follows the recorded module inventory. The current model
  uses four anchors per forklift in scheduled simulations and one tag per worker. Selecting
  either endpoint shows the same link report. All objects restores the
  complete list. These are simulated server inputs without serial-port I/O.
  The times are simulation
  nanoseconds from run start, independent of the warehouse time offset.
  Measured, completed and available describe the observation. Read is the
  boundary at which the controller consumed the ID. Age is the elapsed time
  since measurement. New, Held and Stale distinguish reports read now,
  retained and expired. A stale value is shown for inspection only.
  Select a cell and press Ctrl+C for the recorded value. Numerical precision
  reflects the stored simulation fields and makes no claim about hardware accuracy.

Schedules and Full plan have no sensor readings. Use a recorded experiment
(`.mtr` or SQLite) to inspect UWB. Long visual exports sample decision windows.
New exports keep the input snapshot for each retained window even if the
original attempt fell between frames. In older incomplete recordings, ID only
and Partial identify missing source reports. Missing fields use a dash.
The panel does not infer unrecorded arrival times or expose pending attempts.

## A02 and A05 first hour

Open **Replay** and choose `a02_hour` or `a05_hour`. Play starts at zero.
The first automatic stop is the one-hour demand cutoff. Press Play again
for remaining work. Select a row to seek to the load in transit or first mapped pick. Click an actor to follow it. The desktop and USD replay the outcome
of a one-second traffic loop. They do not rerun dispatch during playback.

The local recordings include separate Isaac Sim stills and the USD animations
`outputs/a02_hour/A02_hour.usda` and `outputs/a05_hour/A05_hour.usda`.
Keep the relative asset paths. In Isaac Sim, use the `/Hour/Plan` camera.
The default local renderer reads the canonical paths under outputs. Remote
workers need the matching version of `hour_isaac.py` before streaming these sites.

```bat
.\run.bat --replay-hour outputs\a02_hour
.\run.bat --replay-hour outputs\a05_hour
.\run.bat --site-hour A02 --hour-output outputs\a02_repeat
.\run.bat --site-hour A05 --hour-output outputs\a05_repeat
```

The last two commands generate schedules, CSV files, provenance and USD in
new folders without overwriting recordings. Stills are rendered separately.
With no output option the builders use the canonical folders when empty.

### Paper receiving

WEPAStacks seconds [86466, 90066) contain 180 deliveries and no retrievals.
SKU, batch, week and inbound door are copied from each row. Three simulated
forklifts serve transverse aisles 14, 35 and 56. Doors 1 and 2 share the
first truck. This makes its queue particularly long. A short transfer from
corner door 1 to a staging point at (4, 97.3) m is synthetic. The 1.4 m
cell pitch is a scale assumption. The original 13,942 unit counts by SKU
are retained. The synthetic initial placement moves stacks away from the
spine, turning area and receiving positions. An inbound pallet goes to an
unused ground slot. Existing stacks can have up to three levels.

Each second the controller grants access to each crossing. A forklift
already in the crossing clears it first. An approaching truck waits if the
crossing worker has started. The three synthetic walkers use staggered
arrival cycles. The model logged 39 holds totalling 254 truck-seconds.
At 3600 s, 124 pallets were placed. All 180 were placed by 9091 s, leaving
14,122 units on the floor. Last return was at 9143 s.

### Footwear picking

The release timestamp for each wave is its latest customer order creation
time. Fifty waves fall within the hour beginning 2023-01-05 07:42 local
dataset time. The picking sheet determines visits and quantities, without
expanding rows by joining the order details. The eight recorded worker labels
are retained as P-numbers. Work starts, sequence, dwell times and paths are
synthetic. Workers use a one-way serpentine loop, an individual queue and
a maximum walking speed of 1 m/s. Movement is checked against the other
workers at every tick. A blocked worker waits. A mapped line takes 3 s plus
1 s per unit. No replenishment truck movements were supplied or added.

The existing partial DWG scene and estimated registration table provide
141 racks and 9 overhead sections. Visits use estimated aisle-side stops.
Of 1173 lines, 1161 have a stop. The 12 RC-01 lines have no coordinate and
remain in `unmapped.csv`. Five affected waves end as **Partial**. By 3600 s
709 mapped lines and 26 complete waves were processed. The last mapped pick
finished at 7097 s and the last return at 7293 s. There were 45 complete waves.
These are simulated times and do not measure original staff productivity.

Source for A05 is Rodrigo Furlan de Assis,
[Order Picking Dataset from a Warehouse of a Footwear Manufacturing Company](https://doi.org/10.17632/pf2w725pw3.1),
version 1, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

## A03 first hour

The [CROSSStacks paper, sections 4.1 and 4.2](https://www.informs-sim.org/wsc23papers/150.pdf)
describes 2150 ground positions and prohibits stacking. The 82 × 52 m
facility is approximated by a 97.9 × 68.2 m model. Its local grid has 2142
storage cells and supplies no multi-level rack design. The replay preserves
floor storage. The A05 rack geometry is specific to the footwear building.

Select `a03_hour` for the original truck-only schedule. The library never
builds a new schedule. Use the export commands below to generate missing recordings.

Select a row to jump to its request. The dashed line shows that job's route.
The map animates continuously. The still stays tied to the selected job.
Playback pauses at 01:00:00. Press **Play** again to finish the outstanding
orders and return the trucks to their parking bays.

From the repository root, run one of these commands.

```bat
.\run.bat --replay-hour outputs\a03_hour
.\run.bat --a03-hour --desktop
.\run.bat --a03-hour --hour-output outputs\a03_second
```

The last command requires the local warehouse assets and a new or empty folder.
It generates the USD clip and ledgers. The optional RTX stills in
`outputs/a03_hour/shots` were rendered separately in Isaac Sim. To see continuous
3D motion, open `outputs/a03_hour/A03_hour.usda` in Isaac Sim, select the
`/Hour/Plan` camera and play the timeline. Keep the relative paths to
`assets/warehouse` intact. Time codes run at 60 per second. The demand cutoff,
last handover and last return are 216000, 234780 and 237780 respectively.

| Elapsed time | Received | Inbound completed | Outbound completed | Outstanding | Stored |
|---|---:|---:|---:|---:|---:|
| 01:00:00 | 66 | 51 | 7 | 8 | 42 |
| 01:05:13 | 66 | 54 | 12 | 0 | 42 |
| 01:06:03 | 66 | 54 | 12 | 0 | 42 |

The source provides the 62 × 89 grid and the job type, cargo key, dock and
request time for each row in [0, 3600) seconds. The last three requests arrive
at 3480 seconds. No new jobs are admitted after the cutoff. The empty initial
state avoids counting key 1 twice at time zero. The 1.1 m grid pitch and dock
numbering from left to right (inbound 1–19, outbound 20–40) are modeling choices.

Four simulated trucks start from dedicated bays. Each inbound load gets a
unique slot. Orders are considered by request time and then source index.
Dispatch selects the earliest feasible handover among four candidate trips,
reserving docks and swept vehicle rectangles in one-second intervals.
Retrieval waits for the inbound vehicle to clear the slot. Cargo 43 illustrates
this rule with simultaneous requests at 2760 s, storage at 2999 s, pickup at
3065 s and shipment at 3138 s. The model uses straight travel, pivot turns and
animated fork lifts. Truck assignments, storage, motion and completion times
are synthetic. No pedestrian tracks, radio experiments or dynamic contact
simulation are included.

| Local file | Contents |
|---|---|
| `tasks.csv` | One row per request, zero-based source index, times in seconds, slot, endpoints and status at 3600 s |
| `timeline.csv` | Counts at event boundaries including the one-hour mark |
| `inventory.csv` | Location of every inbound load at the cutoff and after all returns |
| `trajectories.csv` | Sparse, linearly interpolated truck and lift keyframes in metres and degrees |
| `schedule.json`, `provenance.json` | Desktop replay, assumptions and SHA-256 digests |
| `shots/frames.json` | Per-job image, timestamp, vehicle, cargo and camera pose |

## A03 pedestrian comparison

Choose **a03_people/COL** for storage near the inbound dock or
**a03_people/CTD** for storage near the planned outbound dock.

- In **Simple**, use the upper-left selector in Ground Truth to switch
  between **2D** and **3D** independently of Perceived. Both use the saved
  schedule on this computer.
  Clicking a truck or worker focuses the camera on it. With Isaac Sim off,
  picking an object opens the local 3D model. No GPU service is started.
- Select **Simple** to switch to the recorded USD timeline in Isaac Sim.
  The first RTX frame can take several minutes.
- Both 3D views start in free camera mode. Drag to orbit, right-drag to pan,
  scroll to zoom. Click a worker or truck in the standard view to follow it.
  Press **Esc** to reset the camera. The clock waits for the matching frame during
  playback. Large speed multipliers can skip intermediate poses.
- The startup ring shows the fraction of scene bytes sent or the USD file
  counts reported by Kit. For phases with no known total it spins and shows
  elapsed time. A cached stage can open without intermediate file counts.
  Engine initialization and first-frame preparation do not have an ETA.
- The viewer writes no video. With a remote target, starting the renderer uploads one selected
  USD clip and seven referenced layers, including the base scene's inspector.
  Orders, schedules, archive files, stills and private keys stay local.

The replay renderer is separate from the simulation worker. The SSH alias must
already be trusted and configured for noninteractive access. Under
`~/modular-twin` on the Linux workstation, use the existing standalone
`.tools/isaacsim` and worker credentials in `certs/`. Deploy both
`src/viewer/hour_isaac.py` and `src/viewer/hour_rtc.py` under `replay/`.
For direct WebRTC, the Linux host uses system Python 3.12 in a separate
process. From the remote project root install dependencies into a fresh
replay-only directory with the same Python ABI as the standalone kit.

```sh
.tools/isaacsim/kit/python/bin/python3 -I -B -m pip install --only-binary=:all: --no-compile --target replay/rtc-packages aiortc==1.18.1 av==19.1.0
```

SSH launches the renderer. Mutual TLS on a session-specific TCP port carries
the recording, signaling, timeline and camera commands. The server certificate
must cover the SSH endpoint address. The direct WebRTC connection uses VP8
over DTLS-SRTP with ephemeral UDP ports. Only host candidates matching the
control socket addresses are exchanged. No external STUN or TURN service is
used. The sender embeds a checked request ID in an extra row of macroblocks
outside the visible image. The viewer crops this row and matches the decoded
image to the requested camera and replay time. It ignores replies from before
a seek, and keeps at most one decoded image waiting for display.

The upper-right selector inside Ground Truth changes remote WebRTC resolution
without restarting Isaac Sim or resetting the camera. Options are 1024 × 640,
1280 × 800, 1536 × 960 (default) and 1920 × 1200. The initial VP8 target is
6 Mbps and an adaptive ceiling of 10 Mbps. Local playback, a missing video
helper or failed initial ICE negotiation use 1024 × 640 JPEG over the existing socket.
Set `MT_REPLAY_VIDEO=jpeg` before launch to force that mode. If an established
stream fails, select **Simple** again to reconnect. The remote supervisor removes
the session folder after the renderer exits, including on disconnect.
Kit caches and logs use `replay/runtime` and are separate from the session.

```bat
.\run.bat --a03-people outputs\a03_people_new
.\run.bat --replay-hour outputs\a03_people_new\COL
.\run.bat --replay-hour outputs\a03_people_new\CTD
```

The first command creates a six-row comparison and two complete replays.
For each storage rule, **none** is truck-only, **prep** adds dock preparation
times and **priority** adds pedestrian path reservations to the same preparation
schedule. Eight synthetic workers follow assigned waypoints. The six dock
workers make one trip per request. Two others patrol the central aisle.
Truck dispatch is planned offline with full knowledge of their routes.

In each full replay, `walks.csv` records duties, `pedestrians.csv` contains
worker poses and `yields.csv` distinguishes planned en-route holds (aisle)
from rejected departure candidates (dispatch).
See the [method and results](../../docs/initial_report/A03_%EC%A7%80%EA%B2%8C%EC%B0%A8%EC%99%80_%EB%B3%B4%ED%96%89%EC%9E%90_%EB%85%BC%EB%AC%B8%EC%A1%B0%EC%82%AC_%EB%B0%8F_%EC%9E%AC%ED%98%84.md).

## Native replay

Run setup after updating to install PySide6 Essentials in the project environment.

```bat
.\run.bat --warehouse --physics isaac --desktop --record a03.mtr
.\run.bat --replay a03.mtr
```

The first command saves a SQLite run and a camera MTR export, closes workers and opens the Qt viewer.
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
