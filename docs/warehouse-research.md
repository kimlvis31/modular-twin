# Warehouse packet experiments

The [beta scenario](../scenarios/warehouse/beta.json) runs P1–P3 baselines on
shared 60 Hz trajectories. For the exact commands, see [running and inspecting
the experiment](warehouse-beta.md#run-and-inspect). Start a new journal when
changing code, assets, runtime or configuration. The journal format and hash
construction changed after Phase 24.

## Geometry and time (24.1–24.2)

Each decision reads completed observations at the start of the window. The
evaluator samples the same boundary for every pair, including those without
requests. Only the evaluator has access to truth. Antenna mounts transform from
body to map coordinates. Radio and replay share the grid, screens, lift offset
and cargo ownership timeline. RF uses oriented bounding boxes and explicit
reflectors. The supplied library meshes remain visual assets. The clearance
diagnostic uses conservative vehicle envelopes.

The first transmission can start 1 ms into the window. For each of Poll,
Response and Final, the transmitter position is interpolated at transmission
and the receiver at geometric arrival. Yaw follows the shortest arc. The
obstacles are sampled at transmission. Each packet records run time in
`tx_ns`, scene time in `scene_ns`, and predicted arrival in `arrival_ns`.
A successful packet also records the receiver timestamp in `rx_ns`. Timestamp
noise and excess path delay affect the next reply. The range epoch is the
Poll transmission. Final reception plus the last frame duration yields
completion. Delivery adds the configured delay and waits for a decision
boundary. A completed reading can still be pending when a run ends.

## Receiver and medium (24.3–24.5)

With `radio_profile`, MATLAB generates a 32-byte HPRF PSDU containing 240
synthetic payload bits and a 16-bit CRC with polynomial x^16+x^12+x^5+1.
The reference used for acquisition contains just SYNC and SFD. The normalized
peak must reach `sync_min`. The receiver uses the strongest path for decoding
and the selected estimator for ToF. A decoder failure or a failed CRC stops
the exchange. Only three successful frames within the deadline produce a
report. This is a simulation packet format with synthetic timestamps and
payloads. It does not implement a complete interoperable MAC.

| Setting | Interpretation |
| --- | --- |
| `attempt_budget` | Common maximum attempts per decision, including retries. Omit for the physical maximum of slots times the smaller population. Actual use depends on demand. |
| `snr_source=mac` | Link budget minus the configured noise power. The profile SNR is inactive. |
| `snr_source=profile` | Profile SNR minus the scene loss. Cochannel interference is still applied. |
| `--channel auto` | Use the actual obstruction set. In ray mode the direct component is attenuated for each obstruction. |
| `--channel los/nlos` | Force the statistical channel type or enable/suppress the direct ray. Obstruction logs and configured dropout stay physical. |

The scheduler adds a point of priority per denied window and breaks ties by
last service time, deadline, retry, pair and request ID. Devices cannot
participate in simultaneous exchanges. Other pairs can transmit together.
A retry consumes an attempt and requires an available device before expiry.
The built-in adaptive requester ranks high risk above unknown and low risk.
For a budget sweep hold the trajectories, seeds and slot count fixed and
change only the budget. Report both consumption and the ceiling.

The link, scene time, seed and stream select reproducible channel, payload,
dropout, noise and jitter draws. Different policies share these inputs at
matching transmissions. The coherence interval determines the statistical
channel seed. The desired signal and concurrent senders use the same
obstruction and reflection calculations. Interference is a power approximation
weighted by packet overlap within each leg. The statistical channel and
single-bounce ray model are alternatives. Neither is fitted to the site.

## Reading results (24.6–24.7)

Read `runs[condition].evaluation` alongside the attempted, successful,
delivered and pending counts. The top-level range MAE and RMSE cover
successful exchanges only. Failure counts include the reason and per-leg
records include the failed stage.

| Field | Population |
| --- | --- |
| `availability`, `max_outage_ns` | Fraction of pair boundaries with a fresh range and longest continuous unavailable interval on any pair, including leading and trailing gaps. |
| `age_coverage`, `mean_aoi_ns`, `p95_aoi_ms` | Fraction with a known age and statistics over those ages, including stale reports. P95 is the nearest-rank histogram upper edge. Width is 1 ms through 1024 ms and doubles per octave thereafter. |
| `radial_rmse_m`, `tracking_coverage` | P1 valid radial estimates against the current antenna separation, and the fraction with such estimates. |
| `episodes`, `missed`, `miss_rate` | Consecutive below-threshold samples per pair form one episode. Detection requires a high decision during that episode. An episode open at the last sample is counted. |
| `mean_lead_ns`, `late` | Onset minus start of the first overlapping alarm, averaged over detected episodes. Negative means late. |
| `false_alarm_rate`, `unknown_rate` | High decisions on safe samples divided by safe samples, and unknown decisions divided by all samples. |
| `mj_per_success`, `mj_per_hour` | Total simulated device energy divided by successes and extrapolated by simulated duration. Undefined ratios are null. |

The ledger integrates current times voltage for each device. A failed
exchange charges transmitted frames, intervening idle time, timeout at
the last sender, processing and sleep. Reservations include the next wake
interval. HPRF frame duration is 131283 ns from the generated samples.
The legacy geometry path uses `energy.frame_us`. Radio currents, packet
thresholds and risk bands require independent measurement before use in a
field performance claim.

## Storage and audit (24.8–24.9)

The journal transaction includes the adapter state, request IDs, fairness
state, metric accumulators and two SHA-256 chains. Each chain starts with
32 zero bytes and hashes the previous digest followed by the canonical JSON
of the interval's poses or results. Resume validates the checkpoint, last
step index and up to 32 most recent payloads. Use the full audit for older
segments. It scans every step, checks the request index and recomputes the
chains. Without a journal the duplicate check is limited to active request
deadlines. Use a journal for run-wide ID uniqueness.

```bat
.\run.bat --verify-journal trial.sqlite
```

The manifest records Python, operating system, package versions, engine
version, MATLAB and Communications Toolbox versions when used, source
fingerprints, the scene and the selected modules. Matching these values
does not establish cross-host numerical equivalence.
