# LogMon v2: what changed, and what to do for each item

Pi: `<pi-user>@<pi-address>`, project folder `~/logmon_v2`, data in `~/LogMonProjects`.
Run LogMon with `~/logmon_v2/.venv/bin/python -m logmon ...` (written `logmon ...` below).

**Status legend:** DONE = built and tested here. NEEDS YOU = a step only you can do (hardware, firmware, PC).
Nothing BLE-related has been tested against a real device yet; all BLE tests used a fake device.

---

## 0. Do these first (in order)

1. Make sure only one LogMon is running on the Pi: `pgrep -af "logmon"`. Two programs sending the charge
   heartbeat to the same gauges was the reason charging could not be switched off (section 2).
2. Restart the GUI so it loads the new code (new storage format, switch, badge, BLE button).
3. Retest "Allow charging" with the charger connected (section 2).
4. Flash the firmware once the SWD connection works (section 6), then test BLE (section 4).

---

## 1. Data uses too much space (15 MB for 4 hours)  -  DONE

**Cause:** about 83 bytes of database overhead per sample, so cost grows with the sample rate.

**What changed (schema `5-blocks`):**
- I2C samples are stored in column-wise blocks of up to 512 samples (table `i2c_blocks`), each column as small
  deltas, then compressed. Events, controls and UART data stay in `telemetry_v3`.
- Real data: 52,168 rows, 16.9 MB -> 0.47 MB. Stress test, 40 rows/s for 1 h: 0.64 MB, about 4.4 bytes per row
  (about 15 MB per day; the old format would need about 290 MB).
- Lossless: every row round-trips exactly, CSV exports are byte-identical, flushing costs about 3 ms per second.
- A crash loses at most one flush interval (default 1 s), as before.

**What to do:**
- Nothing for new sessions: just restart LogMon.
- Old sessions still open and export. A resumed old session keeps its old format (no benefit, no risk).
  The 17 MB session from this morning is not converted (a one-time repack command is possible, ask for it).
- **PC-side parser (NEEDS YOU):** copy `logmon/codec.py` (standard library only) and decode
  `i2c_blocks.data` with `codec.decode_block(data)`; other kinds with `codec.decode(blob)`.
  Spec: `docs/LOG_PARSING_REQUIREMENTS.md` (section 2). A parser must refuse unknown `schema_version`.
- Optional further saving (not done, lossy): skip a sample when voltage/current changed less than a deadband.

Files: `logmon/codec.py`, `logmon/blocks.py`, `logmon/sink.py`, `logmon/runs.py`, `logmon/exporting.py`.

---

## 2. "Allow charging" switch + parallel-charge status in the battery card  -  DONE, retest NEEDS YOU

**Sampling rate:** each connected battery is read every 1.0 s (`i2c_interval_s`); every 30th read (about 30 s) also reads the
slow registers (capacity, protection, charge control); the charge heartbeat is a separate write every 0.5 s.

**The shared Allow charging switch** (above the battery cards): ON starts capacity-based balanced charging;
OFF stops the balancer and blocks charging on every connected battery (stops its heartbeat and sets `CHGOff`).
Each battery card shows its own read-only charge permission and Parallel badge. If charging is already permitted
when connecting, the switch shows ON and the note says so; switch OFF then ON to start balanced charging.
A failed write shows an error banner; OFF still attempts both batteries if one write fails.
The controls are volatile (gauge RAM only, never NVM; lost on gauge reset).

Balanced charging uses RepCap, not SOC: a gap above 1.0 mAh selects the lower-capacity battery;
a gap at or below 0.5 mAh returns to charging both. Decisions run every 2 seconds with a 10-second
minimum interval between changes to a battery. RepCap is read every sample while balancing.
Missing readings, readings older than 10 seconds, unresponsive gauges, and RepCap outside
`0 < capacity <= 3500 mAh` hold the existing permissions. **Holding does not turn charging off.**
These are configurable defaults. The 3500 mAh limit validates readings; it is not a charge cutoff:
at equal capacities both batteries remain permitted, including at 3500 mAh. Gauge protections still govern charging.

The switching delay defers disabling the currently permitted battery until the other can be enabled.
Stopping the balancer waits for its worker to exit before the OFF commands are issued; if it cannot
exit within the timeout, an error is shown and the command can be retried.

**The Parallel badge** (under the state badge, details in its tooltip):

| Badge | Meaning |
|---|---|
| green `Parallel: ON - heartbeat 0.5 s - FET on` | normal, charging allowed |
| amber `heartbeat stopped, FET drops within 1.4 s` | switch was just turned off |
| red `heartbeat stopped but STILL CHARGING` | something still keeps the gauge allowing charge |
| green `heartbeat stopped - not charging` | charging is blocked, as intended |
| `Parallel: OFF` | `nPackCfg.ParEn` = 0, so the heartbeat has no effect |

**Why charging kept going (found by cross-checking):** two old `logmon monitor --mode i2c` processes (PIDs 24932
and 27203) were still running and sending their own heartbeat to both gauges (86 heartbeats to Battery 1 during the
test, largest gap 1.05 s, under the chip's 1.4 s timeout). The chip never saw the heartbeat stop. Both gauges
report ParEn = 1, so the expectation "no heartbeat for 1.4 s -> charging stops" is correct.
Those two processes were killed. The GUI now also warns with a yellow banner if another LogMon monitor is
running on the I2C bus.

**What to do:**
1. `pgrep -af logmon`: only one GUI (or one monitor) may use the I2C bus. Kill any extra:
   `kill <pid>`. An old suspended GUI (state `T`) is harmless until resumed.
2. Connect the charger, switch Allow charging OFF, watch the badge: amber, then within seconds the current
   should drop to about 0 and the badge should read `heartbeat stopped - not charging`.
3. If it still shows red with no other LogMon process: the charger path is not gated by the gauge FET. Check the
   schematic (gauge CHG FET in series with the charger input?) and tell me what you see.
4. Do not run `logmon monitor --mode i2c` next to the GUI. Use one tool at a time.

Capacity accuracy: `rep_cap_mah` = raw x 5 uVh / Rsense (0.5 mAh per count at 10 mOhm). The scaling is marked
"review" in `docs/MAX17332_REGISTERS.md` (not verified on your board). Check the logged `rsense_mohm`, and compare
integrated current with the change in `rep_cap_mah` in a controlled discharge.
After a gauge reset (`por` quality flag) SOC and capacity are not trustworthy until the chip relearns.

Files: `logmon/gui/widgets.py` (ToggleSwitch), `logmon/gui/cards.py`, `logmon/gui/app.py`, `logmon/i2c_source.py`.

---

## 3. Show the GUI over SSH  -  DONE (commands), untested launch

The Pi runs a Wayland desktop (labwc) with you logged in.

- On the Pi's own screen, from SSH:
  `XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0 QT_QPA_PLATFORM=wayland nohup ~/logmon_v2/run_logmon_v2_rpi.sh >/tmp/logmon_gui.log 2>&1 &`
  (fallback: `DISPLAY=:0 QT_QPA_PLATFORM=xcb`).
- From your PC: Raspberry Pi Connect (already running; connect.raspberrypi.com, screen sharing), or enable VNC:
  `sudo raspi-config nonint do_vnc 0`, then a VNC viewer to `<pi-address>:5900`.
- X forwarding: `ssh -X ...` with `QT_QPA_PLATFORM=xcb` (needs an X server on the PC; charts are slow).
- Before starting a GUI, close any other: `pgrep -af "logmon gui"` (see section 2, step 1).

---

## 4. Monitor over BLE  -  Pi side DONE, firmware NEEDS YOU

**Design:** the firmware sends the same 232-byte `LB 01 01` binary live-telemetry frames used by Bridge mode as
notifications on the Nordic UART Service (NUS). LogMon is the BLE central. A BLE "port" is `ble:<address>`;
direct BLE and Bridge share the same reassembler, CRC validator and decoder. A dropped link reconnects automatically.

NUS UUIDs: service `6e400001-b5a3-f393-e0a9-e50e24dcca9e`, RX (write) `...0002...`, TX (notify) `...0003...`.

**What to do, in order:**
1. **Firmware (NEEDS YOU):** open `docs/BLE_FIRMWARE_PROMPT.md`, copy everything below its line into the AI session
   that has your nRF54L15 firmware project, build, flash (section 6).
   The prompt asks for: NUS, advertising as `LogMon-XXXX` with the NUS UUID, MTU 247, a non-blocking ring buffer
   that drops whole old lines and counts them, Kconfig switches, no pairing, RX ignored, five acceptance tests.
2. Check the device from a phone with the nRF Connect app (TX notifications contain binary `LB 01 01` frames).
3. On the Pi: `logmon ble-scan` should list `LogMon-XXXX` marked NUS.
4. Record: GUI (Source "UART / BLE", Scan BLE, pick, Connect) or CLI (section 5).
5. Run the 10-minute soak test from the prompt and check `dropped` stays 0.

Notes: baud and the DK-reset button are hidden for BLE (the reset command is UART-only). `bleak` is installed in
the venv and listed in `requirements-rpi5.txt` (use `pip install -r requirements-rpi5.txt` on a new machine).
The Pi's own Bluetooth works (a real scan saw 115 devices).

Files: `logmon/ble.py`, `logmon/live.py`, `logmon/gui/app.py`, `logmon/cli.py`.

---

## 5. Record over BLE from SSH and close the shell  -  DONE

```
cd ~/logmon_v2
.venv/bin/python -m logmon ble-record --detach      # scan, pick a number, record in the background
.venv/bin/python -m logmon status                   # look in: rows, newest-row age, latest readings, link state
.venv/bin/python -m logmon status -f                # live view (Ctrl+C leaves the recorder running)
tail -f ~/.local/state/logmon/recorders/*.log       # the raw recorder log
.venv/bin/python -m logmon stop                     # clean stop: session paused, data kept
```

- **Session menu (new):** on a terminal the CLI asks what to record into, like the GUI's project browser:
  project (number, `n` new, `q` quit), then session (number = continue it, `n` = new with optional name, `e` = end an
  unfinished one). Ended sessions cannot be continued; a session that a background recorder is writing is refused
  (`logmon stop` first). Skip it with `--new`, `--resume`, `-y/--yes` or `--project NAME`; without a terminal nothing is asked.
- Picker: Enter = first NUS device, `r` rescan, `q` quit. No terminal (scripts): `--select N`, `--name NAME` or
  `--ble-address ADDR`. `--mode both` adds the I2C gauges (`--target`).
- `--detach` also works on `monitor` (serial or a known `ble:` address).
- Healthy = `state=CONNECTED`, `dropped=0`, and `newest:` in `status` staying at a few seconds. A growing
  `newest:` means the BLE link is down; the recorder keeps retrying by itself.
- A stopped session can be continued with `--resume` or opened in the GUI.
- Limits: a second recorder for the same device is refused; the recorder does not restart after a Pi reboot.

Files: `logmon/monitor.py`, `logmon/cli.py`.

---

## 6. Flashing failed: `Error connecting DP: cannot read IDR`  -  NEEDS YOU (hardware)

The chip did not answer on SWD at all, before any firmware was read. Earlier flashes (Oct 26 and Oct 28 10:50)
worked with the same pins (SWCLK GPIO11, SWDIO GPIO10) and tool, so it is not the hex file or the config.
Erase fails the same way (it uses the same connection). The Pi's SWD pins read as floating (they followed the Pi's
own pull-up/down), so nothing on the target side was holding them.

Do, in order:
1. Target powered (VDD about 3 V) and **GND shared** with the Pi (multimeter).
2. Reseat SWDIO (GPIO10) and SWCLK (GPIO11), check they are not swapped.
3. Power-cycle the target, run the flash again:
   `python3 ~/swd-flasher/swd_flasher.py flash ~/swd-flasher/firmware/firmware_ble_bat.hex --gpio-swd --yes`
4. If the chip is powered and it still fails (new firmware may turn the debug port off): wire the target's nRESET
   to a spare Pi GPIO so OpenOCD can connect while holding reset (ask me to add it to `gpio-swd.cfg`).

---

## 7. Copy the project to your PC  -  DONE (commands)

```
ssh <pi-user>@<pi-address> "cd ~ && tar czf - --exclude=.venv --exclude=__pycache__ logmon_v2" > logmon_v2.tar.gz
```
Unpack with `tar xzf logmon_v2.tar.gz`. Plain `scp -r <pi-user>@<pi-address>:~/logmon_v2 .` also works
but copies the Pi-only `.venv`. Do not use the old `~/logmon_v2_rpi5.zip` (Oct 26, before these changes).

---

## 8. Not verified yet (be aware)

- BLE has only been tested against a simulated device and a real scan; no real firmware link yet.
- "Allow charging OFF actually stops the charge current" has not been confirmed on the hardware since the stray
  heartbeat processes were removed (section 2, step 2).
- MAX17332 capacity/time scalings and some register meanings are marked "review" in
  `docs/MAX17332_REGISTERS.md`. The HProtCfg2 charge/discharge FET bits are confirmed against the datasheet.
- The GUI launch commands in section 3 were not run (they would open a window on your screen).
- The GUI itself was exercised headlessly (offscreen rendering), not on a real monitor.

## Quick reference: files

| Topic | Where |
|---|---|
| Storage format | `logmon/codec.py`, `logmon/blocks.py`, `docs/LOG_PARSING_REQUIREMENTS.md` |
| Charge control, heartbeat | `logmon/max17332.py`, `logmon/i2c_source.py`, `docs/MAX17332_REGISTERS.md` |
| BLE transport | `logmon/ble.py`, `docs/BLE_FIRMWARE_PROMPT.md` |
| Background recorder, status, stop | `logmon/monitor.py`, `logmon/cli.py` |
| Install / usage notes | `README_RPI5.md` |

## Live FET status

Each battery card shows **Charge FET** and **Discharge FET** as ON, OFF, or Unknown.
Both are gauge-reported states from HProtCfg2 (0x0F1): CHGs bit 0 and DISs bit 1,
with 1 meaning ON, confirmed in the [MAX17332 datasheet](https://www.analog.com/media/en/technical-documentation/data-sheets/max17332.pdf), Table 55.
ON means the FET permits current; it does not mean current is flowing.
The register is read once per normal I²C sample, including when slow sampling is disabled.
Disconnected, retrying, ship-mode, missing, or stale readings show Unknown. A reading is
stale after the greater of three sampling intervals or three seconds.
FET changes are retained in the log even if battery measurements are unchanged;
I²C CSV exports include `charge_fet_on` and `discharge_fet_on`.
