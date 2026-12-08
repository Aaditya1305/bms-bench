# Prompt for the firmware session: BLE telemetry for LogMon

Copy everything below the line into the AI session that has your nRF54L15 firmware project open.

---

You are working in my nRF54L15 firmware project (nRF Connect SDK / Zephyr). Add a Bluetooth LE
peripheral that streams the existing binary live-telemetry frames, so a Raspberry Pi running LogMon
can monitor the device wirelessly. Do not remove or change the UART output or binary frame producer.

## Goal
LogMon (BLE central, Python/bleak on a Pi 5) connects to the device and subscribes to the Nordic UART
Service (NUS) TX characteristic. **The byte stream sent over BLE must be the exact same raw 232-byte
`LB 01 01` frames already produced for the ESP32 Bridge path**, including the declared length at bytes
4-5 and CRC-32 at bytes 228-231. Do not wrap frames in text, hex, SLIP, length prefixes or notification
headers. LogMon reassembles frames itself, so notification boundaries do not matter. If this firmware
project does not already contain that binary frame producer, stop and ask for its protocol source rather
than inventing a layout.

## Requirements
1. **Service**: Nordic UART Service, UUIDs
   - service `6e400001-b5a3-f393-e0a9-e50e24dcca9e`
   - RX (central writes) `6e400002-b5a3-f393-e0a9-e50e24dcca9e`
   - TX (device notifies) `6e400003-b5a3-f393-e0a9-e50e24dcca9e`
   Use the NUS implementation that ships with the SDK version this project uses (check which one:
   NCS `CONFIG_BT_NUS` / `<bluetooth/services/nus.h>`, or Zephyr's own NUS if present). Verify the
   API names against the installed SDK instead of assuming them.
2. **Advertising**: connectable, device name `LogMon-XXXX` (XXXX = last 2 bytes of the device
   address, hex), with the 128-bit NUS UUID in the advertising or scan-response data so a scanner can
   filter on it. Fast advertising (about 100 ms) until connected; restart advertising automatically
   after every disconnect and after boot. One central at a time is enough.
3. **Link parameters**: request ATT MTU up to 247 and data length extension; preferred connection
   interval 15-50 ms, slave latency 0, supervision timeout 4 s. Chunk each notification to
   `MTU - 3` bytes.
4. **Never block the real firmware**: the sampler, watchdog and main threads must not wait on BLE.
   Put complete frames in a ring buffer (size configurable, default 8 KB) written by the existing frame
   producer and drained by a dedicated low-priority BLE thread or work item. When the buffer is full or
   `bt_nus_send` returns -ENOMEM/-EAGAIN, drop the **oldest whole frames** (never half a frame), never
   spin, and count the drops.
5. **Order and completeness**: frames go out in the order they were produced. Send nothing while
   no central is subscribed (check `send_enabled` / the CCC state) and start from a frame boundary after
   subscribe.
6. **Rate / airtime**: send each newly produced live frame once. Add a Kconfig option for the frame-ring
   size; do not independently filter fields because length and CRC must remain byte-identical.
7. **Stats line**: every 10 s while connected, print (to UART/log only, not required over BLE)
   `BLE_STATS: sent=<bytes> dropped_frames=<n> mtu=<n> conn_int_ms=<n> buf_used=<bytes>` so drops are visible.
8. **Security**: no pairing or bonding required (open NUS), but keep it behind a Kconfig option
   (`CONFIG_LOGMON_BLE_REQUIRE_BONDING`, default n) so it can be turned on later.
9. **Commands from the central (RX)**: accept and ignore writes by default. Do not act on any
   command from BLE unless I enable it with a Kconfig option; in particular the DK reset command
   (`@DKCTL,RESET`) stays UART-only.
10. **Power / resources**: stay within the project's RAM/flash budget; report the increase. Use
    the nRF54L15 BLE controller config the project already uses, and tell me if Kconfig/DTS changes
    for the radio, clock or antenna are needed.

## Deliverables
- A self-contained module (for example `ble_telemetry.c/.h`) with `ble_telemetry_init()` and
  `ble_telemetry_write_frame(const uint8_t frame[232])`, connected to the existing Bridge frame
  producer, plus the Kconfig fragment, `prj.conf` additions and the
  `CMakeLists.txt` change.
- The exact edit that forwards each completed Bridge frame into the module without changing it.
- A short summary of what changed, the RAM/flash cost, and the Kconfig options.

## Acceptance tests (tell me how to run each)
1. With the nRF Connect app on a phone: the device `LogMon-XXXX` is visible; TX notifications begin
   with binary frame data whose reassembled stream contains `4c 42 01 01 e8 00` and valid CRC-32 frames.
2. On the Pi: `logmon ble-scan` lists `LogMon-XXXX` marked `NUS`, and
   `logmon monitor --mode uart --port ble:<address>` shows binary frames plus decoded sample and health
   records arriving with no CRC or length errors.
3. Disconnect and reconnect (walk out of range, or kill the app): advertising resumes within 2 s and
   LogMon reconnects by itself; LogMon discards any truncated frame and resumes at the next magic header.
4. 10-minute soak at full rate: `dropped_frames` stays 0 at the default settings, and no watchdog
   reset or change in sample timing compared with BLE disabled.
5. UART output is byte-identical to before the change.

If anything above conflicts with how this project is built (SDK version, logging backend, threading),
stop and ask me before changing the approach.
