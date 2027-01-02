# Research experiments

Choose **Simulate → Experiments**. Create or open a local `.study`, preview [the sample plan](study.json), then run it. Interactive conditions use the existing Isaac Sim target selector. Only one condition runs at a time. Cancel keeps committed controller windows. Select the same plan and study again to resume. Keep the adjacent `.runs` directory, its run journals and the plan together. Do not edit active inputs. A plan can select installed, trusted programs only. Review local plug-ins before use.

**Evaluate recording** reads one completed site SQLite file with the four thresholds above the comparison table. Plans have their own thresholds. Click a run for its event list and metrics. Use **Set reference**, select a candidate, then **Compare with reference**. Select an event for linked evidence, then **Replay event** to inspect the worker, truck and source time. **Replay → Events** opens existing studies without running simulations. Missing or modified source files block navigation. A silent pair may have no radio evidence. Selecting the first available antenna for the pair is a navigation aid.

## Commands

From the repository root on Windows, with base schedules under outputs and the RT environment installed, use the following commands. Replace `run.bat` with `./run.sh` on Unix.

```bat
run.bat --study plan docs/study.json outputs/example.study
run.bat --study run docs/study.json outputs/example.study
run.bat --study evaluate outputs/run.sqlite outputs/example.study --enter-m 3 --exit-m 3.5 --lead-ms 1000
run.bat --study summary outputs/example.study
run.bat --study compare outputs/example.study REFERENCE_ID CANDIDATE_ID
run.bat --study event outputs/example.study ANALYSIS_ID 1
run.bat --study export outputs/example.study outputs/example.report
```

Use full analysis IDs or full profile IDs for compare. Use `--condition 31/fixed` to select a source condition. Provide `--worker-target ALIAS` to plan and run for an enrolled remote Interactive worker. Input files resolve relative to the plan. Export requires a new directory. CSV uses empty cells for missing values. SQLite and Parquet retain nulls. The export includes source locations and manifests, so review them before sharing. The original journal is required for full radio paths and raw recorded sensor payloads.

## Specification

The Cartesian product of top-level sweep arrays replaces fields of base, including whole nested objects. Limit 512 distinct combinations. Preview checks configuration, installed package and runtime paths, worker counts, free storage and duration. License availability, GPU capacity and network access are tested only at execution. Configure simulation seed and solver seed (`rt.seed`) separately. To sweep site motion use `site` values a2_base, a3_base and a5_base. Use a site, seed and duration in seconds for batch and interactive.

- `batch` uses the full schedule segment. Choose fixed or adaptive sensing. Fixed uses the controller's normal horizon checks. Adaptive preserves feedback dependencies. Firmware, transmission timing, wired and Wi-Fi changes require new radio work.
- `physical` replaces site with input pointing to an exported physical recording. Radio events are recomputed.
- `interactive` reruns motion. Set `actuation` to observe or risk. Compare matched seeds with the same initial scene. A changed pose hash indicates a different trajectory. Interpret post-intervention totals at run level. Do not assume event correspondence after divergence.
- `sensors` accepts only mode, input, optional condition and compatible server. For instance use `{"mode":"sensors","input":"../outputs/run.sqlite","server":"baseline"}`. The original successful server-bound Wi-Fi deliveries feed the new server. Recorded traffic, dispatch history, power and vehicle motion are historical context. This route cannot predict how different transmissions or braking would change the world.

See [system configuration](system.md) and [Batch](batch.md). System, firmware, anchor_firmware, tag_firmware, baud, dwm_channel, frequency_model, subbands, receiver, rt switches, fidelity, cargo_material and the controller scheduler parameters are passed through the controller's validators. Use lowercase field names. The queue key includes selected target, plan condition, source fingerprint, interpreter, source revision and declared RT environment. Evaluation thresholds can change without rerunning the simulation. A changed source or code produces a distinct job. Runtime and tool versions are in the run manifest. Check the installed runtime again after external upgrades.

## Reading results

All thresholds in the example are test parameters. They are independent of the server policy. All study timestamps use integer nanoseconds from run start. Add origin_s for the schedule clock. The postprocessor runs after the journal is complete, with no truth channel into the applications.

- Each truck–worker pair has one distance history. Four anchors per truck give 800 antenna links and 200 body pairs at the three baseline sites. The separate RT interpreter uses authored USD convex parts, carried loads and walking poses. The planar 4 m pruning allowance is specific to these assets. The existing 60 Hz sample grid includes midpoints and additional eighths near contact. The recorded resolution bounds sampling granularity. It cannot exclude inter-sample contacts.
- Enter at or below enter_m and exit above exit_m. Intervals are half-open. A sampled contact survives the minimum duration filter. Events touching either recording edge are censored and excluded from recall. A contact is a sampled overlap or zero gap. The minimum gap metric covers retained episodes only.
- Merge fresh anchor decisions by high, then low, then unknown. Match each high interval once, in order, by overlap with the lead window or event. Signed lead is onset minus alarm start. Late detections count in recall and are excluded from on-time recall. Eligible events split into detected (including late), missed with known decisions, and unknown without a decision. Undetected includes both missed and unknown. Unmatched alarms are normalized by non-event pair hours. No eligible events means undefined recall.
- Availability counts fresh link decisions with ranges over all link windows. Gaps include both boundaries. Age includes stale estimates with recorded ages. Delivery and ranging use the exchange identifier and measurement epoch. Decision error compares with antenna distance at the decision window start. Map position metrics require valid map coordinates. Radial estimates do not qualify. Missing samples yield null errors. Position coverage uses all actor windows. RX success uses receive opportunities. The CRC failure denominator includes checked packets only.
- Timeline entries use run-local event, exchange, transmission and parent identifiers where available. Open the source window for each full event. Opaque application frames can have missing links. No nearest-time association is inferred. Energy is modeled radio device consumption. Dispatch budgets are simulated times. Brake application, route stop, movement and completion are separate. No field calibration is implied.
- Attempts record wall time including evaluation. Costs include available simulator log times, controller resident bytes, peak journal bytes and sampled whole-machine GPU memory in MiB. A resumed run's execution_s describes the final session. Use attempt records for total cost.
- Compare candidate minus reference within matched site, motion input, interval, evaluation version, rules and seed. Summaries use one run per profile and seed. Variance requires two seeds. Only use `--independent-seeds` for independently repeated experiments. At five or more valid seeds the option reports exploratory percentile intervals from 2,000 deterministic bootstrap draws. Packets and repeated copies are never independent replicates.
