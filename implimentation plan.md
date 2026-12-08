# LogMon v2 — Implementation Plan

> Working plan for extending LogMon v2 from UART-only monitoring to direct
> MAX17332 BMS monitoring over I²C, with UART-only, I²C-only, and combined
> operating modes.

## 1. Objective

Extend LogMon v2 so the Raspberry Pi can collect BMS data directly from a
MAX17332 over I²C while preserving the existing UART path. The resulting
records must be reliable, compact, and portable to the PC version of LogMon.
The CLI and GUI share one core and one usage model (see §7.1): hardware
selection, monitoring, diagnostics, sessions, and export must work the same
way from either, and each feature is built in the shared core first.

The implementation should support these runtime modes:

| Mode | UART | MAX17332 I²C | Intended use |
|---|---:|---:|---|
| `uart` | enabled | disabled | Existing devices and compatibility |
| `i2c` | disabled | enabled | Direct BMS monitoring |
| `both` | enabled | enabled | Cross-checking, richer data, migration |

The transport must be replaceable without changing the record format, storage
layer, or PC import path.

## 2. Current state and assumptions

- LogMon v2 currently has a UART reader, parser, processing engine, SQLite
  sink, replay support, and an existing CLI.
- The current UART implementation is in `logmon/live.py`; parsing is in
  `logmon/parsing.py`; normalized processing is in `logmon/engine.py`; and
  compact storage/export is in `logmon/sink.py` and `logmon/exporting.py`.
- The GUI and CLI must stay consistent (§7.1); neither gets features the
  other cannot reach through the shared core.
- The Pi hardware, Linux device names, GPIO assignments, and serial settings
  must remain configurable rather than hard-coded.
- MAX17332 register meanings, scaling, supported commands, I²C address, alert
  behavior, and electrical limits must be taken from the exact device
  datasheet and board schematic before driver code is finalized.

## 3. Proposed architecture

Use one long-running LogMon process with four small layers:

```text
UART adapter ───────┐
                    ├─> normalized measurement/event record ─> queue ─> batch writer
MAX17332 I²C adapter┘                                      └───────> status/diagnostics
```

### 3.1 Transport adapters

Each adapter is responsible only for communication with its source:

- `UartSource`: read, frame, validate, and decode existing UART messages.
- `Max17332Source`: read selected MAX17332 registers over `/dev/i2c-*`, apply
  datasheet-defined conversion rules, and report communication faults.
- `CombinedSource`: run both sources and preserve source identity and sample
  timestamps so values can be compared rather than silently overwritten.

The sources should use finite timeouts, bounded retries, and controlled
backoff. No hot-loop busy waiting should be used.

### 3.2 Normalized record model

All inputs should become the same versioned record before storage. Each record
should include, at minimum:

- schema/version;
- timestamp in the Pi's local time with explicit UTC offset (ISO 8601, e.g.
  `2026-10-26T16:07:45.438+04:00`) and a monotonic sequence number;
- source (`uart`, `max17332_i2c`, or `system`);
- device identity when available;
- measured values with explicit units;
- validity/quality flags;
- communication and conversion error information when applicable.

Suggested logical fields:

```text
record_version
sequence
timestamp_utc
source
device_id
voltage_v
current_a
temperature_c
state_of_charge_pct
state_of_health_pct
charge_status
fault_flags
quality_flags
raw_registers_or_payload   # optional diagnostic field
```

Values unavailable from a source must be represented as absent/null with a
quality flag, not as zero. This prevents a missing reading from looking like a
real measurement.

## 4. MAX17332 I²C work

### 4.1 Hardware and bus validation

Before software integration:

1. Confirm Pi model, I²C bus number, SDA/SCL pins, voltage levels, pull-ups,
   common ground, and BMS board power domains.
2. Confirm that the MAX17332 is connected to a compatible I/O voltage and that
   the Pi is not powering the BMS unintentionally.
3. Enable I²C using the platform configuration and verify the bus with a
   controlled discovery step.
4. Confirm the exact MAX17332 I²C address and behavior when the device is asleep,
   in shutdown, or holding its alert line active.
5. Define whether the alert/interrupt line will be used in the first version.

Do not rely on address discovery alone as proof that register access is safe.

### 4.2 Driver design

Implement a small register client that:

- opens and reuses the I²C bus handle;
- reads only the registers required by the selected measurement profile;
- validates response length and expected encoding;
- converts raw values using named, tested conversion functions;
- records the raw register values when diagnostics are enabled;
- retries transient errors with a limit and exponential backoff;
- marks the source unavailable after repeated failures and periodically
  re-detects it after a slower backoff;
- closes the bus cleanly on shutdown.

The first profile should be read-only. Configuration writes, alert handling,
cell balancing controls, or any operation that can affect battery safety are
out of scope until separately reviewed and explicitly enabled.

### 4.3 Sampling profile

Start with a configurable, conservative sample interval. Group compatible
register reads where the device protocol allows it, and avoid reading every
register on every cycle. Separate data into:

- fast values needed for live display;
- slower values such as health or accumulated counters;
- event/fault reads performed on change or at a low periodic rate.

The exact intervals will be selected after measuring bus latency, log volume,
and the PC application's needs.

## 5. UART and combined mode

Preserve the current UART protocol and behavior first. Add source metadata and
normalization around it rather than changing the wire protocol unnecessarily.

In `both` mode:

- run UART and I²C collection independently;
- timestamp each sample at receipt time;
- retain both values when they represent the same measurement;
- optionally emit a derived comparison/event record when values disagree;
- never let a slow or disconnected source block the healthy source;
- expose per-source health and last-success timestamps.

If both sources provide the same field, do not silently choose one. The record
must retain the source and quality information needed for later reconciliation.

## 6. Optimized log saving

The logging path must be bounded and resilient on a Pi:

- use one long-lived writer rather than opening the file for every record;
- buffer a small batch and flush on a time limit or batch-size limit;
- flush immediately for critical fault or shutdown records;
- use append-only files with a clear schema/version;
- rotate by size and/or time before storage can fill;
- keep a bounded in-memory queue and define what happens when it is full;
- use monotonic time for scheduling and UTC wall-clock time for exported data;
- avoid logging duplicate unchanged values unless a periodic keepalive is due;
- separate normal measurements from diagnostic/raw-register logging;
- include a recovery marker or sequence gap when records are dropped;
- fsync only according to the selected durability policy, since fsync on every
  sample can create unnecessary latency and flash wear.

### 6.1 Initial storage recommendation

Use a line-oriented, versioned format that the PC version can stream without
loading a whole log into memory. JSON Lines is the initial interoperability
choice because it preserves optional fields and source metadata; compact CSV
can be added later for high-volume exports if measurements show it is needed.

Example record shape:

```json
{"v":1,"seq":42,"ts":"2026-10-26T16:00:00.123+04:00","source":"max17332_i2c","device":"pack-01","voltage_v":3.812,"current_a":-0.417,"temperature_c":27.4,"soc_pct":63.2,"quality":["valid"]}
```

The final field names and numeric precision must be shared with the PC
implementation as a versioned contract.

## 7. Configuration

Keep deployment-specific values in configuration, with safe defaults and
startup validation. The configuration should cover:

- mode: `uart`, `i2c`, or `both`;
- UART device, baud rate, framing, and timeout;
- I²C bus, MAX17332 address, and read profile;
- sample intervals and retry/backoff limits;
- log directory, rotation limits, queue size, and flush policy;
- diagnostic/raw-data level;
- device identity and clock/timezone policy: timestamps follow the Pi's own
  system clock and time zone by default (`tz` empty); `--tz`/`tz` may override
  with an IANA name. Every timestamp carries its UTC offset, so logs stay
  unambiguous across DST changes and when imported on a PC in another zone;
- CLI command names, exit codes, machine-readable status output, and examples.

### 7.1 GUI and CLI parity

The GUI and CLI are two front ends over the same core, with one usage model:

- both build the same `Config` from the same settings file; every CLI option
  has a matching GUI control and the same name/default (mode, port, baud, bus,
  address, interval, sense resistor, raw logging, time zone, output folder);
- both start the same session code (`monitor` modes `uart`/`i2c`/`both`) and
  write the same session folder, so a run started in either can be opened,
  exported, replayed, or reported from the other;
- both show the same per-source status (health, last success, retry state,
  degraded) from one shared status object, not separate logic;
- new features land in the shared core first; the CLI and GUI only expose them.

Invalid hardware configuration should fail clearly at startup. A missing
optional source in `both` mode should be reported as degraded service without
stopping the other source.

The CLI should support, using the project's existing command conventions:

```text
logmon check
logmon devices
logmon monitor --mode uart --port /dev/ttyACM0 --baud 115200
logmon monitor --mode i2c --bus 1 --address 0x36
logmon monitor --mode both --port /dev/ttyACM0 --bus 1 --address 0x36
logmon status --session PATH
logmon export --session PATH --format csv --output FILE
logmon replay FILE
```

The final command names should follow the existing CLI rather than creating a
second entry point. Commands must return useful non-zero exit codes for bad
configuration, missing devices, and failed sessions.

## 8. PC compatibility contract

Define the shared record contract before writing the PC parser:

1. schema versioning and backward-compatibility rules;
2. timestamp format: Pi-local ISO 8601 with UTC offset (the PC converts to
   UTC or its own zone on import);
3. units and sign conventions, especially current direction;
4. null/missing-value behavior;
5. source and quality semantics;
6. fault/event representation;
7. sequence and dropped-record behavior;
8. raw payload/register retention policy.

The PC version should be able to ingest a file produced in any of the three
Pi modes without transport-specific code paths.

## 9. Implementation phases

### Phase 0 — Confirm the baseline

- Review the existing CLI commands, service startup, file format, and resource
  use.
- Record the current UART protocol and compatibility requirements.
- Identify the Pi model, OS, bus pins, BMS board revision, and exact MAX17332
  variant/datasheet.

### Phase 1 — Normalize existing UART logging

- Introduce the common record model behind the existing UART reader.
- Add source, sequence, quality, and schema fields.
- Add the batched writer and rotation policy.
- Preserve a compatibility export if existing consumers require it.

### Phase 2 — Add read-only MAX17332 I²C support

- Add startup bus/address validation.
- Implement the minimal read-only register profile.
- Unit-test raw decoding and scaling with captured register fixtures.
- Test missing device, NACK, short read, bad data, and reconnect behavior.

#### Current implementation status

- `logmon/max17332.py`: read-only client with the MAX17332 register map (**not** the
  MAX1726x map used in the first draft); see `docs/MAX17332_REGISTERS.md`. Log parsing
  rules for the PC side are in `docs/LOG_PARSING_REQUIREMENTS.md`. Each register read is one combined
  I²C transaction (`I2C_RDWR`, repeated start) with a kernel-enforced timeout
  (`I2C_TIMEOUT`). Quality flags: `por`, `bad_read:<field>` (value null),
  `out_of_range:<field>`. No register is ever written.
- `logmon/i2c_source.py`: sampling thread with exponential backoff, a `down`
  state after N failures, slow re-probe, bounded error history, and
  `i2c_event` records (`error`, `down`, `recovered`) flushed immediately.
- Logging: values are rounded to sensor resolution, unchanged readings are
  suppressed except a keepalive (`repeat` counts what was skipped), sequence
  numbers continue on resume, and commit interval/durability are settings
  (`flush_interval_s`, `db_synchronous`). Records go to the session SQLite
  database as kinds `i2c` and `i2c_event`; `export --kind i2c|i2c_events`
  writes CSV, and the GUI data tab lists them.
- CLI: `monitor --mode uart|i2c|both` and `live` share one session model with
  the GUI (projects/sessions). If an unfinished session exists the CLI asks
  continue / new / end-and-new; closing the prompt (Enter, Ctrl+C/D, no
  terminal) starts a fresh session. `--new` and `--resume` skip the prompt.
  The GUI popup can also close the unfinished session and start a new session in either the same project or a
  newly named project. Closing the popup uses the same-project new-session path.
- Hardware check 2026-10-26: a MAX17332 answers on Pi bus 1 (GPIO2/3) at 0x36 (DevName 0x4130) with its
  0x0B block; real reads and a 12 s recording/export worked. Still pending: datasheet verification of the
  "review" scalings, the second battery, and long-run tests.
- Hardware validation remains pending: confirm the exact MAX17332 variant,
  register map, I²C address(es), wiring, and sense resistor. Exit codes:
  0 ok, 2 bad configuration/hardware, 3 I²C never answered.
- GUI: toolbar `Source` selector (UART / MAX17332 I²C / UART + I²C) with bus and address fields, a
  `MAX17332 I²C` dashboard card (state, V/I/T/SOC, flags, failures), and the I²C records in the Data tab.
  `logmon scan` and the GUI Scan button list only the MAX17332 BMS that answer. Up to 2 batteries are
  recorded at once (`--target BUS:ADDR` twice, or ticked in the GUI), each independently (`bat1`/`bat2`).
  Not yet: I²C values in the History plots and the analysis tabs.

### Phase 3 — Add runtime modes

- Add `uart`, `i2c`, and `both` configuration.
- Ensure each source has independent failure handling.
- Add combined-mode comparison diagnostics where useful.
- Add CLI options/subcommands for mode selection, monitoring, status,
  diagnostics, session control, replay, and export.

#### Remaining work

- Add GUI controls and status cards for UART, MAX17332 I²C, and combined mode.
- Surface per-source health, last-success timestamps, retry state, and
  degraded-service status in the GUI.
- Add source comparison diagnostics when UART and I²C provide overlapping
  measurements.
- Complete hardware-backed reconnect, NACK, short-read, and interrupted
  session tests.

### Phase 4 — Validate the PC contract

- Produce representative logs for each mode.
- Add PC-side import tests for valid, partial, rotated, and interrupted files.
- Freeze schema version 1 only after field names, units, and sign conventions
  are agreed.

### Phase 5 — Hardware and resource validation

- Measure idle/active CPU, memory, process count, bus latency, and file growth.
- Test clean shutdown and restart.
- Test unplug/replug or power-loss behavior for each source.
- Confirm storage remains bounded over the intended deployment period.

### Phase 6 — CLI user guide

Create a separate `CLI_USER_GUIDE.md` after the commands stabilize. It must
cover installation, I²C enablement and wiring checks, UART/I²C/both setup,
configuration examples, starting and stopping monitoring, status and
diagnostics, session locations, replay, PC export, troubleshooting, reconnect
behavior, log rotation, and diagnostic logging.

## 10. Acceptance criteria

- UART-only behavior remains functional.
- I²C-only mode reads validated MAX17332 values with documented units.
- Combined mode continues collecting from one source when the other fails.
- Every stored record identifies its schema, source, timestamp, and quality.
- Logs can be rotated and imported by the PC version incrementally.
- No busy-wait loop is introduced; hardware operations have finite timeouts.
- Queue growth, retry behavior, and dropped-record behavior are bounded and
  observable.
- Critical battery-safety operations are not performed by the first read-only
  integration.
- The CLI can configure, start, inspect, stop, replay, and export sessions.
- `CLI_USER_GUIDE.md` is complete and tested against the final commands.

## 11. Decisions needed before implementation

- Which CLI commands/options should be preserved from the current interface?
- What machine-readable status format is required, if any?
- What exact UART protocol and record format are currently in use?
- Which Raspberry Pi model, OS image, I²C bus, and pins will be used?
- Which MAX17332 board/variant and datasheet revision apply?
- What are the required measurements and target sample intervals?
- Is the MAX17332 alert/interrupt line available and required?
- Is JSON Lines acceptable as the shared Pi/PC interchange format?
- What data-loss tolerance is acceptable during power loss: buffered, flushed,
  or fsync-backed logging?
- How long must logs remain on the Pi, and what storage limit is available?

## 12. First next step

Review the current CLI commands, then provide the MAX17332 board wiring,
address, and datasheet/register details. We can then turn this plan into a
concrete module layout, configuration schema, CLI contract, and test checklist.
