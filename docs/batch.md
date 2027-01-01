# Batch simulation

Batch evaluates all communications granted by the simulated MAC over a fixed motion history. Recorded motion is read-only. Estimation, risk and sensing modules run again. Their outputs cannot change the path. Use [Interactive simulation](interactive.md) to apply vehicle commands during a run.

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

## Reception models

New `--batch physical` runs default to `--reception-model ideal`. Specify `realistic` when reproducing the original decoder experiment. The legacy RT capture shortcut retains its original receiver. Keep the model constant when resuming a run. A completed `--batch sensors` input inherits the original reception model and interval, including data gaps. It rejects a reception override. Older journals without this field retain their recorded results.

In **Simulate**, choose a base schedule or use **Open Batch SQLite** to load a motion export or completed radio recording. **Reception** is independent of **Sensing**. The base-site form starts with Fixed and Ideal. Select a single policy for parallel execution across time. Replay shows the model alongside the recording.

| Setting | Ideal | Realistic |
|---|---|---|
| Absolute-time RT, delay, waveform, interference and noise | Enabled | Enabled |
| Timing | Same preamble timing estimator | Same preamble timing estimator |
| Reply schedule | All three transmissions are scheduled for each grant | Successful reception triggers the next reply |
| Payload and CRC | Decode when synchronization permits. No extra random dropout | Decode when synchronization permits. Configured loss model applies |
| No path or no timing estimate | Measurement unavailable, no retry or invented range | MAC failure handling |
| Retry | Disabled | Subject to deadlines and MAC arbitration |

Ideal assumes successful delivery for scheduling only. Poll starts at the granted time. Response starts one frame duration plus the responder's nominal 100 microsecond turnaround later. Final follows Response by one frame plus the initiator's nominal 150 microsecond turnaround. The turnarounds include clock skew and round up to whole nanoseconds. Propagation delay and receiver estimates enter the measured timestamps. They cannot move the planned transmissions. A failed leg leaves the exchange without a usable range even though the remaining legs still run. Use Realistic for arrival-driven turnarounds and retransmission behavior. Older Ideal recordings that skipped CRC retain their original evidence.

The journal stores the reception model in the manifest, the attempt's `measurement_valid`, the packet's `crc_checked` and, when checked, `crc_ok`. A CRC field records the last actual check if a fallback decoder was used. The summary counts packets checked and passed. The MATLAB profile separates preamble recovery and equalization, payload decoder time and CRC detection within decode time. Worker times can overlap.

### Short comparison

Use a different output for each run. Run the motion export below once if needed.

```bat
run.bat --export-physical --site a3_base --output outputs/a3-motion.sqlite
run.bat --batch physical --input outputs/a3-motion.sqlite --start-s 328 --seconds 3 --sensing fixed --reception-model ideal --time-parallel --matlab-engines 2 --output outputs/ideal.sqlite
run.bat --batch physical --input outputs/a3-motion.sqlite --start-s 328 --seconds 3 --sensing fixed --reception-model realistic --time-parallel --matlab-engines 2 --output outputs/realistic.sqlite
```

For a reference replace `--time-parallel --matlab-engines 2` with `--serial`. Compare the same model with `--reuse-channels` pointing to its completed reference for numerical checks. Time independent uncached runs for speed comparisons.

### Scheduling

- **Fixed + Ideal** is the default for physical Batch. The planner uses the fixed adapter, slot budget and device ordering to generate every admitted Poll, Response and Final for the requested duration. Each row identifies the absolute scene time in nanoseconds and ordered endpoints. There is no periodic CIR sampling grid.
- Each Sionna RT worker owns a scene. Idle workers draw up to four adjacent events from the same ordered queue. Every event keeps its timestamp, radio endpoints, frequency plan and independent solves. The worker reuses unchanged geometry and updates changed transforms, including lift and gait. SQLite stores each path and checksum by planned sequence number.
- By default MATLAB starts after the last RT path is stored and RT workers have closed. This mode commits every 128 paths and at completion. Use `--serial` for one worker and sequential reception.
- In SIMULATE select Fixed Ideal and parallel execution, then **Overlap RT and MATLAB**. This enables `--pipeline --async-storage`. Both pools stay resident. A dedicated writer publishes complete prefixes after small RT batches. MATLAB reads only committed, checksum-verified windows. The controller commits decisions in clock order. A separate writer may hold one pending step. A missing path or worker failure stops the run. Resume the same journal with identical options and `--resume` to skip durable paths and restart at the controller checkpoint. Keep space for both tables and the WAL.
- With `--pipeline`, `trace_s` and `receiver_and_control_s` overlap. Use `execution_s` for processing time. This includes planning and the concurrent phase. `window_wait_s` counts controller waits for complete RT windows. `performance.window_ms` summarizes control-loop elapsed time, including any lookahead and excluding the final flush. Interactive can prepare a checkpoint during a remote commit, but waits for the acknowledgement before writing it or advancing.
- Inspect `performance.propagation` for plan, trace, receiver and control time, per-worker query counts, reuse and resume counts. Overlap measures calls at distinct scene timestamps on a shared host clock. It cannot establish simultaneous GPU kernel residency. The later temporal counters cover only the receiver stage in this mode.
- Adaptive and multi-policy experiments schedule on current requests. Whole-horizon planning requires a supported periodic adapter and a single fixed policy. Realistic groups independent grants only until a possible retry, shared device constraint or new arrival could change the winner. This can serialize adjacent slots that use the same tag. More workers can increase overhead.
- To reproduce bounded success forecasting, set `--reception-model realistic --time-parallel --predict-grants`. This may discard unused work and does not enumerate failure branches. The legacy RT capture example below uses this scheduler. Only the live MAC commits the selected grants.
- The parallel implementation processes SQL checkpoints and controller decisions in time order. No assumption is made that a GPU can trace a complete hour in one call.

## Run a short experiment

Use the project environment and [RT setup](rt-capture.md). Start at the repository root with existing base assets. Use a new destination file in an existing directory for each command. On Linux use ./run.sh instead of run.bat.

1. Export the physical history once. This reads the verified base schedule. A2, A3 COL and A5 use a2_base, a3_base and a5_base respectively. No radio or physics engines start during export.

```bat
run.bat --export-physical --site a3_base --output outputs/motion.sqlite
```

2. Run one second from the 328 s mark with two independent policies. Ideal defaults to Fixed. **Omitting --seconds runs through the remaining recording**, which may take many hours. The existing --rt-capture shortcut still defaults to one second.

```bat
run.bat --batch physical --input outputs/motion.sqlite --start-s 328 --seconds 1 --sensing both --output outputs/first.sqlite
```

3. Rerun communications with the same motion and optional exact channel reuse. The receiver may change. The MAC still decides which requests are admitted. Sionna RT remains ready for misses. A different channel, solver, site or antenna configuration requires a fresh run without --reuse-channels.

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
- The physical input supplies the controller and RT worker with the same motion. An absolute TX is the schedule start in ns plus the relative MAC time. No regular-rate channel sampling is used. Positions and evaluation truth are kept out of the module observation ports.
- The event journal retains path coefficients, packet seeds and clocks. See [waveform export](rt-capture.md) for desired signal reconstruction. The path cache reads the corresponding source window and keys each single-radio query by exact scene ns, direction and endpoints. It expires at the next control window. It does not interpolate CIRs or substitute a previously successful response.
- An incomplete communication or sensor journal can be continued using its original command plus --resume with unchanged sources and software. Fresh journals have independent run IDs. Keep the SQLite checkpoints with their run until it completes.

## Performance controls

The default scheduler advances each independent condition to a confirmed trace or receive operation, groups ready jobs and restores results to their original streams. Each exchange still waits for the preceding reception before sending its reply. The current serialized MAC typically leaves one job ready for a single policy. Multiple policies may expose independent operations at different timestamps.

| Option | Behavior |
| --- | --- |
| --async-storage | Overlap one immutable SQLite write with computation. Shutdown drains outstanding work. Resume starts from the last committed window. |
| --pipeline | Overlap RT and MATLAB for time-parallel Fixed Ideal with fresh paths. |
| --time-parallel | [Overlap work at distinct times in one policy](#single-policy-time-parallelism). |
| --serial | Run conditions sequentially for a reference measurement. |
| --rt-workers 2 | Use 1 to 8 CUDA workers for Fixed Ideal (default 2). Other physical modes allow 1 or 2 (default 1). |
| --matlab-engines 2 | Use 1 to 8 CPU sessions with time-parallel Fixed Ideal, or 1 to 2 for other time-parallel runs. |
| --matlab-batch-size 4 | Limit parallel Fixed Ideal calls to 1, 2, 4 or 8 confirmed exchanges per leg within a window. Defaults to 4 with four sessions and 2 otherwise. |
| --uwb-gpu-batch | Experimentally group up to eight compatible synchronization FFTs, reduced when GPU memory is scarce. This requires MATLAB GPU support. |

Compare the same input, seed, channel, interval and policy set. Use a common --reuse-channels journal to remove GPU retracing variability when comparing dispatch modes. Independently traced CUDA paths and floating-point receiver implementations may differ. Validate packet times and statuses separately from full trace hashes.

The summary separates startup_s and execution_s. performance.seconds gives the outer wall-clock costs. Under performance.rt, dispatch_s is wall time and rpc_s is summed worker time, which may overlap. solve_cir_s includes CIR evaluation and array transfer. performance.matlab.packets_s includes the engine call, signal creation, channel filtering and decoding. Nested times must not be added to the outer total. Caches, worker count, GPU columns and actual engine calls are reported separately. All performance counters cover the current invocation only.

## Single-policy time parallelism

The following examples cover the legacy capture and predictive Realistic schedulers. See [Scheduling](#scheduling) for the separate Fixed Ideal phases.

Use one policy and a recorded base site. Both commands run all MAC traffic over the same three simulated seconds. The first is the sequential reference. The second pipelines one CUDA scene worker and two separate CPU MATLAB sessions. Allow enough memory for both MATLAB processes.

```bat
run.bat --rt-capture --site a3_base --start-s 328 --seconds 3 --sensing adaptive --serial --output outputs/serial.sqlite
run.bat --rt-capture --site a3_base --start-s 328 --seconds 3 --sensing adaptive --time-parallel --matlab-engines 2 --output outputs/time.sqlite
```

To run with a motion file, replace `--rt-capture --site a3_base` with `--batch physical --input outputs/motion.sqlite --reception-model realistic`. Add `--predict-grants` only to the parallel command to match the legacy scheduler. For a controlled comparison on the exact same paths, repeat the second command with `--reuse-channels outputs/serial.sqlite` and a fresh output. Verify each run with `--verify-journal`. Exact path reuse changes the workload, so compare uncached times separately.

### Ordering and isolation

- `--time-parallel` is opt-in. It supports a single policy and seed, isolated slots and automatic RT. The CLI defaults to two CUDA workers for Fixed Ideal, one otherwise, and one MATLAB engine. A ray trace at one simulated time can overlap a receiver call at another. With `--matlab-engines 2`, two independent exchanges can also run MATLAB concurrently. With `--rt-workers 2`, separate worker processes can trace two timestamped scenes concurrently. Increasing process count costs memory and startup time. GPU receiver FFT modes and multi-policy batching remain separate experiments.
- The predictive scheduler forecasts successful grants from already issued requests in the current and next control window. A candidate owns its temporary packet state and deterministic seeds. It uses absolute scene time and ordered endpoints. The exchange waits for a successful poll and response before proceeding. No future controller decision is evaluated in advance.
- The ordinary MAC still decides priority, timeouts, retries, deadlines, budget, and device availability. Only the result matching the actual slot and pair can contribute to the journal, energy ledger or inbox. The payload and random streams in this model depend on the fixed configuration, seed, pair, leg and timestamp. Extend the match key before adding mutable payloads or receiver state. If the grant changes, a replacement job runs and unused candidates are cancelled or discarded. Checkpoints contain only committed simulation state. On resume provisional work is regenerated.
- This is bounded time parallelism. The controller commits windows in order. It never divides the trajectory into independently initialized segments or replaces the MAC with a fixed transmission frequency.

### Measurement

The performance.temporal summary reports matched and fallback exchanges, discarded work and committed packet count. The RT and MATLAB work counters include computed speculative work. Lookahead counts submissions from later windows. The overlap_s metric is the union of wall intervals during which at least two distinct accepted simulation timestamps were in RT computation or receiver calls. Each RT worker measures its own scene update through path extraction. Receiver intervals include MATLAB call overhead. These timings do not measure hardware kernel occupancy. The RT and receiver overlap fields may overlap each other. Cross_window counts intersecting operation pairs from different windows, including those separated by idle ticks. The example field gives the longest such overlap and both absolute simulation timestamps. Summed engine time can exceed the run time. In confirmed mode, commit_wait_s counts wall time spent collecting scheduled receiver results. It is part of the receiver stage. In parallel Fixed Ideal, matlab_batch_size reports the selected limit. Compare packet_calls.misses with packet_calls.engine_calls for the effective batch size.

Use `--serial` as the reference if checking numerical differences. Fresh GPU traces can vary across runs. Compare committed endpoints, integer clocks, retries, CRC outcomes, reports, requests and energy in addition to the full decision digest.
