# Interactive simulation

For A02, A03 and A05 base runs see [site execution and hardware](system.md) for controller and server programs, engine selection, port routing and scheduling constraints.

Open **Simulate**, select Interactive and a local A02, A03 or A05 base schedule. Choose a single sensing policy, [firmware deployment](firmware.md), frequency model, actuation and Isaac Sim target. Use a short interval for the first run. A local CLI example follows.

```powershell
.\run.bat --warehouse scenarios/warehouse/a03_people.json --schedule a3_base --interactive --physics isaac --sensing fixed --firmware ds_twr --actuation risk --start-s 399 --seconds 2 --journal outputs/interactive.sqlite
```

Use a new output path for each run. Add `--worker-target kbeeshome` for an installed worker with the same source signature, a trusted SSH alias and matching certificates. SSH starts one worker. The controller connects directly to its temporary TCP port using mutual TLS. MATLAB, Sionna RT and the journal stay on the controller. The local CLI also supports `--physics linear` for a kinematic reference without Isaac Sim.

The [Sionna RT path options](batch.md#sionna-rt-path-options) apply at each transmission using the executed poses.

## Concurrent radio

Enable **Parallel radio within each physics window** in Simulate or add `--concurrent-radio --rt-workers 2 --matlab-engines 4 --matlab-batch-size 1` to the command above. The default CLI path stays sequential. In the viewer, Automatic MATLAB batch size uses one ready operation in Interactive and Adaptive runs, and two in fixed Batch runs. The controller checks the selected hardware engines for session independence. It runs disjoint device reservations concurrently, waits for any shared device, and returns results in reservation order. It waits for the current pose before dispatch and for all results before control. Each PHY call uses the recorded transmission time and the live pose at that time.

The setting uses CPU MATLAB sessions and Sionna RT on the controller. It does not enable a Batch scheduler, precompute future poses or start more Isaac Sim workers. Resume from the viewer restores the recorded radio settings. When resuming from the CLI, repeat the original settings.

## Timing and interpretation

- The run starts on the base route at the selected time. The worker advances at 60 Hz. A command covers one control window and carries the vehicle, sequence and effective time. Each result acknowledges the command. The controller waits for motion, radio and decision results before advancing. Simulated time can run slower than wall time.
- `risk` requests braking at the next boundary for a current high risk valid through that boundary. Otherwise it releases the request. Missing observations do not guarantee a stop. `observe` logs the same signals without commanding braking. Each policy needs its own run when motion can change.
- Route speed scales down or up over 30 ticks from full speed to zero or back. Each truck keeps its own route clock. A dependent pickup waits for storage. A 2.4 m center clearance rule can hold approaching trucks with different progress. People follow their schedules. The Isaac Sim worker evaluates the shared replay gait at each physics tick. Sionna RT interpolates the same shoulder and hip rotations at each transmission time, including between ticks. The chest tag stays fixed on the torso. Mounts and cargo follow executed poses at radio event times.
- This is kinematic route control. The model does not simulate tire forces or guarantee collision avoidance. The contact metric uses a planar truck envelope and worker disc. Brake episodes measure travel while braking until the route clock stops or the command ends. A null stop time means the stop was never observed.
- Ground truth is reserved for evaluation. Radio outcomes from earlier simplified meshes must be re-evaluated with the shared USD geometry.

## Recordings

Open the SQLite journal in Replay to inspect committed windows. To continue a partial Isaac Sim recording created by the viewer, choose the Isaac Sim target, then select **Simulate → Resume Interactive** and the original local SQLite file. The viewer uses the recorded modules and radio settings. It makes one automatic reconnection attempt for a registered remote worker. For a custom configuration, repeat the original CLI command with `--resume`. Use `--reconnect N` to request up to N retries on a lost connection.

Each accepted window persists route clocks, ramp speeds, holds, pending commands, brake episodes, radio queues and module state in the same transaction as the samples. A new worker reconstructs the kinematic scene at the last committed boundary. Work after that boundary is repeated. This covers the current kinematic model only. It does not serialize a general PhysX solver. A change of host can introduce roundoff in rotation quaternions. Only the restored boundary allows a component difference of up to 1e-14. Recorded positions and tick numbers must match exactly.

Use the original controller, code, settings, assets and compatible worker. Completed runs and earlier Interactive recordings without checkpoints cannot be resumed. Time parallelism and path reuse remain disabled during live actuation. Use [Batch](batch.md) with physical input to recompute radio events on executed motion or sensor input to re-evaluate recorded observations. Neither operation issues new vehicle commands.
