"""BLE transport: the target sends binary live-telemetry frames as notifications
on the Nordic UART Service (NUS); LogMon is the BLE central.

A BLE port is the string ``ble:<address>``. `open_ble` returns a BleStream, a
small serial-like object (read / in_waiting / write / close). Direct BLE and
the ESP32 USB pass-through feed the same `StreamDecoder`; notification and UART
chunk boundaries are irrelevant. bleak runs in its own thread and event loop;
nothing here touches the GUI thread.
"""
from __future__ import annotations

import asyncio
import struct
import threading
import time
import zlib
from dataclasses import dataclass

NUS_SERVICE = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
NUS_RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"      # central -> device (write)
NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"      # device -> central (notify)
PREFIX = "ble:"
CONNECT_TIMEOUT_S = 20.0
READ_TIMEOUT_S = 0.2                                  # same cadence as the serial port

BINARY_MAGIC = b"LB\x01\x01"
BINARY_FRAME_SIZE = 232
BINARY_CRC_OFFSET = 228
_BATTERY_OFFSETS = (96, 162)


def _decode_battery(frame: bytes, offset: int) -> dict:
    flags = struct.unpack_from("<H", frame, offset)[0]
    values = struct.unpack_from("<QiiiIIIIIIiiHhII", frame, offset + 2)
    names = ("sampled_at_ms", "vcell_mv", "current_ma", "avg_current_ma",
             "soc_x100", "remaining_capacity_mah", "configured_design_capacity_mah",
             "design_capacity_mah", "full_capacity_nominal_mah",
             "full_capacity_reported_mah", "temp_c_x100", "pckp_mv",
             "cycles_x100", "sample_error", "polls_ok", "polls_fail")
    out = dict(zip(names, values))
    out.update(
        battery_flags=flags,
        available=int(bool(flags & (1 << 0))),
        valid=int(bool(flags & (1 << 1))),
        charging=int(bool(flags & (1 << 2))),
        parallel=int(bool(flags & (1 << 3))),
        heartbeat=int(bool(flags & (1 << 4))),
        allow_charge=int(bool(flags & (1 << 5))),
        block_charge=int(bool(flags & (1 << 6))),
        cross_charge_fault=int(bool(flags & (1 << 7))),
        charge_fet_forced_off=int(bool(flags & (1 << 8))),
        raw_valid=int(bool(flags & (1 << 9))),
    )
    return out


def decode_binary_frame(frame: bytes) -> dict:
    """Decode one CRC-validated BLE live-telemetry frame."""
    if len(frame) != BINARY_FRAME_SIZE or frame[:4] != BINARY_MAGIC:
        raise ValueError("not a BLE live-telemetry frame")
    if struct.unpack_from("<H", frame, 4)[0] != BINARY_FRAME_SIZE:
        raise ValueError("invalid BLE frame length")
    expected = struct.unpack_from("<I", frame, BINARY_CRC_OFFSET)[0]
    if zlib.crc32(frame[:BINARY_CRC_OFFSET]) & 0xFFFFFFFF != expected:
        raise ValueError("invalid BLE frame CRC")

    flags = struct.unpack_from("<H", frame, 6)[0]
    modem_flags = frame[80]
    out = {
        "version": frame[2], "message_type": frame[3],
        "length": BINARY_FRAME_SIZE, "header_flags": flags,
        "utc_valid": int(bool(flags & (1 << 0))),
        "stop_requested": int(bool(flags & (1 << 1))),
        "watchdog_armed": int(bool(flags & (1 << 2))),
        "runtime_valid": int(bool(flags & (1 << 3))),
        "boot_id": struct.unpack_from("<I", frame, 8)[0],
        "packet_seq": struct.unpack_from("<I", frame, 12)[0],
        "timestamp_ms": struct.unpack_from("<Q", frame, 16)[0],
        "utc_ms": struct.unpack_from("<Q", frame, 24)[0],
        "battery_seq": struct.unpack_from("<I", frame, 32)[0],
        "battery_sampled_at_ms": struct.unpack_from("<Q", frame, 36)[0],
        "activity_code": frame[44], "suspect_code": frame[45],
        "ram_code": frame[46], "stop_reason_code": frame[47],
        "activity_age_ms": struct.unpack_from("<I", frame, 48)[0],
        "main_age_ms": struct.unpack_from("<i", frame, 52)[0],
        "sample_age_ms": struct.unpack_from("<i", frame, 56)[0],
        "samples": struct.unpack_from("<I", frame, 60)[0],
        "last_sample_seq": struct.unpack_from("<I", frame, 64)[0],
        "watchdog_remaining_ms": struct.unpack_from("<i", frame, 68)[0],
        "stack_max_pct": frame[72], "threads": frame[73],
        "stack_min_free_b": struct.unpack_from("<H", frame, 74)[0],
        "top_cpu_x100": struct.unpack_from("<H", frame, 76)[0],
        "idle_cpu_x100": struct.unpack_from("<H", frame, 78)[0],
        "modem_flags": modem_flags,
        "modem_powered": int(bool(modem_flags & (1 << 0))),
        "modem_registered": int(bool(modem_flags & (1 << 1))),
        "mqtt_active": int(bool(modem_flags & (1 << 2))),
        "modem_registration": struct.unpack_from("<b", frame, 81)[0],
        "modem_rssi": struct.unpack_from("<b", frame, 82)[0],
        "top_priority": struct.unpack_from("<b", frame, 83)[0],
        "flash_failures": struct.unpack_from("<I", frame, 84)[0],
        "flash_sector": struct.unpack_from("<I", frame, 88)[0],
        "flash_offset": struct.unpack_from("<I", frame, 92)[0],
        "bat1": _decode_battery(frame, _BATTERY_OFFSETS[0]),
        "bat2": _decode_battery(frame, _BATTERY_OFFSETS[1]),
        "crc32": expected,
        "_frame": frame,
    }
    if not out["utc_valid"] or out["utc_ms"] == 0:
        out["utc_ms"] = None
    return out


class StreamDecoder:
    """Reassemble and decode fixed-size binary NUS frames from byte chunks."""

    def __init__(self, on_damaged=None):
        self.buffer = bytearray()
        self.bad_crc = 0
        self.bad_length = 0
        self.truncated = 0
        self.discarded = 0
        self.on_damaged = on_damaged

    def reset(self) -> None:
        self.buffer.clear()

    def finish(self) -> None:
        """Report a recognizable frame cut short by disconnect, then reset."""
        if (6 <= len(self.buffer) < BINARY_FRAME_SIZE
                and self.buffer[:4] == BINARY_MAGIC
                and struct.unpack_from("<H", self.buffer, 4)[0] == BINARY_FRAME_SIZE):
            self.truncated += 1
            if self.on_damaged is not None:
                self.on_damaged({"status": "truncated", "frame": bytes(self.buffer),
                                 "expected_length": BINARY_FRAME_SIZE})
        self.reset()

    def feed(self, data: bytes) -> list[dict]:
        if data:
            self.buffer.extend(data)
        packets = []
        while True:
            start = self.buffer.find(b"LB")
            if start < 0:
                keep = min(len(self.buffer), 1)
                self.discarded += len(self.buffer) - keep
                if keep:
                    del self.buffer[:-keep]
                else:
                    self.buffer.clear()
                break
            if start:
                del self.buffer[:start]
                self.discarded += start
            if len(self.buffer) < 6:
                break
            if self.buffer[:4] != BINARY_MAGIC or struct.unpack_from("<H", self.buffer, 4)[0] != BINARY_FRAME_SIZE:
                del self.buffer[0]
                self.bad_length += 1
                continue
            if len(self.buffer) < BINARY_FRAME_SIZE:
                break
            frame = bytes(self.buffer[:BINARY_FRAME_SIZE])
            expected = struct.unpack_from("<I", frame, BINARY_CRC_OFFSET)[0]
            actual = zlib.crc32(frame[:BINARY_CRC_OFFSET]) & 0xFFFFFFFF
            if actual != expected:
                if self.on_damaged is not None:
                    self.on_damaged({"status": "crc_bad", "frame": frame,
                                     "expected_length": BINARY_FRAME_SIZE,
                                     "expected_crc32": expected, "actual_crc32": actual})
                del self.buffer[0]
                self.bad_crc += 1
                continue
            del self.buffer[:BINARY_FRAME_SIZE]
            packets.append(decode_binary_frame(frame))
        if len(self.buffer) > BINARY_FRAME_SIZE * 4:
            drop = len(self.buffer) - 1
            del self.buffer[:drop]
            self.discarded += drop
        return packets


def is_ble_port(port) -> bool:
    return isinstance(port, str) and port.lower().startswith(PREFIX)


def address_of(port: str) -> str:
    return port[len(PREFIX):].strip()


def require_bleak():
    """Import bleak or raise a clear error (instead of endless reconnects)."""
    try:
        import bleak  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("bleak is not installed: run `pip install bleak`") from exc


@dataclass
class BleDevice:
    address: str
    name: str
    rssi: int | None
    nus: bool                      # advertises the Nordic UART Service

    @property
    def port(self) -> str:
        return PREFIX + self.address

    def label(self) -> str:
        rssi = f" · {self.rssi} dBm" if self.rssi is not None else ""
        return f"{self.port} – {self.name or '(no name)'}{rssi}{' · NUS' if self.nus else ''}"


def scan(timeout: float = 5.0, only_named: bool = True) -> list[BleDevice]:
    """Nearby BLE devices, NUS devices first, then strongest signal. Many
    phones and beacons advertise without a name; `only_named` drops those
    unless they advertise NUS."""
    require_bleak()
    from bleak import BleakScanner

    async def go():
        return await BleakScanner.discover(timeout=timeout, return_adv=True)

    found = asyncio.run(go())
    out = []
    for address, (dev, adv) in found.items():
        name = adv.local_name or dev.name or ""
        nus = NUS_SERVICE in [u.lower() for u in (adv.service_uuids or [])]
        if only_named and not name and not nus:
            continue
        out.append(BleDevice(address, name, adv.rssi, nus))
    out.sort(key=lambda d: (not d.nus, -(d.rssi if d.rssi is not None else -999)))
    return out


class BleStream:
    """Serial-like view of the NUS TX notifications of one device."""

    def __init__(self, address: str, connect_timeout: float = CONNECT_TIMEOUT_S, client_factory=None):
        self.address, self.connect_timeout = address, connect_timeout
        if client_factory is None:
            require_bleak()
            from bleak import BleakClient as client_factory
        self._factory = client_factory
        self._cond = threading.Condition()
        self._buf = bytearray()
        self.error: Exception | None = None
        self.mtu = 23
        self.notifications = 0
        self.bytes_rx = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._client = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main()),
                                        name="logmon-ble", daemon=True)

    # ---- connection ------------------------------------------------------------
    def open(self) -> "BleStream":
        """Connect and start notifications; raises ConnectionError on failure."""
        self._thread.start()
        if not self._ready.wait(self.connect_timeout + 5.0) or self.error is not None:
            err = self.error or TimeoutError(f"no BLE connection to {self.address}")
            self.close()
            raise ConnectionError(str(err) or type(err).__name__) from err
        return self

    async def _main(self):
        self._loop, self._stop = asyncio.get_running_loop(), asyncio.Event()
        try:
            client = self._factory(self.address, disconnected_callback=self._lost,
                                   timeout=self.connect_timeout)
            async with client:
                self._client = client
                await client.start_notify(NUS_TX, self._notified)
                self.mtu = int(getattr(client, "mtu_size", 23) or 23)
                self._ready.set()
                await self._stop.wait()
        except Exception as exc:
            self._fail(exc)
        finally:
            self._client = None
            self._fail(ConnectionError("BLE link closed"))
            self._ready.set()

    def _lost(self, _client=None):
        self._fail(ConnectionError("BLE link lost"))
        if self._stop is not None:
            self._stop.set()

    def _fail(self, exc: Exception):
        with self._cond:
            if self.error is None:
                self.error = exc
            self._cond.notify_all()

    def _notified(self, _sender, data: bytearray):
        with self._cond:
            self._buf += data
            self.notifications += 1
            self.bytes_rx += len(data)
            self._cond.notify_all()

    # ---- serial-like API ---------------------------------------------------------
    @property
    def in_waiting(self) -> int:
        with self._cond:
            return len(self._buf)

    def read(self, size: int = 1) -> bytes:
        """Up to `size` bytes; b"" after READ_TIMEOUT_S without data. Raises
        ConnectionError once the link is gone and the buffer is empty."""
        with self._cond:
            if not self._buf and self.error is None:
                self._cond.wait(READ_TIMEOUT_S)
            if self._buf:
                out = bytes(self._buf[:max(1, size)])
                del self._buf[:len(out)]
                return out
            if self.error is not None:
                raise ConnectionError(str(self.error))
        return b""

    def write(self, data: bytes) -> int:
        """Send to the NUS RX characteristic (write without response)."""
        if self._loop is None or self.error is not None:
            raise ConnectionError(str(self.error or "BLE not connected"))
        asyncio.run_coroutine_threadsafe(self._write(bytes(data)), self._loop).result(timeout=5.0)
        return len(data)

    async def _write(self, data: bytes):
        size = max(20, self.mtu - 3)
        for i in range(0, len(data), size):
            await self._client.write_gatt_char(NUS_RX, data[i:i + size], response=False)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        if self._loop is not None and self._stop is not None:
            try:
                self._loop.call_soon_threadsafe(self._stop.set)
            except RuntimeError:                       # loop already finished
                pass
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=5.0)


def open_ble(address: str, _baud: int = 0, **kwargs) -> BleStream:
    return BleStream(address, **kwargs).open()
