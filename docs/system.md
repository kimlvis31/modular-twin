# Site execution and hardware

A02, A03 and A05 base schedules use a single installation per simulation condition.
Four forklifts with four anchor radios each and 50 worker tags give 66 independent
firmware states, four controllers and one site server. A list of 800 possible
anchor/tag pairs is an evaluation inventory. It does not create application instances
or cause transmissions.

## Run a short physical batch

From the project root with the engine environments and site data available:

```text
run.bat --warehouse scenarios/warehouse/a03_people.json --schedule a3_base --start-s 328 --seconds 1 --journal outputs/site.sqlite --rt-deterministic
```

Use a new journal path for each run. Append `--plan-only` to inspect the resolved
selection, application counts, inventory and port initialization without starting the physical or radio engines. Use `--system @site.json` for overrides (quote the whole
`"@site.json"` argument in PowerShell). An example configuration follows.

```json
{
  "modules": {"controller": "baseline", "server": "baseline"},
  "profiles": {"uwb": "dwm3001cdk", "controller": "generic_sbc", "network": "generic_ap", "server": "generic_server"},
  "interface": "uart",
  "connections": {"forklift1_a2": {"port": "J20", "index": 2, "connected": true}},
  "options": {"period_windows": 3, "controller_ns": 50000, "server_ns": 100000, "initialize_ports": true},
  "wifi": {"bps": 100000000, "latency_ns": 3000000, "jitter_ns": 100000, "loss": 0.01},
  "clocks": {"forklift1": {"ppm": 5, "offset_ns": 0}}
}
```

## Nine execution domains

Each key under `engines` names one provider for the entire condition. A connection
can select a physical port, never a different execution provider. The physical
provider follows the motion source. Installed provider choices are read from
`engines/<domain>/<provider>/metadata.json` and loaded via `engine.py`.
The hardware profiles in `hardware/<group>/<profile>/` describe the board or host.

| Key | Provider | Responsibility |
| --- | --- | --- |
| physical | recorded, linear, isaac_sim | Poses from saved motion or live stepping |
| propagation | sionna_rt | Paths evaluated for actual transmissions |
| transceiver | matlab | Waveform, reception and CRC |
| mcu | simple | Per-device state, interrupts, deadlines and local clock |
| wired | simple | UART, native USB or USB bridge transport |
| controller | simple | One event-driven application per vehicle |
| wireless | simple | Shared packet-level Wi-Fi transport |
| server | python | One site application |
| actuation | simple, isaac_sim | Vehicle command frames at the next motion boundary |

These are simulator interfaces. There is no CPU instruction emulation, vendor
binary firmware execution, USB protocol analyzer or Wi-Fi PHY simulation. Timing,
clock, energy, jitter, queue and loss parameters are modeling assumptions. The
access point position is metadata only. The physical and actuation providers use
the existing motion/worker protocol. Only braking is currently supported.

## Software and causality

- Select the firmware deployment with `--firmware ds_twr` or `--firmware beacon`.
  See [device programs](firmware.md). Protocol, frame contents and responses
  belong to the programs and their adapters.
- Controller and server programs live under `modules/controller/` and
  `modules/server/`. Each folder contains metadata, module and adapter files.
  Match their message formats. The default pair forwards decoded reports and
  publishes radial risk observations. The relay / monitor pair forwards device
  data and counts messages. It does not estimate positions. These are examples.
- A controller receives wired data only on successful completion. A server
  receives bytes only after Wi-Fi delivery. Modules receive local events and
  configuration. Trusted Python plugins run in process and are not sandboxed.
  Never load untrusted plugins.
- Set `period_windows` to a positive integer for periodic requests. Zero selects
  feedback from the baseline server after bootstrap. Use periodic grants with
  the receive-only monitor. Delayed or lost grants can miss the next boundary.
  The local brake threshold `local_brake_m` (metres) selects controller decisions.
  The server otherwise sends brake commands over Wi-Fi. Set `vehicle_commands`
  to false to suppress application of new commands. Recorded motion stays fixed.
- The clock is in integer simulation nanoseconds. The event queue orders ties by
  insertion sequence. Programs can send messages, set and cancel local timers,
  publish data and issue scoped commands. Handler costs use `mcu_ns`,
  `controller_ns` and `server_ns`. The actuation delay is `actuation_ns`.
  Applications can retain state through the adapter checkpoint API.
- Batch uses the full horizon only when the firmware, controller calendar and
  providers permit independent reservations. A shared USB queue or a feedback
  schedule limits work to confirmed windows. Within a DS-TWR reservation, each
  next transmission depends on earlier reception. CRC checks still run.
  Use `--require-horizon` to reject a fallback and `--serial` as a reference.
  Interactive evaluates commands at live physics boundaries.

## Link and recording semantics

The simulated board exposes `uart`, `J20` (USB CDC) and `J9` (USB to UART).
Use `--baud` for the UART rate. The wired provider accounts for framing, chunk
sizes, buffers, bridge delay, USB enumeration and a shared hub per controller.
The physical connection and the program opening the port are separate. A connection can set an `offline` list of [start, end) intervals in nanoseconds. A
disconnected or uninitialized port cannot deliver commands or reports.

Wi-Fi serializes packet bytes on one shared half-duplex medium. The simple
model supports latency, bounded additive jitter, seeded loss, MTU, queue
capacity and `offline` intervals in run-relative nanoseconds. It does not
add application retries. Server and controller processing time is separate.

The SQLite manifest keeps the resolved configuration and code fingerprints.
The step payload holds device, port, Wi-Fi, application and vehicle events.
The event index includes `serial_events`, `wifi_events`, `computer_events`,
`published_events`, `server_events` and `vehicle_commands`. A send record is
not proof of a read. Inspect the receiving dispatch and its timestamp.
A sensor batch reuses the recorded uplink deliveries. It cannot alter the
recorded radio or motion history. A resumed live run restores queued events,
link occupancy, application state, device memory and pending commands.

Legacy demos and older sensor recordings retain their original pipeline.
Use the system configuration instead of `--assign` for new site runs.

## Monitoring a run and recovering a journal

For a 60-second run from the start of A03 with time-parallel reservations, use a new output name for each experiment.

```text
run.bat --warehouse scenarios/warehouse/a03_people.json --schedule a3_base --start-s 0 --seconds 60 --rt-deterministic --require-horizon --rt-workers 2 --matlab-engines 4 --journal outputs/example.sqlite --audit-run --run-log outputs/example.jsonl --reserve-mib 2048
```

For feedback-driven Batch, replace the scheduling and engine flags with `--sensing adaptive --window-parallel --rt-workers 2 --matlab-engines 2`. For lockstep physics on a registered host, replace those flags with `--interactive --physics isaac --worker-target HOST --reconnect 1 --sensing fixed --actuation risk`. Omit the host and reconnect flags for local Isaac Sim. All modes schedule radio work on firmware events.

The optional JSONL file records transitions, errors and samples at roughly five-second intervals. Compare wall-clock `elapsed_s` with simulated `simulation_s`. In Fixed, `computed` counts completed radio windows, including work outside the contiguous committed prefix. Only `committed` windows have server checkpoints. The phase estimate requires three consecutive intervals with positive progress. It uses their recent minimum and maximum seconds per window and excludes later phases. Sampling includes the controller's resident bytes, system memory available, GPU-wide memory in MiB where supported, disk space and bytes occupied by SQLite, WAL and SHM. Separate engine processes and another host are outside controller RSS. Sample peaks can miss brief spikes. The storage projection uses recent growth in the current phase only.

- `--journal-limit-mib N` and `--reserve-mib N` are optional stop thresholds. They are checked at safe boundaries and can overshoot between checks. Account for outstanding writes and other processes.
- `--audit-run` validates the persisted windows, event index, path and decision hashes, and SQLite integrity before completion. The desktop simulation page uses this check. `--verify-journal FILE` can also inspect a committed prefix. A prefix alone does not certify completion.
- Resume with the original command plus `--resume` after resolving the interruption. Keep the same journal, source files, modules, engine versions and inputs. Use a fresh log path or omit `--run-log`. You can change storage thresholds. Preserve the SQLite side files while the recording is active or interrupted.
- A registered worker can reconnect on transport loss. Authentication, manifest mismatches and corrupt data require correction. A missing engine response is an execution failure, separate from a failed packet CRC. MATLAB startup has a 180-second deadline. The site packet and ray-tracing calls have 300-second deadlines. These limits use wall time.
