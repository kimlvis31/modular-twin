# Source layout

Keep one checkout. The controller coordinates the experiment and the worker
advances a physical scene. Both use the same protocol on loopback and mTLS.
The controller does not import the worker implementation.

| Directory under `src/` | Responsibility |
| --- | --- |
| `common/` | Framing, RPC, coordinate conventions, engine versions and worker compatibility |
| `core/` | Module discovery, dependency ordering, scheduler and integer-time engine |
| `controller/` | Connection lifecycle, session checks, warehouse experiment orchestration |
| `worker/` | Process service, linear and Isaac backends, USD stage and camera |
| `environments/warehouse/` | Dataset readers, reservations, motion, scene geometry and warehouse replay data |
| `radio/` | UWB profile, propagation, device parameters, calibration and MATLAB backend |
| `radio/matlab/` | MATLAB functions used by the backend |
| `network/` | Pair pipeline, shared medium, MAC rules, DS-TWR packet timing and energy |
| `evaluation/` | Ground-truth evaluation and matched receiver benchmarks |
| `storage/` | Recovery journal and exports |
| `viewer/` | Desktop playback, camera requests and replay formats |

## Entry points

- `setup/setup_certs.bat` and `setup/setup_certs.sh` run the same certificate manager.

- `src/main.py` is the controller CLI used by `run.bat` and `run.sh`.
- `src/physics_worker.py` keeps the standalone worker invocation stable.
- `modules/<id>/` still holds the manifest, adapter and implementation.
- `scenarios/` contains experiment settings. Keep vendor installations,
  external input data and generated runs outside the release archives.

## Dependency rules

The generic engine depends on the standard library and `common`. Typed UWB
ports and policy timing belong to the network pipeline. Shared scene code
uses neither the MATLAB engine nor the Isaac SDK. A controller-only archive
uses the worker hash recorded at build time. The remote worker computes its
own hash before opening the scene. The controller and worker must agree on
the source contract, engine version and scene inputs.

The following imports replace the previous internal modules.

| Previous | Current |
| --- | --- |
| `twin_core`, `module_registry` | `core.engine`, `core.registry` |
| `twin_wire` | `common.protocol` |
| `physics.connection`, `physics.Physics` | `controller.connection.connection`, `controller.session.Physics` |
| `physics_worker.Motion`, `physics_worker.FRAME` | `worker.physics.Motion`, `common.contracts.FRAME` |
| `warehouse.study`, `warehouse.graph` | `controller.experiment`, `network.pipeline` |
| `warehouse.mac.Ledger`, `warehouse.medium` | `network.energy.Ledger`, `network.medium` |
| `warehouse.journal`, `warehouse.metrics` | `storage.journal`, `evaluation.metrics` |
| `uwb_profile`, `ranging` | `radio.profile`, `radio.ranging` |
| `warehouse.stage`, `warehouse.camera` | `worker.stage`, `worker.camera` |

See [deployment](deployment.md) for role selection, SDK requirements and
release commands. The distribution tests build twice, compare archive bytes,
check permitted imports and start the entry points from extracted archives.
The linear TLS check requires OpenSSL. Engine integration tests use the
existing `tests/run_tests.py --engines` command with local SDK installations.
