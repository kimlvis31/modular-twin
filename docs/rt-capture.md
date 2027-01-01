# Warehouse radio events and waveform capture

The three base schedules use Sionna RT and MATLAB on MAC transmissions. A separate offline scan remains available for channel benchmarks.

## Setup

Use the source checkout with the normal project setup, Python 3.12, an NVIDIA CUDA-capable GPU and an existing verified base schedule. The three base folders under outputs supply the schedule and provenance files. The matching authored USDA assets live under assets/warehouse. These local research assets are required. Set MATLAB_ROOT if the installation differs from the default Windows R2026b path. The MATLAB Python engine is loaded from extern/engines/python/dist.

On a new Windows checkout, run these commands from the repository root. Skip creation if the dedicated environment already exists.

```bat
.venv\Scripts\python.exe -m venv .venv-rt
.venv-rt\Scripts\python.exe -m pip install -r setup\requirements-rt.txt
```

If the optional environment was created without pip, the project uv executable can install the same requirements into it.

```bat
.tools\uv\bin\uv.exe pip install --python .venv-rt\Scripts\python.exe -r setup\requirements-rt.txt
```

## Simulate actual transmissions

In SIMULATE select a2_base, a3_base or a5_base. These are the four-truck, fifty-worker schedules. The same controller runs from the command line. Use a fresh destination for each recording.

```bat
run.bat --rt-capture --site a3_base --start-s 328 --seconds 1 --output outputs/events.sqlite
run.bat --rt-rebuild outputs/events.sqlite --start-ms 328000 --until-ms 328002 --output outputs/event-iq.sqlite
run.bat --replay outputs/events.sqlite
```

The shortcut defaults to one second, A03 COL, start zero, channel 5 and adaptive sensing. Use --dwm-channel 9 for channel 9. See [Sionna RT path options](batch.md#sionna-rt-path-options) for all interaction, computation and reproducibility settings. The equivalent full command accepts the normal policy and module options.

```bat
run.bat --warehouse scenarios/warehouse/a03_people.json --schedule a3_base --start-s 328 --seconds 1 --sensing adaptive --journal outputs/another-event-run.sqlite
```

The schedule clock is the start offset plus the integer simulation time in nanoseconds. Control decisions occur at the configured boundary rate. The default MAC admits at most eight attempts per 100 ms window with one exchange per slot. The default scheduler launches the solver on confirmed transmissions. The optional [time-parallel scheduler](batch.md#single-policy-time-parallelism) computes isolated candidates and commits confirmed transmissions only. A scheduled poll goes from the selected anchor to the tag. A valid reception permits the reverse response and a valid response permits the final transmission. Retries get a fresh timestamp. The legacy candidate precomputation is disabled. A failed poll has no response. An idle interval launches no RF query.

At each TX, the worker interpolates the verified schedule and moving objects at the exact scene time. It batches only same-time transmitters and includes overlapping active receive paths. Sleeping radios have no sampled waveform. The current base MAC is serialized. It does not emulate arbitrary firmware or passive listening on every antenna. A single MATLAB receiver session suffices for this profile. Time-parallel runs can overlap two independent receiver sessions. The DWM receiver uses packet-specific data, channel gains and additive noise. Arrival uses the first physical path rounded up to the next nanosecond. A noisy clock estimate cannot make the next send precede reception. A decoded measurement enters the controller inbox only after completion and configured transport delay, and is read at a subsequent eligible boundary.

The normal SQLite step stores each attempt's ordered legs, including tx_ns (relative), scene_ns (absolute schedule time), arrival_ns, successful rx_end_ns, module IDs, delivery status, seeds and propagation paths. Reports retain completed_ns and available_ns. Physical arrival may be null for no signal. The original journal and its resume rules remain authoritative. Previous offline captures are still readable.

Use --rt-rebuild on a completed event journal to export selected desired TX, CIR and RX arrays without retracing. Bounds are absolute schedule milliseconds, lower inclusive and upper exclusive. Optional --tx and --rx filters use IDs such as F1.A1 and P1.T1. Use short intervals. Each event has a separate waveform snapshot, with the actual payload seed and address. The export excludes interference and receiver noise. The events table retains condition, attempt, phase, times, modules and status. The waveform table stores zlib-compressed little-endian complex64 arrays and sample rate. This export does not resume.

## Fixed-interval benchmark only

The earlier fixed-interval --rt-capture command is now --rt-scan. Its --step-ms value never controls the simulation. The rest of this document describes that diagnostic scan.

These examples use new destination names. Existing files are protected. The default reference captures 100 independent transmissions spaced by 100 ms in A03 COL from 325 s inclusive through 335 s exclusive. Each transmission is evaluated for P2.T1 and four roof receivers on F2 on channel 5. Choose a shorter interval to limit disk use.

```bat
run.bat --rt-scan --output outputs/example-iq.sqlite
run.bat --rt-scan --site a5_base --start-ms 300000 --duration-ms 60000 --step-ms 1000 --channel 9 --all-links --paths-only --output outputs/example-paths.sqlite
run.bat --rt-rebuild outputs/example-paths.sqlite --tx P2.T1 --rx F2.A1 F2.A4 --start-ms 328000 --until-ms 331000 --output outputs/example-selected.sqlite
```

Use ./run.sh with the same arguments on a compatible Unix installation. The validated environment is Windows. Add --resume to the original command to continue after the last committed timestamp. Settings, source files and scene hashes must match. A rebuild reads the supplied journal in read-only mode, selects recorded timestamps without interpolation, and uses MATLAB without launching the tracer. Up to eight selected links can be rebuilt together. With direct capture, MATLAB blocks are streamed in groups of eight. Select --paths-only when scaling up. An all-link waveform capture may need hundreds of gigabytes even over short windows.

Use --tx F1.A1 --rx P1.T1 to reverse direction explicitly. No reciprocity assumption, scheduling or packet interference is imposed. The same reference sequence is used for every simulated transmission. A column represents one receiver at the specified transmission time. A waveform has its own local sample clock. The 100 ms example spacing does not imply a static channel for 100 ms.

## Physical assumptions

- Sionna RT 2.2.1 on CUDA solves absolute delays and complex baseband gains. The default uses line of sight and up to two specular bounces, 10,000 samples per source and seed 31. The offline --rt-scan command accepts --depth, --rays, --max-paths and the other [solver settings](batch.md#sionna-rt-path-options) without the rt- prefix. Material thickness is represented by a thin-layer approximation. Diffuse scattering coefficient 0.2 is exploratory. Ray counts must be checked for convergence.
- The controller and worker check the same transitive warehouse USD file hashes. Independent RT processes use OpenUSD from `setup/requirements-rt.txt`. Isaac Sim uses its bundled OpenUSD. The converter composes instance references and transforms, hides demonstration actors and stock, and uses the scheduled inventory, forklift lift, loads and worker transforms. A02 uses stack assets and paper loads, A03 uses freight, and A05 uses the composed rack geometry.
- RF geometry uses tagged components. Slab tops and wall midplanes represent thin layers, with an assumed ceiling at the highest wall top. Dock hardware, racks and forklift RF components use the steel preset. Paper, pallets and boxes use the wood preset. Material classes and thicknesses are simulation assumptions. Visual shaders do not specify dielectric measurements.
- Worker RF surfaces use triangulated torso, head, arms, hands, legs and footwear. The moving parts rotate about the shoulder and hip transforms from Worker.usda. The invisible physics envelope is excluded. The tag center is 168 mm forward at 1.31 m above the floor. The 46 mm housing sits flush against the 145 mm torso radius. The assumed body has relative permittivity 35 and conductivity 4 S/m. Closed surfaces can add multiple interfaces under transmission. Clothing, articulated knees and elbows, antenna housing scattering and measured body or antenna responses are outside this model.
- Batch and Interactive use the replay gait at the absolute scene time of each transmission. The hour clips use a nominal 0.57 m step, opposite arm and leg swings of up to 13 and 17 degrees, and neutral limbs during stops and in-place turns. Key times are authored at 60 Hz. The solver interpolates at fractional time codes and applies the pose to every sub-band of the event. Sampling out of order or restoring a run preserves the phase. The synthetic motion is independent of the receiver and the forklift brake policy. Earlier static-pose results require a fresh radio run for comparison.
- The cdk-proxy pattern assumes vertical polarization, a dipole elevation cut and the channel 5/9 peak gains of 2.5/2.0 dBi in the [DWM3001C data sheet](https://www.mouser.com/catalog/specsheets/Qovro_7-7-2022_DWM3001C%20Data%20Sheet%20%281%29.pdf#page=13). Use --pattern iso or dipole as controls. The proxy has no measured complex 3D antenna phase or installed calibration.
- The reference uses channel 5 at 6489.6 MHz or channel 9 at 7987.2 MHz and 499.2 MHz bandwidth. Each timestamp is a frozen scene. The path coefficients use the center frequency. The sensitivity experiment independently repeats tracing across 65 frequencies. No wideband per-material fit is inferred from that one pose. The zero Doppler column reflects a frozen snapshot. Moving endpoints are retraced for the next timestamp.
- MATLAB generates a seeded BPRF reference with code 9, 64-symbol preamble, STS off and a 32-byte PSDU. It applies fractional delays via the coefficients of comm.ChannelFilter and removes the filter group delay. The carrier phase and antenna gains are already in the supplied complex baseband coefficients. The reference TX has unit mean power. The stored RX is a noise-free, complex baseband equivalent at the receive antenna, without AGC, ADC, DW3110 correlation, synchronization, ranging or CRC decisions.

## SQLite

rt_run holds the input manifest and completion state. frame stores integer nanoseconds, radio poses and timing. rt_snapshot identifies TX, RX, carrier and status for each link. no_path means the configured solver returned no valid path. An uncommitted timestamp has no frame. rt_path stores absolute tau_s, gain_re, gain_im, interactions with owner IDs and positions in metres, departure and arrival angles in radians and Doppler in Hz. waveform uses snapshot 0 for the shared TX and snapshot IDs for cir and rx. CIR is the sampled channel filter. Payloads are zlib-compressed little-endian complex64 arrays with SHA-256 over decompressed bytes. Sample n is at t_ns + n * 1e9 / fs_hz in nanoseconds. Simultaneous columns share zero padding up to the longest filter in their block.

```sql
SELECT s.t_ns, s.tx, s.rx, s.status, COUNT(p.ordinal) AS paths,
       MIN(p.tau_s)*1e9 AS first_ns
FROM rt_snapshot s LEFT JOIN rt_path p ON p.snapshot=s.id
GROUP BY s.id ORDER BY s.t_ns, s.rx;
```

Run the following from the repository root in PowerShell, using the optional environment. The explicit engine checks use local schedules and MATLAB. The benchmark measures channel solving and extraction. The sweep reports relative complex frequency-response differences at a fixed A03 pose and time offsets. Choose unused output paths.

```powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
.\.venv-rt\Scripts\python.exe -B tests/verify_rt.py
.\.venv-rt\Scripts\python.exe -B -m radio.rt_benchmark outputs/new-benchmark
.\.venv-rt\Scripts\python.exe -B -m radio.rt_sweep outputs/new-benchmark/sweep.json
```

[Path solver](https://nvlabs.github.io/sionna/rt/api/paths_solvers.html) · [Path and CIR conventions](https://nvlabs.github.io/sionna/rt/api/paths.html) · [Radio materials](https://nvlabs.github.io/sionna/rt/api/radio_materials.html) · [MATLAB channel filter](https://www.mathworks.com/help/comm/ref/comm.channelfilter-system-object.html)
