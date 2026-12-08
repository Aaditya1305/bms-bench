# MAX17332 registers: values and usage in LogMon

Normal sampling is read-only. Charge control may write only the guarded volatile
`CommStat.CHGOff` override; LogMon never writes NVM configuration. Single source of truth:
`REGISTERS` in `logmon/max17332.py`. Regenerate the table below with
`python -m logmon.max17332`.

## Provenance and confidence

| Source | Used for | Status |
|---|---|---|
| Arduino_MAX17332 v1.0.1 (copy in `reference/arduino_max17332/`) | Addresses, two-address scheme, base LSBs, Status masks | Read directly from source |
| Independent review by Codex CLI (2026-10-26) | Extra registers, capacity/time LSBs, Status bit names | From its recollection of the datasheet; **not re-checked** |
| MAX17332 datasheet (analog.com) | Everything above | **Could not be downloaded from this Pi.** Verify the "review" rows before trusting them |

Earlier LogMon code used the MAX1726x map (Temp 0x08, VCell 0x09, Current 0x0A).
That was wrong for the MAX17332 and is replaced.

## Bus rules

- Four configurable 7-bit primary/secondary address pairs are selected by `I2CSid`:
  **0x36/0x0B**, **0x76/0x4B**, **0x32/0x0F**, and **0x72/0x4F**.
  The primary address is used for registers 0x000-0x0FF and the paired secondary address
  for 0x100-0x1FF (nonvolatile shadow block). The first pair is the factory default.
- Register = 16 bits, little-endian (LSB first). One transaction: write the low 8 address bits,
  repeated start, read 2 bytes.
- 0x180-0x1EF is the NVM shadow block. Never write it (the NVM allows about 7 programming cycles).
  LogMon only reads two words there (RSense 0x19C, nBattStatus 0x1A8).
- Sense resistor: read RSense (0x19C, 1 mOhm per LSB) once per session. If unreadable, fall back to
  `--sense-resistor-mohm` (default 10) and flag `rsense_from_config`.
- `DevName` (0x021) must read 0x4130; otherwise flag `unexpected_device`.

## Register table

| Register | Addr | I2C | Group | Type | Stored as | Unit | Scaling | Meaning | Confirmed by |
|---|---|---|---|---|---|---|---|---|---|
| Status | 0x000 | 0x36 | fast | bits | `fault_flags` | bits | raw | Alert/status bits (see STATUS_BITS); POR=bit1 set after any reset | Arduino lib + review |
| RepSOC | 0x006 | 0x36 | fast | u16 | `soc_pct` | % | raw/256 | Reported state of charge | Arduino lib |
| VCell | 0x01A | 0x36 | fast | u16 | `voltage_v` | V | raw*78.125uV | Instantaneous cell voltage | Arduino lib + review |
| Temp | 0x01B | 0x36 | fast | s16 | `temperature_c` | degC | signed raw/256 | Temperature (thermistor or die, per configuration) | Arduino lib + review |
| Current | 0x01C | 0x36 | fast | s16 | `current_a` | A | signed raw*1.5625uV/Rsense | Instantaneous current; negative = discharge | Arduino lib + review |
| AvgVCell | 0x019 | 0x36 | slow | u16 | `avg_voltage_v` | V | raw*78.125uV | Averaged cell voltage | review |
| AvgCurrent | 0x01D | 0x36 | fast | s16 | `avg_current_a` | A | signed raw*1.5625uV/Rsense | Averaged current | review |
| AvgTA | 0x016 | 0x36 | slow | s16 | `avg_temperature_c` | degC | signed raw/256 | Averaged temperature | review |
| VCellRep | 0x012 | 0x36 | slow | u16 | `voltage_rep_v` | V | raw*78.125uV | Reported cell voltage (used by the Arduino library as its headline voltage) | Arduino lib |
| CurrRep | 0x022 | 0x36 | fast | s16 | `current_rep_a` | A | signed raw*1.5625uV/Rsense | Reported current (used by the Arduino library as its headline current) | Arduino lib |
| RepCap | 0x005 | 0x36 | slow | u16 | `rep_cap_mah` | mAh | raw*5uVh/Rsense | Reported remaining capacity | review |
| FullCapRep | 0x010 | 0x36 | slow | u16 | `full_cap_mah` | mAh | raw*5uVh/Rsense | Reported full capacity | review |
| TTE | 0x011 | 0x36 | slow | u16 | `tte_s` | s | raw*5.625s | Time to empty | review |
| TTF | 0x020 | 0x36 | slow | u16 | `ttf_s` | s | raw*5.625s | Time to full | review |
| Cycles | 0x017 | 0x36 | slow | u16 | `cycles_raw` | count | raw (LSB not verified) | Charge cycle counter; LSB must be confirmed before scaling | review (scale unverified) |
| Age | 0x007 | 0x36 | slow | u16 | `age_pct` | % | raw/256 | Capacity vs. design capacity | review |
| ChgStat | 0x0A3 | 0x36 | slow | bits | `chg_stat` | bits | raw | Charger state bits | Arduino lib |
| ProtStatus | 0x0D9 | 0x36 | slow | bits | `prot_status` | bits | raw | Protection state bits | Arduino lib |
| ProtAlrt | 0x0AF | 0x36 | slow | bits | `prot_alrt` | bits | raw | Latched protection alerts | Arduino lib |
| FProtStat | 0x0DA | 0x36 | slow | bits | `fprot_stat` | bits | raw | Protection FET state; IsDis (0x0020) = discharging | Arduino lib |
| HProtCfg2 | 0x0F1 | 0x36 | fast | bits | `hprot_cfg2` | bits | raw | Charge/discharge FET state; CHGs bit 0, DISs bit 1; 1 = on | MAX17332 datasheet |
| CommStat | 0x061 | 0x36 | fast | bits | `comm_stat` | bits | raw | Volatile communication/FET override status; CHGOff is bit 8 | MAX17332 datasheet |
| nProtCfg | 0x1D7 | 0x0B | fast | bits | `nprot_cfg` | bits | raw | Protection configuration; CmOvrdEn is bit 10 | MAX17332 datasheet |
| nPackCfg | 0x1C7 | 0x0B | slow | bits | `npack_cfg` | bits | raw | Pack configuration; ParEn is bit 6 | MAX17332 datasheet |
| nBattStatus | 0x1A8 | 0x0B | slow | bits | `nbatt_status` | bits | raw | Nonvolatile battery status; bit15 = permanent failure (high I2C address) | Arduino lib |
| RSense | 0x19C | 0x0B | once | u16 | `rsense_mohm` | mOhm | raw*1mOhm | Programmed sense resistor, read once to scale current/capacity (high I2C address) | Arduino lib |
| DevName | 0x021 | 0x36 | once | u16 | - | id | raw | Device ID, expected 0x4130 | Arduino lib |

Groups: **fast** = every sample; **slow** = every `i2c_slow_every` samples (default 30); **once** = at start.

## Scaling

| Quantity | Formula |
|---|---|
| Voltage | raw x 78.125 uV |
| Current | signed raw x 1.5625 uV / Rsense (negative = discharge) |
| Temperature | signed raw / 256 degC |
| Percent (SOC, Age) | raw / 256 |
| Capacity | raw x 5 uVh / Rsense (0.5 mAh per LSB at 10 mOhm) |
| Time (TTE, TTF) | raw x 5.625 s |
| 0xFFFF | unsigned registers (voltage, SOC, capacity, time): not a reading, stored as null (`bad_read:<field>` for the fast values; TTE/TTF 0xFFFF means no estimate). Signed registers (current, temperature): 0xFFFF is a real -1 LSB reading and is kept. Bit registers are kept raw |

## Status (0x000) bits

Bit 15 PA protection alert, 14 Smx, 13 Tmx, 12 Vmx, 11 CA charging alert, 10 Smn, 9 Tmn, 8 Vmn,
7 dSOCi, 6 Imx, 5 AllowChgB, 2 Imn, 1 **POR**. `fault_flags` keeps the raw word; `alerts` lists the
alert names (PA, Smx, Tmx, Vmx, CA, Smn, Tmn, Vmn, Imx, Imn). `POR` becomes quality flag `por`.
Other bit registers (ChgStat, ProtStatus, ProtAlrt, FProtStat, nBattStatus) are stored raw and decoded by
the consumer. Known bits: FProtStat.IsDis = 0x0020 (discharging), nBattStatus bit 15 = permanent failure.

## Open items to verify against the datasheet

1. Cycles LSB (a MAX1726x-style 16% or 25% per LSB?). Stored raw as `cycles_raw` until confirmed.
2. Headline voltage/current: LogMon uses instantaneous VCell/Current for energy calculations and the
   low-noise CurrRep for the dashboard display. CurrRep and AvgCurrent are read every sample; VCellRep remains slow.
3. What `Temp` measures (thermistor or die) on this board.
4. Full bit maps of ChgStat, ProtStatus, ProtAlrt, FProtStat, nBattStatus.
5. Whether 0x01A-0x01C can be read as one 6-byte burst (would cut transactions); not assumed.
6. The firmware's UART `REG_WORDS` (status, chgstat, protstatus, batt, vcell, pckp, current, avgcurrent,
   temp, repsoc, cycles, commstat, packcfg) should be mapped to these addresses so `both` mode can
   compare UART and I2C values.

## Charge control

Each battery card has separate **Enable host control** and **Allow charging** controls.
Host enable unlocks CommStat, sets only `nProtCfg.CmOvrdEn` (bit 10, `0x0400`),
verifies shadow RAM, applies it with `Config2.POR_CMD = 0x8000`, waits up to 0.5 s,
and relocks with CHGOff set. No NVM copy command is sent. Power cycling can lose the setting.
Charge commands require host control already enabled; they change only CHGOff (bit 8).
Every CommStat update in these transactions is a consecutive write pair, preserving DISOff.
Both commands verify readback and stop the balancer before touching the selected battery.
CommStat, nProtCfg and HProtCfg2 are sampled each normal I²C interval to refresh permissions,
host availability, and measured FET states. No additional polling thread is created.
See the [MAX17332 datasheet](https://www.analog.com/media/en/technical-documentation/data-sheets/max17332.pdf),
Tables 52 and 97 and the shadow-RAM update procedure on page 116.

The monitor unlocks `CommStat` twice, writes `Status = 0xFFDF`
(`AllowChgB = 0`) every 0.5 seconds, then restores the prior `CHGOff`/`DISOff` bits and relocks
`CommStat` twice. The MAX17332 requires this recurring command within its 1.4-second timeout for
continuous parallel charging.

## Ship mode control

The live dashboard has one confirmed **Ship batteries** action. It performs a read-modify-write
of the volatile `Config` register (`0x00B`), setting `SHIP` (bit 7), and verifies the immediate readback.
It does not write NVM. The actual result is selected by the existing `nProtCfg`: `DeepShp2En` chooses
DeepShip2, otherwise `DeepShpEn` chooses DeepShip, otherwise the device enters Ship.

When multiple gauges share one bus, the action becomes **Ship both batteries**: LogMon writes each
`Config.SHIP` back-to-back, then stops every sample, heartbeat, and open bus handle. I2C is serial, so
the commands are not literally simultaneous; both complete well inside the configured shutdown timer.
Even on a partial command error the whole bus remains silenced so a successful gauge is not awakened.

After a single-device command LogMon stops sampling and stops the charge heartbeat for that battery.
This is required because I2C traffic can wake Ship/DeepShip. The GUI refuses the action when another
LogMon process is detected, requires explicit confirmation, and records an `i2c_control` audit row.
The action is intentionally a one-shot button rather than a toggle: exit requires a configured wake
source. A charge source is the reliable wake method; DeepShip2 can only wake from a charge source.

## Other libraries seen (not copied)

- Linux `max1720x_battery.c` (mainline 2024): MAX17201/MAX17205, a different map. Do not reuse its addresses.
- Analog Devices `max172xx_linux_driver` (out of tree): reported in the ADI forum to lose I2C communication on a
  MAX17332 dev kit; not used.
- Rust crate `max1720x`: MAX17205 only.
