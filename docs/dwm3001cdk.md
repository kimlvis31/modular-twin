# DWM3001CDK warehouse experiments

Use [the DWM scenario](../scenarios/warehouse/dwm3001cdk.json) for Phases 25–27.5.
The original [HPRF scenario](../scenarios/warehouse/beta.json) remains available
for reproducing earlier work. Commands run from the repository root.

```powershell
.\run.bat --warehouse scenarios/warehouse/dwm3001cdk.json --physics isaac --radio matlab --channel auto --receiver adaptive --journal ch5.sqlite
.\run.bat --warehouse scenarios/warehouse/dwm3001cdk.json --dwm-channel 9 --physics isaac --radio matlab --channel auto --receiver adaptive --journal ch9.sqlite
.\run.bat --verify-journal ch5.sqlite
.\run.bat --replay ch5.sqlite
.\run.bat --compare-receivers --dwm-channel 5
```

## MATLAB execution and reproducibility

The schedule viewer offers **MATLAB engines** for A03 People and the three
base sites. It defaults to four local sessions. The CLI defaults to one.
Set --matlab-engines from 1 to 8 for warehouse experiments. An explicit
choice overrides MT_MATLAB_ENGINES. Multiple engines increase startup time
and memory usage per concurrent experiment. Start small on shared machines.

~~~powershell
.\run.bat --warehouse scenarios/warehouse/a03_people.json --schedule a3_base --seconds 10 --sensing adaptive --channel auto --dwm-channel 5 --matlab-engines 4 --journal a3-short.sqlite
~~~

The controller uses separate MATLAB processes. With multiple sessions it
requests a single computational thread per engine. Independent packets of
the same DS-TWR phase are distributed in round-robin order. The controller
waits for results, restores their order and computes the next transmission
time only after decoding. Each packet keeps its own payload and noise seeds.
This path uses the [MATLAB Engine for Python](https://www.mathworks.com/help/matlab/matlab_external/start-the-matlab-engine-for-python.html)
and [asynchronous calls](https://www.mathworks.com/help/matlab/matlab_external/call-matlab-functions-asynchronously-from-python.html).
The default CPU path does not require Parallel Computing Toolbox.

For a DWM3001CDK scenario select **GPU receiver FFT** in Simulate or add
`--uwb-gpu` to the warehouse command. This experimental option uses
[Parallel Computing Toolbox](https://www.mathworks.com/help/parallel-computing/gpuarray.html)
on the controller host. Each MATLAB session selects its default GPU.
The journal records the device names in `runtime.gpu_fft`. A missing GPU
or license fails the requested run. Clear the checkbox or omit the flag
to run on CPU. The remote Isaac Sim renderer is independent of this choice.

The GPU computes double-precision FFT correlation for preamble timing.
Only the correlation window returns to the CPU. Waveform generation, channel
and noise generation, peak selection, decoding and CRC still use the CPU.
This path does not invoke GPU Coder or require a compiled MEX file.
Host transfers and multiple sessions sharing a GPU can offset FFT savings.
Compare short runs on the target computer before selecting this option for
long captures. To include the optional CPU/GPU comparison in
`tests/run_tests.py`, set `MT_TEST_GPU=1` for the test process.

For the experimental **matrix FFT** variant use `--uwb-gpu-batch` in the CLI.
It implies `--uwb-gpu`. The viewer checkbox continues to use one FFT per
packet. Without either option the controller uses the CPU.

~~~powershell
.\run.bat --warehouse scenarios/warehouse/a03_people.json --schedule a3_base --seconds 1 --sensing adaptive --channel auto --dwm-channel 5 --matlab-engines 4 --uwb-gpu-batch --journal a3-gpu-batch.sqlite
~~~

Within one engine call, up to eight independent ray responses on the same
channel share a double-precision FFT along the sample dimension. A column
contains one packet. Absent signals retain their output positions. Single
packets and variable-length industrial responses use the scalar path.
The batch never waits for another slot, transmission phase or control step.
The MAC still resolves grants in time order and may discard speculative
work after a retry. The controller consumes reports only when their
availability time has passed. The journal records `runtime.gpu_batch`.
The summary's `performance.packet_calls.gpu_batches` and `gpu_columns` count
matrix calls and signals computed, including discarded candidates.
With eight slots and four engines, each engine handles at most two signals
per matrix in the base schedules. Compare warm runs with the same engine
count before enabling this mode.

For single-transmitter schedules the PHY can precompute candidate packets for
different slots within one decision interval. The MAC still grants slots in
time order. A changed winner due to retry, priority, or radio occupancy gets a
new calculation. Only matching time and radio pairs contribute to metrics,
energy, delivery and control. Extra candidate evaluations can increase cache
miss counts. Set MT_UWB_BATCH=0 to disable this scheduling optimization.
Resume requires identical source, settings, engine count, GPU selection and batching mode.

For ray propagation, the project calculates obstruction and reflection paths
in Python. MATLAB applies the fractional-delay filter at the original delay
and keeps the full impulse response. Hybrid decoding shares synchronization
within one received packet. MathWorks generates and decodes the HRP waveform
and implements the CRC operations. The project implements the channel filter,
synchronization, equalization and the DS-TWR clock model. Compare status,
bit errors, packet ordering and integer times exactly. Floating point
reordering can slightly change continuous values and therefore trace hashes.

In MATLAB, add src/radio/matlab and tests to the path and run
verify_uwb_paths to compare against full-length convolution.

## What the profile represents

[Qorvo's DWM3001CDK](https://www.qorvo.com/products/ek/DWM3001CDK)
contains a [DWM3001C](https://www.qorvo.com/products/p/DWM3001C) module with
a DW3110. Verify the firmware settings on your board before comparing results.
The experiment uses BPRF, channel 5 (6489.6 MHz) or 9 (7987.2 MHz), preamble
code 9, 64 symbols, no STS and a synthetic 32-byte PSDU. The PHY rate is set
by the MATLAB BPRF configuration. At 1.9968 GHz, MATLAB R2026b produces 267136
samples per frame, rounded up to 133783 ns. Changing the frame configuration
requires updating both the MATLAB generator and the scheduler.

The model does not run the vendor receiver or FiRa firmware. For each leg a
synthetic 32-bit link and leg identifier, 208 random data bits and 16 CRC bits
are transmitted. The MAC checks the link after CRC. Poll, Response and Final
use nominal turnaround gaps of 100 and 150 microseconds. The DS-TWR estimator
consumes separately simulated timestamps. A failed leg stops the transaction.
Timing constants, antenna residuals and packet fields require firmware-specific
validation. This profile makes no interoperability or secure-ranging claim.

## Radio and receiver

* In ray mode, all paths use the same 25-tap fractional delay and carrier phase.
  A TE Fresnel coefficient and roughness attenuation model each configured
  surface. Single-bounce specular paths, fixed polarization, assumed material
  constants, and scalar per-object obstruction losses approximate the scene.
  The nominal link budget adds path powers. The waveform sums complex amplitudes
  so phase cancellation survives the addition of thermal noise.
* The receiver correlates with the known header. It subtracts autocorrelation
  lobes and selects up to eight delay peaks within 256 samples of the strongest.
  The CIR fields are receiver estimates. For a single finger MATLAB may return
  a scalar. `--receiver` chooses a timing rule (peak, early or adaptive).
  `radio_profile.equalizer` selects a separate data path. Choices are peak,
  normalized LMS, empirical linear MMSE with diagonal loading, and selective
  RAKE, plus the default hybrid sequence. Equalizers use the known preamble. The decoder never selects a filter
  by looking at the transmitted payload or the simulated path list.
  See [MathWorks' UWB equalization example](https://www.mathworks.com/help/comm/ug/uwb-channel-model.html).
* With `mac.interference` set to `waveform`, simultaneous same-leg transmissions
  contribute actual delayed BPRF frames. Desired-channel noise uses SNR to avoid
  counting those interferers twice. No SINR threshold discards weak frames in
  this mode. `power` selects the older SINR approximation. Other-slot and
  cross-leg interference are outside the current model.
* The per-decision `attempt_budget` and optional whole-run `run_attempt_budget`
  include retries. The latter stops spending once exhausted. Report the actual
  count and duration because lower-demand policies may never reach the cap.
  The PHY summary reports PER across all offered frames and BER only across
  full-length decoded PSDUs. Sync failures and dropouts have no decoded bits.
  The experiment logs CRC, foreign frames and other failures separately.

## Energy accounting

The built-in module profile uses representative 25 °C values from the
DWM3001C data sheet, Rev C, table 5. The simulation assumes 3 V. TX/RX
are 40/40 mA on channel 5 and 45/45 mA on channel 9. INIT uses 6 mA,
IDLE uses 18 or 32 mA, and sleep uses 0.00085 mA. Processing uses IDLE
as a proxy. RX includes the configured guard, timeout uses RX, and the
ledger integrates state durations per tag. `board_ma` adds a constant
independently measured board load (default zero), included in total energy
and separately reported as `board_mj`. USB, J-Link, sensor activity and
MCU load require separate measurement. To supply measured state currents,
set `mac.current_source` to `measured` and populate both energy and MAC
currents in mA. Avoid adding board overhead twice.

## Independent measurement checks

Download only `40-agents.json` from [TWR-CLOUD-Bern v6](https://zenodo.org/records/23434390)
for the optional comparison. Run the following with a local file.

```powershell
.\run.bat --bern .\40-agents.json --dwm-channel 5
.\run.bat --fit-materials .\paths.csv --dwm-channel 5
```

The first command evaluates iteration 1. It reads the up-to-ten ToFs in ns
per directed link, converts with 299702547 m/s, and computes ground truth
from 3D coordinates in cm. It uses the median per link. Alternating sorted
node IDs form disjoint calibration and evaluation groups. Cross-group links
are excluded. Empty links are counted separately. The median calibration
bias is evaluated on the other group only. The 24 dB direct-path simulation
is an idealized reference. The public module measurements provide neither
warehouse geometry nor a packet error denominator. The bias is never copied
into the warehouse scenario.

The second command accepts isolated reference and test path powers in dBm
at matched path length and antenna orientation. Use separate run IDs for
calibration and holdout. Each row identifies one isolated propagation effect.
Do not substitute aggregate RSSI from a multipath capture. Example schema
and illustrative values follow.

```csv
run,sample,split,board,channel,kind,material,reference_dbm,test_dbm,incidence_deg
A,1,calibration,DWM3001CDK,5,obstruction,worker,-50,-58,
B,1,holdout,DWM3001CDK,5,obstruction,worker,-50,-59,
A,2,calibration,DWM3001CDK,5,reflection,floor,-50,-68,30
B,2,holdout,DWM3001CDK,5,reflection,floor,-50,-69,30
```

Review the holdout MAE before merging corrections into a new channel-specific
scenario. `obstruction_db` replaces individual object losses and
`reflection_extra_db` adds nonnegative residual loss to the material model.
Angles are measured from the surface normal. The fitter leaves inputs untouched.

## Workstation deployment

Use the same worker source revision and dataset on both hosts. Check that
`MT_DATASETS` points to the same data on each host and that the workstation
has Isaac Sim 6.3.0. With library assets, identical asset fingerprints are
also required. The controller runs MATLAB and keeps the journal locally.
Use an existing private CA and separate server and client certificates with
the appropriate TLS usages. Keep each private key on its own host. Replace
the example addresses and paths below. Restrict TCP 5607 to the controller.

On the Isaac Sim workstation, run from the repository root.

```powershell
C:\isaacsim\python.bat -B src\physics_worker.py --engine isaac --listen 192.168.1.20 --port 5607 --ca C:\certs\ca.pem --cert C:\certs\worker.pem --key C:\certs\worker.key --client-name controller.local --sessions 3
```

On the controller, use the server DNS name in its certificate. The worker
checks the client's DNS subject alternative name against `--client-name`.

```powershell
$env:MT_CA = 'C:\certs\ca.pem'
$env:MT_CERT = 'C:\certs\controller.pem'
$env:MT_KEY = 'C:\certs\controller.key'
.\run.bat --warehouse scenarios/warehouse/dwm3001cdk.json --physics isaac --radio matlab --channel auto --receiver adaptive --remote worker.local --port 5607 --journal remote.sqlite --reconnect 2
```

Reserve one session per connection. If the worker process exits, restart
it before reissuing the original command with `--resume`. Check the full
journal with `--verify-journal` after the run. The performance summary covers
the current process session only, with wall times for physics, radio and
policy, commit, storage, and heartbeat latency. The 256-entry MATLAB packet
cache uses all serialized inputs and is reset when MATLAB restarts. Performance
does not enter the decision hash. Verification on localhost does not establish
performance over a physical LAN.

## Phases 27.1–27.5

The DWM scenario defaults to `radio_profile.equalizer = "hybrid"`. Set it to
`"mmse"` to reproduce the previous standalone decoder. The timing option
`--receiver adaptive` remains independent. Hybrid tries the peak decoder,
then preamble-trained MMSE, then RAKE on the same samples after a decoder
or CRC failure. It stops on successful reception, failed synchronization or
a CRC-valid packet for another link. Each attempt must pass CRC and address
validation. No extra frame is transmitted. Extra on-board processing time
and energy for decoding again are uncalibrated. Read `initial_status`,
`decoder_used` and `fallback` per leg. In `phy`, `rake_rescued` is a subset
of `rescued`. Compare packet errors on matched inputs before comparing
closed-loop exchange counts, since retries change later transmission times.

The original scripted A03 crossing is preserved for risk experiments.
Set `motion.crossing` to `"yield"` to reserve each crossing against the
planned forklift poses, loads, walls, waiting pallets and other workers.
The second stream starts two grid cells north of its scripted lane to clear
the turn pocket. Start times move in 0.25 s steps up to 60 s. A blocked
waiting position or exhausted search fails the plan. The planner samples
the crossing at 60 Hz and uses the same path for every policy. It assumes
known trajectories. Inspect `crossings` in the plan or summary and the
recorded proximity diagnostics outside the crossing interval.

Set `motion.parking` to `"inset"` to use row 58 for waiting and returning
trucks, keeping the first truck staged at the inbound lane. Vehicle centers
in row 60 move 0.5 m north to allow rear corner rotation. Dock and cargo
coordinates are unchanged. This changes route durations and RF geometry.
Use `"original"` (the default) for direct comparisons with earlier runs.

For a load experiment increase `fleet` and `people` up to 8 each. Set
`mac.parallel_limit` between 1 and 8 to bound concurrent exchanges per slot
(default 8). Excess requests may use a later slot in the window. A limit of
1 removes same-slot contention but can increase unserved demand. The
per-condition `service` summary includes zero-grant pairs. Jain's index is
null if the total is zero. Grant gaps include the initial and final silence.
The following identity counts attempts including retry demand.

```text
service.offered = initial pairs + generated + requeued
                = attempts + expired + rejected + pending_requests
```

MATLAB receives independent cache misses from one DS-TWR leg per call.
Responses and finals depend on earlier decoding. The per-session
`performance.packet_calls` counters distinguish engine calls, batches,
misses and reused inputs. A cold cache after recovery is expected.

Use `--verify-journal` to scan all committed steps, request identifiers,
range/age/risk projections, hashes and completed-run identifiers. Ordinary
resume checks the checkpoint and last 32 steps. The full audit can also
run on an interrupted journal. A check of recorded data does not establish
the physical accuracy of the simulator.

### Repeat the longer tests

Use the project's Python 3.12 environment and set `MT_TEST_DIR` to an
existing scratch directory. These tests create SQLite files in that directory.
The non-engine stress tests use linear physics and scripted radio inputs. They exercise a 16-case
MAC matrix and inject three SQLite transaction failures in two simulated
hours. MATLAB and Isaac Sim checks are enabled separately by `--engines`.

```powershell
$env:MT_STRESS = '1'
.\.venv\Scripts\python.exe -B tests/run_tests.py Hardening
Remove-Item Env:MT_STRESS
```
