# Firmware and radio events

For A02, A03 and A05 base runs see [site execution and hardware](system.md) for controller and server programs, engine selection, port routing and scheduling constraints.

A02, A03 and A05 base simulations share the same device engine in Batch and Interactive. Choose **Firmware** in Simulate. Anchor and tag selectors can override the deployment separately. Select compatible endpoints. The selection, configuration and hashes of the installed Python sources and metadata go into the run manifest.

| Deployment | Device behavior | Input at the server |
|---|---|---|
| ds_twr (default) | A wired anchor polls a listening tag. The tag replies, receives a final message with anchor timestamps, computes the range and returns it over the air. An unsuccessful reception ends the attempt. | A decoded anchor report containing a tag address and distance |
| beacon | One tag broadcasts its sequence number. Each listening anchor receives independently. | Tag address, sequence number and local arrival ticks. No synthesized range |

Neither example requests retransmissions. A device program can use a timer, an RX timeout or a receive error to schedule another TX inside its reservation. No application retry or ranging formula is built into the site radio engine. Legacy synthetic demo scenarios have a separate compatibility scheduler.

## Add a program

Create a trusted local package under `modules/firmware/<name>/`. Use the examples as executable references. Each package contains three files.

- `metadata.json` declares API version 1 or 2, display name and supported device roles. At most one deployment should declare itself the default.
- `adapter.py` provides Adapter. The server calls plan with a control interval, device addresses, eligible requests and options. Return chronological reservations and remove accepted requests from the supplied list. Each reservation identifies participating radios and may carry UART command bytes for wired anchors. Tag wake calendars are provisioned in advance. The reference program rotates the listening tag and chooses among eligible anchors by priority, prior service and slot. A host can implement initial_requests for startup. Adapter.read decodes completed serial transfers. Persistent host state belongs in self.state.
- `module.py` provides Module.handle(state,event). Each endpoint receives a separate JSON-compatible state dictionary. Events include local clock ticks, ready configuration, timer tokens, TX completion, RX timeout, RX error or CRC-validated RX bytes and a local timestamp. Return operations in submission order. Use at for an absolute local tick or after_ns for a relative delay. Commands include tx, rx, timer, cancel, idle, sleep, off, wake and serial. Finish in sleep or off. Keep all persistent data in the state dictionary for resume.

Simultaneous or overlapping transmissions must share a reservation and event queue. Include every possible listener. Disjoint reservations can execute concurrently only when they use independent devices. An operation outside its reservation fails the run. The device layer models local drift, startup, radio occupancy, packet airtime and RX interrupts. It uses integer ns for scheduling and 64 local ticks per nominal ns for timestamp resolution. This is a Python functional interface with a fixed 30-byte payload and 16-bit CRC. It does not execute board binaries or reproduce a calibrated oscillator, antenna or driver.

## Fixed schedules

API 2 deployments may declare scheduling.fixed and scheduling.independent_sessions. The conditional_transmissions flag distinguishes fully scheduled broadcasts from sessions that need receiver callbacks. A deployment with mixed endpoints or without these guarantees stays on the window scheduler in automatic mode.

The request-producing adapter supplies fixed_plan with a common period in windows, a request ID template, a priority and a lifetime in nanoseconds. The firmware host implements build_schedule for each reservation window and dependencies for the initial per-device state of each reservation. Use the same admission rules as plan. The independent downlink queue can carry commands across windows. No generated command can depend on an earlier uplink or an undisclosed device state.

DS-TWR resets its endpoints on ready. Beacon carries the sender sequence forward in the calendar. During ordered replay, each required state field and each reservation must match the chronological execution. Programs must keep mutable endpoint state in the supplied dictionary. Do not opt into this contract if firmware can change future slots after receiving a frame, if device activity can cross reservation boundaries or if a future UART command depends on received bytes. Use the window scheduler in those cases.

## Data boundaries

Sionna RT evaluates paths at the actual transmission time. MATLAB generates the waveform from the firmware bytes, combines paths, overlapping signals and noise, attempts synchronization and decoding, and checks the CRC. No signal and failed synchronization can prevent a CRC check. A successful CRC permits delivery of the decoded bytes even when the receiving program subsequently rejects the address or sequence.

Only anchors can report to the server. Each host has independent full-duplex serial queues. The default 1 Mbaud model charges ten bits per byte, supports fragmentation and rejects buffer overflow. Configure baud with `--baud`. The host receives a packet after its last byte. At the next decision boundary a server adapter may implement `on_serial_frames(now_ns,frames)` to consume the completed frames from all wired hosts. The existing observation port receives validated ranges with the configured additional delivery delay. Channel paths, true positions and transmitted reference bits remain outside both interfaces.

## SQLite

The steps table holds complete compressed window data. The radio_events index identifies the window, condition, event ID, parent, time, device, kind, status and checksum. Views expose tx_events, rx_events, propagation_paths, device_states, energy_events, firmware_events, serial_events and server_events. A path row represents one TX to receiver link, including missing signals. The actual rays are stored in the corresponding step. Count transmissions with tx_events and per-listener outcomes with propagation_paths. Use `--verify-journal` for a full scan.

Each transaction includes endpoint state, host state, outstanding serial transfers, pending observations, module state and the committed motion boundary. Resume requires unchanged sources and settings. Existing reception-model journals can be opened for historical replay. Start a new journal when changing firmware.
