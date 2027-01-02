# Batch simulation

For A02, A03 and A05 base runs see [site execution and hardware](system.md) for controller and server programs, engine selection, port routing and scheduling constraints.

Batch evaluates all communications initiated by the selected firmware over a fixed motion history. Recorded motion is read-only. Estimation, risk and sensing modules run again. Their outputs cannot change the path. Use [Interactive simulation](interactive.md) to apply vehicle commands during a run.

## Sionna RT path options

In **Simulate → Sionna RT**, choose the path settings for a base schedule, Batch physical input or Interactive. Sensor replay preserves recorded measurements and hides these controls.

| Control | Default | Event CLI option to change it |
|---|---|---|
| Line of Sight | On | `--no-rt-los` |
| Specular Reflection | On | `--no-rt-specular` |
| Diffuse Reflection | Off | `--rt-diffuse` |
| Transmission | Off | `--rt-transmission` |
| Diffraction | Off | `--rt-diffraction` |
| Edge Diffraction | Off | `--rt-edge-diffraction` |
| Lit Region Diffraction | On | `--no-rt-diffraction-lit-region` |
| Max Depth | 2 | `--rt-depth N` |
| Rays per Source | 10,000 | `--rt-rays N` |
| Max Paths per Source | 10,000 | `--rt-max-paths N` |
| Random Seed | 31 | `--rt-seed N` |
| Deterministic | Off | `--rt-deterministic` |

```bat
run.bat --rt-capture --site a3_base --start-s 399 --seconds 1 --sensing fixed --rt-diffraction --rt-edge-diffraction --rt-depth 2 --rt-rays 20000 --rt-max-paths 10000 --rt-seed 31 --rt-deterministic --output outputs/a3-effects.sqlite
```

- Both diffraction sub-options require diffraction. Edge diffraction includes open edges. Lit region diffraction includes illuminated regions. Diffuse reflection uses a scattering coefficient of 0.2. Transmission uses Sionna RT refraction.
- Depth and seed accept zero. Depth zero skips interactions, leaving only enabled direct paths. Each interaction consumes depth, so traversing a closed box can require two interfaces. Enabled mechanisms do not guarantee detectable paths.
- Rays and maximum paths are independent positive integers. Higher values and deterministic generation can increase GPU memory use. A fixed seed alone does not guarantee repeatable path generation. The deterministic setting applies to Sionna RT path generation only.
- The SQLite manifest stores the settings in `config.rt_events`. Changing an option prevents channel reuse. The offline `--rt-scan` command uses the same names without the `rt-` prefix, for example `--no-los` or `--max-paths 10000`.

See [warehouse radio geometry](rt-capture.md#physical-assumptions).

## Frequency model

In **Simulate**, open A02, A03 or A05 base motion or a physical Batch SQLite file. Choose **Frequency model** independently of reception and sensing. A recorded sensor input keeps the original radio settings.

| Selection | CLI value | Evaluation |
|---|---|---|
| Center Frequency | `center` (default) | Nominal channel center, 6489.6 MHz on channel 5 or 7987.2 MHz on channel 9. |
| Carrier Frequency | `carrier` | Configured transmitter carrier. Both current DWM3001CDK profiles set this to the nominal center. This option does not add a frequency offset. |
| Sub-band Division | `subband` | Split the 499.2 MHz channel into N equal intervals. Evaluate each midpoint at the same TX time. Set **Sub-bands** or `--subbands N` (default 5, range 1–2048). |

For example, add `--frequency-model subband --subbands 5` to a physical Batch command. The five channel 5 midpoints are 6289.92, 6389.76, 6489.60, 6589.44 and 6689.28 MHz. One interval uses the original single-frequency filter. N intervals require N solver calls per uncached scene query. Start with a short interval. The selected model and frequencies are recorded in `config.rt_events.frequency_plan`. Check `performance.rt.frequency_solves` for the actual solve count. Reuse and resume require matching settings.

For multiple bands, MATLAB shifts each path coefficient to the common center phase reference and applies its fractional delay. Each band supplies its own frequency bins. An empty band contributes zero. Outside the nominal bandwidth the oversampled filter extends the nearest edge band. The inverse transform uses 8192 points, including 2048 in-band bins. The causal first 4096 taps are retained for linear convolution. This finite window and abrupt band boundaries may introduce ringing. The same filter is used for interfering packets and saved event IQ reconstruction. Link power shown in diagnostics averages the incoherent path power over all intervals. The board antenna is still a proxy, and splitting the band does not add measured antenna data.

## Firmware selection

Choose a [firmware deployment](firmware.md) for physical runs. Both example deployments use MATLAB CRC checking. Device programs control transmissions after errors. Use --firmware ds_twr for the reference four-message exchange or --firmware beacon for one-way broadcasts. Historical reception-model and grant-prediction switches are retired.

## Run a short experiment

Use the project environment and [RT setup](rt-capture.md). Start at the repository root with existing base assets. Use a new destination file in an existing directory for each command. On Linux use ./run.sh instead of run.bat.

1. Export the physical history once. This reads the verified base schedule. A2, A3 COL and A5 use a2_base, a3_base and a5_base respectively. No radio or physics engines start during export.

```bat
run.bat --export-physical --site a3_base --output outputs/motion.sqlite
```

2. Run one second from the 328 s mark with two independent policies. The default policy is Fixed. **Omitting --seconds runs through the remaining recording**, which may take many hours. The existing --rt-capture shortcut still defaults to one second.

```bat
run.bat --batch physical --input outputs/motion.sqlite --start-s 328 --seconds 1 --sensing both --output outputs/first.sqlite
```

3. Rerun communications with the same motion and optional exact channel reuse. The receiver may change. The selected firmware decides which requests to serve. Sionna RT remains ready for misses. A different channel, solver, site or antenna configuration requires a fresh run without --reuse-channels.

```bat
run.bat --batch physical --input outputs/motion.sqlite --start-s 328 --seconds 1 --receiver early --reuse-channels outputs/first.sqlite --output outputs/early.sqlite
```

4. To compare decisions under identical sensor traffic, start from a completed **event journal**. Select the source condition if more than one was recorded. --sensing chooses the target policies. --assign ROLE=MODULE works for both input types. The existing module graph and schemas still apply.

```bat
run.bat --batch sensors --input outputs/first.sqlite --condition 31/adaptive --sensing both --output outputs/decisions.sqlite
run.bat --verify-journal outputs/decisions.sqlite
run.bat --replay outputs/decisions.sqlite
```

This path needs neither MATLAB nor a CUDA worker. It preserves the source interval, failures, delivery times, poses and traffic. Reports enter the inbox after the recorded exchange, then become visible at the first eligible decision boundary. Requests are proposals only. The recorded_radio marker identifies inherited attempts, retries and energy. Do not use these as evidence of a new policy's radio costs. Sensor runs cannot supply new propagation data. Use physical input to evaluate a change to the transmission policy.

## Storage and timing

- mt.physical.v1 stores the complete keyframes, cargo events, mounting geometry, provenance, coordinate units and facility asset digest in SQLite. The original linear segments and unwrapped headings preserve sub-tick interpolation. Velocity is the segment slope. The matching local facility asset remains required. A scheduled trajectory is kinematic. Export does not run a new Isaac Sim simulation.
- The physical input supplies the controller and RT worker with the same motion. An absolute TX is the schedule start in ns plus the relative device TX time. No regular-rate channel sampling is used. Positions and evaluation truth are kept out of the module observation ports.
- The event journal retains path coefficients, packet seeds and clocks. See [waveform export](rt-capture.md) for desired signal reconstruction. The path cache reads the corresponding source window and keys each single-radio query by exact scene ns, direction and endpoints. It expires at the next control window. It does not interpolate CIRs or substitute a previously successful response.
- An incomplete communication or sensor journal can be continued using its original command plus --resume with unchanged sources and software. Fresh journals have independent run IDs. Keep the SQLite checkpoints with their run until it completes.

## Single-policy time parallelism

A Fixed physical Batch run with a journal uses the complete interval when the selected request policy and firmware publish a compatible calendar. The planner knows when a device may run. The firmware decides whether it actually transmits. The server still processes the recorded traffic in chronological order.

| Execution | Behavior |
|---|---|
| Automatic | Select the full schedule where supported. Adaptive policies retain their control boundaries. |
| Sequential | Run each reservation in order using the original event engine. |
| Parallel | Require whole-interval scheduling for Fixed. Reject incompatible firmware. Adaptive can only group independent work within its current window. |
| Window parallel | Retain the Phase 13 per-window scheduler for controlled comparisons. |

In Simulate, **Full horizon** means all transmission times can be determined in advance. **Full horizon · independent sessions** means sessions from the entire interval are eligible together. Within a session only the next confirmed event is eligible. The reference ranging firmware keeps this dependency after every receive interrupt. A missed poll creates no response job. Neither path forecasts success or schedules alternative failure branches. Interactive, recorded sensors, multi-policy comparisons and the optional GPU receiver FFT use separate execution paths.

### Matched comparison

Use unique output paths, identical inputs and an uncached deterministic solver. Repeat with beacon for the broadcast case.

```bat
run.bat --rt-capture --site a3_base --start-s 328 --seconds 1 --firmware ds_twr --rt-deterministic --serial --output outputs/serial.sqlite
run.bat --rt-capture --site a3_base --start-s 328 --seconds 1 --firmware ds_twr --rt-deterministic --window-parallel --rt-workers 2 --matlab-engines 2 --output outputs/window.sqlite
run.bat --rt-capture --site a3_base --start-s 328 --seconds 1 --firmware ds_twr --rt-deterministic --require-horizon --rt-workers 2 --matlab-engines 2 --output outputs/horizon.sqlite
run.bat --verify-journal outputs/horizon.sqlite
```

Use --time-parallel for automatic scope selection. --matlab-batch-size limits the number of ready receive operations per call. The full schedule overlaps ready RT and MATLAB operations by default. With --pipeline the window scheduler submits only ready jobs to available engines. The full scheduler also prioritizes the next contiguous results for ordered server processing while distant windows continue in the radio pool. --async-storage overlaps one ordered SQLite transaction. For a separate channel reuse comparison add --reuse-channels outputs/serial.sqlite and select a fresh output.

### Progress, interruption and recovery

1. The planner runs the firmware calendar and the independent UART downlink queue in order. It seals the reservations for the requested interval in horizon_plan. If interrupted before sealing, it starts planning again.
2. A bounded set of reservations drawn from widely separated windows enters the worker pool. Each reservation has a local device state and its own ordered interrupt stream. The scheduler groups ready jobs and can refill workers as soon as another causal dependency is resolved.
3. The journal retains completed windows in horizon_results and partial PHY responses in horizon_jobs. Durable replies are replayed into fresh device coroutines after checking the exact operation and its checksum. Uncommitted calls may repeat after a hard stop.
4. The server consumes windows in order. Each live plan must agree with the schedule. The transaction that commits the step and checkpoint releases its staged copy. Until this phase starts the file can contain completed radio work without replayable server frames. Use the original command with --resume and unchanged settings to continue.

The progress bar counts radio windows and ordered output steps separately. Full runs require disk space for staged results and the final journal. A memory limit on active windows does not impose a chronological lookahead.

### Measurement

Compare execution_s and total wall time independently. The former includes planning, radio execution and ordered server processing. Worker startup can dominate short intervals. Compare path_sha256, decisions_sha256 and the condition summaries before interpreting speed changes. The decisions hash covers the full results of each committed window, including paths, received bytes, timing, energy and serial records.

The temporal counters trace_cross_window, receive_cross_window and mixed_cross_window count pairs of intersecting worker calls containing different control windows. Their max_gap counterparts express the largest control-window separation in those pairs. Multiply by the control period for simulated seconds. The RT counter uses worker timestamps. The receiver counter measures calls to MATLAB. These intervals do not measure simultaneous GPU kernel occupancy. A missing counter means no such overlap was observed.

### Comparing parallel runs

Start with RT workers 2 and MATLAB engines 4 on a machine with sufficient RAM and GPU memory. These are independent process counts. Use the same input and a new journal for each comparison.

```bat
run.bat --warehouse scenarios/warehouse/a03_people.json --schedule a3_base --sensing fixed --seconds 1 --rt-deterministic --require-horizon --rt-workers 2 --matlab-engines 4 --matlab-batch-size 2 --pipeline --async-storage --audit-run --journal outputs/fixed-pipeline.sqlite
run.bat --warehouse scenarios/warehouse/a03_people.json --schedule a3_base --sensing adaptive --seconds 1 --rt-deterministic --window-parallel --rt-workers 2 --matlab-engines 4 --matlab-batch-size 1 --pipeline --async-storage --audit-run --journal outputs/adaptive-pipeline.sqlite
```

The pipeline never merges transmission times. A receive job may already contain several receivers. The batch size bounds ready operations and does not delay dispatch to fill a batch. The full scheduler retains a single ordered commit path. It pauses staging before handing SQLite to the server and waits for any pending transaction before staging more work.

For pipelined runs, performance.temporal reports busy_s (union of measured worker intervals), overlap_s (time with both RT and receiver activity), per-resource busy and dispatch times, job counts and early_handoffs. These measure host-side calls, not simultaneous GPU kernels. Staged radio time measures controller time spent advancing the fixed schedule, excluding overlapped server work. Journal preparation, compression, transaction and wait counters can overlap computation. Do not add concurrent counters to estimate elapsed time.

## Physical diagnostics

Choose **Simulate → Physical model → Detailed** for an A02, A03 or A05 physical run. Baseline keeps the previous solver inputs and omits the additional diagnostics. Both profiles use the same firmware, MAC, receiver, controller and server. Sensor-only replay cannot generate missing physical evidence. Install the pinned RT dependencies in the controller's isolated `.venv-rt`. The Isaac worker needs no new packages.

```bat
run.bat --warehouse scenarios/warehouse/a03_people.json --schedule a3_base --start-s 328 --seconds 1 --sensing fixed --fidelity detailed --rt-deterministic --journal outputs/physical.sqlite
set PYTHONPATH=src
.venv\Scripts\python.exe -B -m evaluation.physical outputs/physical.sqlite
.venv-rt\Scripts\python.exe -B -m evaluation.physical outputs/physical.sqlite --materials
```

**What the recording means**

- The manifest stores the schedule digest, asset fingerprints, solver settings, library versions and `runtime.rt.inputs.physical`. The latter indexes composed USD primitives by relative path. The flags distinguish included visual groups, RF selections, components used for clearance, and authored collision APIs. A visual primitive need not have a physics collider. The static audit counts exact duplicate triangles per material. It does not detect every overlapping solid. The visual roof is open. RT uses an assumed ceiling.
- Each step has a `physical_evidence` record with the smallest sampled forklift-to-person separation, scene time, component IDs, lift, attached load and closest points or a contact point. [FCL](https://pypi.org/project/python-fcl/) tests the individual convex pieces from the metre-scale USD asset. It includes the four wheels, forks, carried pallet and load, articulated arms and legs. Cylinders and spheres use the RF tessellation. The test samples the 60 Hz poses and midpoints, refining to eighth ticks near a gap below 0.1 m. A contact sample is not a unique collision. A short crossing between samples can go undetected. The evaluation leaves motion unchanged. The pre-existing Interactive envelope counter remains separate.
- Interactive uses the actual worker poses, interpolated route clocks and lift. Batch uses the immutable schedule. `--brake-ticks N` selects a kinematic ramp of 1 to 600 ticks for detailed Interactive runs, default 30. The inspection command reconstructs issuance, application, first speed-scale decrease, route stop, stationary sample and resumed displacement. Unobserved transitions remain unreported. No tire model, impact response or measured braking performance is implied.
- At every transmission, [Sionna RT](https://nvlabs.github.io/sionna/rt/tutorials/Mobility.html) receives the endpoint velocities from a one-millisecond pose difference within the available motion history. The journal keeps endpoint yaw and velocity and path Doppler. The waveform uses the frozen channel at launch. Moving limbs and cargo affect geometry at each launch, without per-reflector velocity or within-packet time evolution. Repeatedly evaluating a path at one frequency is not a wideband measurement.
- Use `--cargo-material wood` (default), `chipboard` or `plywood` to vary the assumed ITU layer for freight and undivided stock. Separately authored pallets retain wood. The report reads the installed Sionna ITU-R P.2040 definitions for each solved frequency. Layer thickness, board elevation pattern, human dielectric and diffuse scattering are assumptions. Wheels are included in clearance only. No glass or rubber is inferred from an object's color.
- The [DWM3001CDK](https://www.qorvo.com/products/ek/DWM3001CDK) profile represents a radio configuration. It has no per-board calibration. The manifest records TX reference and noise floor in dBm, clock errors and trims in ppm, timing jitter and antenna delays in ns. TX and successful RX records use simulated 64 ticks per ns, separate from scene time, rounded arrival, completion and the receiver estimate. No per-board accuracy bound is claimed.

**Selected waveform evidence**

Add `--iq-events 1000000:1000001` to capture packets launched at run-relative 1 ms. The upper endpoint is exclusive. The interval must fit the run and span at most 100 ms. One evaluated link can occupy more than 10 MiB of JSON before compression. Use a narrow interval, particularly for Adaptive. Waveform capture is off by default.

Inspect one transmitted frame with `-m evaluation.physical outputs/physical.sqlite --tx-id w0s0:8 --rx worker1` in the controller environment. The ID and receiver depend on the run. The tool reports sample counts without printing raw arrays. Within a step, follow `results[condition].attempts[].legs[]` by `tx_id` and `rx`. The raw `propagation.paths` include absolute propagation delays and complex carrier-referenced gains. MATLAB applies the [ChannelFilter](https://www.mathworks.com/help/comm/ref/comm.channelfilter-system-object.html) coefficients and existing band assembly once. The `iq` field stores `tx`, the equivalent discrete `filter`, and `rx` after interference and noise. Each is a base64 byte string of interleaved real and imaginary doubles with `byte_order` and `sample_hz`. The estimated receiver CIR, synchronization and CRC fields remain independent. A disabled receiver, missing path or rejected level can prevent waveform evaluation entirely. These evaluations are private to the recording and do not enter the firmware callback.

Run `tests/verify_physical_rt.py` and `tests/verify_rt.py` using the RT interpreter with `src` on the Python path. The fixed-transmission sweep compares the assembled complex filter and power-delay profile against 16 bands as a numerical reference. Hardware validation still requires independent scene and board measurements, synchronized clocks, failed reception records and separate calibration and evaluation runs.
