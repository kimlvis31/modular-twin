# DT Core v1

[Project](../README.md) · [Example graph](uwb.scenario.json) · [Worker envelope](worker-v1.schema.json)

The [launcher](../README.md#run) runs the single-pair profile with one physics worker. This document defines the v1 target. The current allocator has one slot per window. It counts exchanges beyond expiry as overruns. Only report delivery crosses windows. Worker restart requires a new episode. Multi-host validation, multi-device contention and checkpoint recovery remain outside this build.

## One window

```mermaid
flowchart LR
    subgraph PC["Controller PC"]
        Q["Committed inbox"] --> D["Decision graph"]
        D --> A["Allocator"]
        C["Coordinator"] -->|boundary| D
        A -->|grants| R["Radio service · MATLAB"]
        R -->|future reports| S["Staged outputs"]
        S -->|after commit| Q
        D --> E["Evaluation"]
    end
    subgraph Host["Local PC or workstation"]
        W["Physics worker · Isaac Sim"]
    end
    C -->|advance k| W
    W -->|poses| R
    W -->|truth| E
    W -->|result k| C
    C -->|commit k| S
```

The coordinator owns time, ordering, delivery queues and the commit log. Each instance owns its private state. The scenario owns wiring, the window rate and placement. Physics owns scene state. A sensor model consumes geometry. Evaluation is a sink. Neither worker import paths nor research module IDs belong in the scheduler.

### Clock

Use nonnegative signed 64-bit integer nanoseconds on the wire. Let `H = physics_hz` (integer 1 to 10⁹), `N = ticks_per_window` and `K = windows` (positive integers). Compute with wide intermediates and reject overflow.

```text
T(i) = (i * 1_000_000_000) // H
B(k) = T(k * N)
window k = [B(k), B(k+1))       0 <= k < K
engine tick at B(k) = base_tick + k * N
```

Reset and finish warm-up before recording `base_tick` and the initial state. Keep the engine paused between commands. Advance exactly N ticks of duration 1/H. Never sum rounded nanoseconds or derive ticks from elapsed host time. Integer boundaries alternate in width when needed. The sample uses 60 Hz, N=1 and K=120 for integration checks. Select experiment rates separately.

### Coordinator algorithm

1. **Open.** Resolve every binding, validate the graph, create fresh instances and accept all worker handshakes. Freeze the run manifest and initial values. Clock starts at zero.
2. **Deliver at t = B(k).** Snapshot committed events with `available_ns <= t`. Sort by `(available_ns, producer_id, port, sequence)`, using ASCII order and a monotonically increasing per-output sequence starting at zero. Deduplicate by `(run_id, producer_id, port, sequence)`. Equal IDs with different data fail the run. Stage consumption per subscriber. Late observations retain their measurement time. Never rewrite earlier decisions.
3. **Decide.** Call each decision node once in topological order. Same-boundary outputs are immediately visible along `now` edges. Model computation latency as a delayed edge if necessary. Freeze controls for this interval before advancing.
4. **Advance.** Call advance nodes in dependency order. Physics returns tick samples including the right endpoint. Radio events belong to the half-open interval by their own event times. Carry pending exchanges across windows. Process completions exactly at the right endpoint in the next interval. Queue only reports actually produced, with `measured_ns <= completed_ns <= available_ns`. Time of delivery to a decision node is the first eligible **subsequent** boundary.
5. **Observe and commit.** Stage evaluation records, consumed IDs and new events. Validate every required result. Send `commit` to all participating workers. Only after all `committed` replies, publish one record keyed by `(run_id,k)`, expose staged changes and advance to B(k+1). Never re-enter a node while waiting. On unrecoverable failure discard the incomplete run's pending work and destroy its instances.
6. **Close.** At B(K) stop without another decision. Log pending reports, in-flight exchanges and unexecuted requests as censored. Do not count them as successful measurements or packet losses. Close workers and release owned processes.

For a faster feedback loop reduce N before starting the run. A radio event can occur between ticks without triggering a mid-window call. Record host timings separately. They do not change simulated latency.

## Graph and adapter contract

In [the example](uwb.scenario.json) node IDs are instance names. Each node selects exactly one trusted `module` or registered `service`, an existing executor, a phase and zero or more input bindings. Node and port names match `[a-z][a-z0-9_]*`. A source is `node.port`. For modules read port schemas from `metadata.json`. Services declare input schemas and outputs in the graph and must match their registered signatures. Resolve the complete graph before importing selected code.

| Delivery | Source value at the consumer | Initial condition |
| --- | --- | --- |
| `now` | Current invocation's output, exactly once per window | Upstream node must run first |
| `inbox` | Ordered list of newly due committed items, flattened across batches | Empty list is valid |
| `latest` | Last due committed snapshot in delivery order, retained until replaced | Requires `initial[source]` |

Every declared input is required and has exactly one source. One output can feed many subscribers. No implicit conversions, optional ports, unknown fields, duplicate JSON keys or unversioned schema IDs. Schema IDs must match exactly. Use a dedicated adapter or a new version to change representation. Reject a missing initial value, duplicate instance, unknown executor or incompatible delivery shape. Validate output names, schema and allowed fields before routing.

Sort phases as `decide → advance → observe`. Reject backward `now` edges and cycles after removing delayed edges. Within each phase repeatedly select the lexicographically smallest ready node. No outgoing evaluation edges. Resolve access by registered schema and service permissions, never by a name supplied in a scenario alone. Deny geometry, hidden cause labels, future plans and evaluation outputs to decision nodes on **all** delivery modes. Only a trusted sensor service can turn private geometry into allowlisted observations. Restrict configuration and context accordingly. Bind only trusted Python code. These checks do not isolate malicious plug-ins.

### Python boundary

| Operation | Owner and rule |
| --- | --- |
| `discover()` | Read metadata only. Resolve module ID, exact version and code hashes for the manifest. |
| `spec.load()` | Once per instance per run. Creates `Module()` and `Adapter(module)`. Separate instances share no mutable globals. |
| `adapter.start(config, seed)` | Optional v1 hook called once. Supply only that instance's declared public config and seed. |
| `adapter.on_boundary(context)` | Optional v1 hook immediately before each call. Immutable fields are `run_id, instance_id, step_id, t0_ns, t1_ns`. No scene or global state handle. |
| `adapter.step(inputs) -> dict` | Required. A read-only mapping of local port names to typed values in, exactly the declared outputs out. The adapter translates algorithm-specific arguments. |
| `adapter.close()` | Optional v1 hook, called once in reverse creation order even on failure. Reset by creating a new run with fresh instances. |

Hooks other than `step` are optional. Existing adapters can keep their signatures. Serialize finite JSON values only. Use immutable snapshots or private copies. Treat missing inputs, exceptions, `NotImplementedError`, schema violations and invalid numbers as run failures. An empty observation list is valid. A missing output is a fault. Never silently substitute an algorithm.

## Worker protocol

Use the same [JSON envelope](worker-v1.schema.json) for local and remote workers. Inline calls follow the same state and ordering rules without serialization. Version 1 uses one session per worker with at most one outstanding step. The sample places physics in a separate process. The controller owns local children. A remote operator owns workstation processes. To move physics, replace the `sim` executor with `mode=remote, transport=mtls_tcp, service=physics` and resolve its endpoint from local deployment settings. Keep secrets out of scenarios. Require mutual TLS and peer identity matching off-host. Local TCP binds only to loopback. The coordinator supplies a single-use 32-byte random token through an inherited private pipe. The child connects back and returns the token before framed traffic. Reject mismatches and never log the token.

Each frame is a four-byte unsigned big-endian body length followed by exactly that many UTF-8 bytes of a JSON object. Limit 1 to 16,777,216 bytes. Read across partial receives. Reject invalid lengths before allocation, truncated frames, malformed UTF-8, unknown operations or versions, and non-integer time tokens. No binary samples or assets in v1. Pre-stage scenes on the worker. The transport envelope validates shape. The coordinator must also validate session identity, interval arithmetic, operation ordering and each registered payload.

| Request → reply | Payload and invariant |
| --- | --- |
| `open → ready` | The run manifest pins scenario and code hashes, module versions, scene and mounts, seeds, engine versions, frame, units and clock. Send the worker's subset plus manifest ID. The opening payload includes a top-level `worker_signature` covering the shared and worker implementation. Use matching release packages or the same checkout on both hosts. The worker verifies local artifacts and settings before echoing the ID and returning its base tick. Control frames use null step and times. |
| `advance → result` | Exact run, worker, step k, B(k), B(k+1) and registered request/reply schema IDs. For physics, `physics.advance.v1` carries `ticks=N` plus a `commands` array (empty for scene-driven motion). `physics.result.v1` returns `end_tick` and `poses` matching the pose stream. Require `end_tick = base_tick + (k+1)*N`. |
| `commit → committed` | Same step and interval, empty payload. Worker retains a committed high-water mark. A duplicate commit returns its previous acknowledgement. |
| `close → closed` | Empty payload and null step and times. Release the session after the last commit or on abort. An abort never rolls physics back in place. |
| `error` | Echo the offending identifiers when parseable. Include a short code and sanitized detail. Fatal codes include `BAD_CONFIG`, `STEP_CONFLICT`, `STATE_LOST` and `ENGINE_FAILED`. Close malformed streams. |

Example first exchange with two stationary bodies and base tick 3. Each block is a separate frame. These values illustrate the protocol.

```json
{
  "protocol": "mt.worker.v1", "run_id": "run31", "worker_id": "sim",
  "op": "advance", "step_id": 0, "t0_ns": 0, "t1_ns": 16666666,
  "schema_id": "physics.advance.v1", "payload": {"ticks": 1, "commands": []}
}
```

```json
{
  "protocol": "mt.worker.v1", "run_id": "run31", "worker_id": "sim",
  "op": "result", "step_id": 0, "t0_ns": 0, "t1_ns": 16666666,
  "schema_id": "physics.result.v1",
  "payload": {
    "end_tick": 4,
    "poses": [
      {"tick":0, "time_ns":0, "body_id":"forklift", "p_m":[0,0,0], "q_wxyz":[1,0,0,0]},
      {"tick":0, "time_ns":0, "body_id":"worker", "p_m":[3,0,0], "q_wxyz":[1,0,0,0]},
      {"tick":1, "time_ns":16666666, "body_id":"forklift", "p_m":[0,0,0], "q_wxyz":[1,0,0,0]},
      {"tick":1, "time_ns":16666666, "body_id":"worker", "p_m":[3,0,0], "q_wxyz":[1,0,0,0]}
    ]
  }
}
```

```json
{
  "protocol": "mt.worker.v1", "run_id": "run31", "worker_id": "sim",
  "op": "commit", "step_id": 0, "t0_ns": 0, "t1_ns": 16666666,
  "schema_id": "mt.empty.v1", "payload": {}
}
```

```json
{
  "protocol": "mt.worker.v1", "run_id": "run31", "worker_id": "sim",
  "op": "committed", "step_id": 0, "t0_ns": 0, "t1_ns": 16666666,
  "schema_id": "mt.empty.v1", "payload": {}
}
```

### Failure and replay

- Worker states are idle, executing k, prepared k and committed through k. Accept only the next sequential step starting at zero. Keep the exact request bytes and result through commit. An identical retry while executing joins the pending operation. When prepared, replay the cached result. The same key with changed bytes is a conflict. Never execute a committed step again.
- The coordinator records one result per worker and step. Ignore identical duplicates and stale replies from completed steps with a diagnostic. Fail on conflicting duplicates, future steps, wrong identities or interval mismatches. A timeout pauses the barrier. Retry the same serialized request on the same live session using a finite wall-time budget in deployment settings. Do not rerun decision nodes or re-consume queues.
- On disconnect, exhausted retries, worker restart or partial commit with lost session state, terminate the run as incomplete. Restart from the same initial manifest and seeds with a new run ID. Do not combine traces across attempts. V1 has no distributed checkpoint recovery.
- Each committed record links run, step, interval, input and output IDs, producer, schema, delivery time, request and grant IDs, worker ticks and decision status. Store retries and host latency separately. Derive random streams from stable scenario seed and instance identities, never from arrival order, wall time or run ID. Pin the derivation and implementation in the manifest.

## UWB profile

This example uses the existing three manifests. The profile owns the following ports and units. The engine only sees typed routes. The [baseline description](../README.md#modules) covers the current implementations. TWR timing is synthetic. Contention, calibration and tag energy remain open.

| Stream | Value per call | Access and meaning |
| --- | --- | --- |
| `world.poses.v1` | List of `tick, time_ns, body_id, p_m[3], q_wxyz[4]` records | Physics → sensor and evaluation. Relative tick i uses T(i). Right-handed map, +Z up, metres, unit quaternion mapping body to map. Resolve each mount by ID from the scene. |
| `uwb.grants.v1` | List of `grant_id, request_id, pair, effective_ns, start_ns, expires_ns` | Allocator → radio and evaluation. Pair is ordered initiator and responder radio IDs. Require effective ≤ start < expiry. A grant is not proof of delivery. |
| `uwb.observations.v1` | List of `obs_id, exchange_id, pair, measured_ns, completed_ns, available_ns, status, range_m` | Observable reports only. `ok` requires a finite nonnegative range. Reported `timeout` uses null range. A silent loss produces no report. Keep hidden causes private. |
| `uwb.resources.v1` | Snapshot `as_of_ns, remaining_slots` | Known free capacity for the next eligible booking window. Nonnegative integer. Publish at the next boundary. No true battery state. |
| `tracking.states.v1` | List of `estimate_id, object_id, basis_ns, produced_ns, frame_id, valid, p_m, v_mps` | Use three-component vectors or nulls for invalid states. A relative frame must have its own ID. No implied map position from a single range. |
| `safety.pair_risks.v1` | List of `risk_id, body_pair, estimate_ids, evaluated_ns, valid_until_ns, level` | Ordered body IDs. Levels are `unknown, low, medium, high`. No valid estimate means unknown. The example leaves risk thresholds open. |
| `uwb.sensing_requests.v1` | List of `request_id, pair, issued_ns, earliest_ns, deadline_ns, priority` | Policy → allocator. Higher integer priority first, then earliest deadline then ASCII request ID. Record rejected and expired requests separately. |

IDs are nonempty strings unique within their record type and run. All times are simulation ns. Instant decisions use `produced_ns = evaluated_ns = issued_ns = B(k)`. Never expose records dated after that boundary to a decision. Attach a provenance link from each exchange to its grant and from each estimate to its consumed observations in the trace. Use the latest pose sample no later than the event for the initial profile. Device position is body position plus rotated mount offset. Coalesce a repeated endpoint by body ID and tick. Reject conflicting samples. Record the sample age. Do not interpolate from a future tick in v1.

The two sample radio IDs resolve to public device bindings. The physics service resolves private mount geometry at open. The allocator starts with `initial["allocate.grants"]` and emits only grants starting in the current interval. Pending requests persist. Requests issued in k are eligible no earlier than B(k+1) in this profile. At each boundary, use the first admissible slot at or after both the effective time and earliest time, strictly before the deadline. Cap expiry at the deadline. Admit at most one reservation per configured slot. The example has one slot per window, opening 4,000,000 ns after its left boundary and expiring 14,000,000 ns after it. Skip the slot if the opening is too early or the closing time exceeds the window. Retain an unserved request until its deadline. Bootstrap consumes the first slot. The initial reported capacity of one refers to the next bookable window. The slot plan and actual exchange success are separate records. The example assumes ideal grant delivery for interface checks only.

### Trace by hand

| Boundary or event (ns) | Expected consequence |
| --- | --- |
| 0 | Initial inbox empty. Unknown estimates and risks are legal. Bootstrap g0 already exists. Worker begins at its recorded base tick. |
| 4,000,000 | g0 initiates an exchange. Suppose its measurement reference is 7,000,000 and computation completes at 12,000,000. |
| 16,666,666 | Step 0 commits after all acknowledgements. A report available exactly here enters decision 1. If available at 16,666,667 it stays queued instead. |
| 33,333,333 | Decision 2 can see the delayed report. A request issued by decision 1 can first take effect here. A decision 2 request must wait until 50,000,000. |
| 2,000,000,000 | After 120 commits the relative tick is 120. For base tick 3, the raw tick is 123. A duplicate of any step must leave that count unchanged. |

### Phase 2 acceptance

Start with a deterministic simulated worker and a trivial decision graph independent of the three research modules. Compare exact step IDs, boundary times, delivery order, invocation counts and staged records. Include a graph with a zero-delay cycle, an unauthorized truth binding, an absent required input, a mismatched schema, both report times above, duplicate advance and commit, a delayed reply and a lost session. Fail before importing algorithms on invalid wiring. Reject a second state advance or delivery. Check that replacing the local executor changes no simulated times. Physics tolerances, radio accuracy and real workstation behavior require separate evidence.
