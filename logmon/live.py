"""Live UART capture plus the narrowly scoped nRF54L15-DK reset control path.

The target UART is receive-only. The only bytes ever written to the port are
RESET_COMMAND, which the DK firmware turns into a pulse on its dedicated
active-low reset GPIO.
"""
from __future__ import annotations

import queue
import threading
import time
from datetime import datetime

from . import ble
from .parsing import LineSplitter
from .sink import RollFile

RESET_COMMAND = b"@DKCTL,RESET\r\n"
MANUAL_RESET_GUARD_S = 5.0


def require_pyserial():
    """Import pyserial or raise a clear error (instead of endless reconnects)."""
    try:
        import serial  # noqa: F401
        from serial.tools import list_ports  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("pyserial is not installed: run `pip install pyserial`") from exc


def require_transport(port: str | None) -> None:
    """The library the port needs: bleak for `ble:<address>`, else pyserial."""
    if ble.is_ble_port(port):
        ble.require_bleak()
    else:
        require_pyserial()


def list_serial_ports() -> list[tuple[str, str]]:
    require_pyserial()
    from serial.tools import list_ports
    return [(p.device, p.description) for p in list_ports.comports()]


def open_serial(port: str, baud: int):
    import serial
    s = serial.Serial()
    s.port, s.baudrate = port, baud
    s.bytesize, s.parity, s.stopbits = 8, "N", 1
    s.xonxoff = s.rtscts = s.dsrdtr = False
    s.timeout = 0.2
    s.dtr = False      # do not pulse control lines (some boards reset)
    s.rts = False
    s.open()
    return s


def open_port(port: str, baud: int):
    """A serial port, or a BLE device (Nordic UART Service) for `ble:<address>`."""
    if ble.is_ble_port(port):
        return ble.open_ble(ble.address_of(port))
    return open_serial(port, baud)


class LiveSession:
    """Reader thread: serial -> raw.log -> queue. Processor thread: queue -> engine."""

    def __init__(self, cfg, engine, port, baud=115200, reconnect=True, opener=open_port):
        self.cfg, self.eng, self.port, self.baud = cfg, engine, port, baud
        self.reconnect = reconnect
        self.opener = opener
        self.q: queue.Queue = queue.Queue(maxsize=20000)
        self.control_q: queue.Queue = queue.Queue(maxsize=8)
        self.stop_evt = threading.Event()
        self.dropped = 0
        self._drop_reported_at = -1e9
        self.auto_reset = cfg.auto_reset
        self.connected_at = None
        self.last_reset_at = -1e9
        self.resets_requested = 0
        self.raw = None
        if engine.sink and getattr(cfg, "forensic_log", False):
            self.raw = RollFile(engine.sink.dir / "raw.log", "", int(cfg.max_file_mb * 1e6))
        self.t_read = threading.Thread(target=self._read, name="logmon-reader", daemon=True)
        self.t_proc = threading.Thread(target=self._proc, name="logmon-processor", daemon=True)
        self._stopped = False

    def start(self):
        self.t_read.start()
        self.t_proc.start()

    def stop(self, end: bool = False):
        if self._stopped:
            return
        self.stop_evt.set()
        if self.t_read.is_alive():
            self.t_read.join(timeout=3)
        if self.t_read.is_alive():
            raise RuntimeError("Reader is still stopping; recording resources remain open")
        if self.t_proc.is_alive():
            self.t_proc.join(timeout=5)
        if self.t_proc.is_alive():
            raise RuntimeError("Queued records are still draining; recording resources remain open")
        if end:
            self.eng.finish(time.monotonic())
            self.eng.mark_stopped("ENDED")
            if self.eng.sink:
                self.eng.sink.set_state("ended")
        else:
            self.eng.pause(time.monotonic())
            self.eng.mark_stopped("PAUSED")
            if self.eng.sink:
                self.eng.sink.set_state("paused")
        if self.raw:
            self.raw.close()
        if self.eng.sink:
            self.eng.sink.close()
        self._stopped = True

    # ---- DK reset ---------------------------------------------------------
    def request_target_reset(self, reason="manual", now=None) -> bool:
        """Queue the DK reset command. Refused within 5 s of the previous one."""
        now = time.monotonic() if now is None else now
        if now - self.last_reset_at < MANUAL_RESET_GUARD_S:
            return False
        try:
            self.control_q.put_nowait((RESET_COMMAND, reason))
        except queue.Full:
            return False
        self.last_reset_at = now
        self.resets_requested += 1
        return True

    def silence_s(self, now=None) -> float | None:
        """Seconds since the target last proved it was alive, or None before
        the port opened. A boot change and our own reset restart the clock, so
        a rebooting target dumping crash evidence is never reset again, and a
        dead target is reset at most once per silence window."""
        if self.connected_at is None:
            return None
        now = time.monotonic() if now is None else now
        with self.eng.lock:
            marks = [self.eng.last_health_now, self.eng.last_boot_now]
        ref = max([m for m in marks if m is not None] + [self.connected_at, self.last_reset_at])
        return now - ref

    def consider_auto_reset(self, now=None) -> bool:
        if not self.auto_reset:
            return False
        silent = self.silence_s(now)
        if silent is None or silent < self.cfg.reset_on_silence_s:
            return False
        return self.request_target_reset("no MCU health record", now)

    def _write_controls(self, ser):
        while True:
            try:
                payload, reason = self.control_q.get_nowait()
            except queue.Empty:
                return
            ser.write(payload)
            ser.flush()
            with self.eng.lock:
                self.eng.last_target_reset_request_now = time.monotonic()
            self.eng.incident("TARGET_RESET_REQUESTED", time.monotonic(), "warn", reason=reason)

    # ---- threads ------------------------------------------------------------
    def _emit(self, line):
        mono = time.monotonic()
        wall = datetime.now(self.eng.tz)
        if self.raw:
            self.raw.write(f"{wall.isoformat(timespec='milliseconds')}\t{line}\n")
        try:
            self.q.put_nowait((line, mono, wall))
        except queue.Full:                         # never block the reader
            self.dropped += 1
            with self.eng.lock:
                self.eng.counts["host_dropped"] += 1
            if mono - self._drop_reported_at >= 10.0:
                self._drop_reported_at = mono
                self.eng.incident("HOST_QUEUE_OVERFLOW", mono, "high", dropped_total=self.dropped,
                                  note="line kept in raw.log but not analysed")

    def _read(self):
        last_flush = time.monotonic()
        while not self.stop_evt.is_set():
            try:
                ser = self.opener(self.port, self.baud)
            except Exception as exc:
                self.eng.set_serial_state(False, time.monotonic(), str(exc))
                if not self.reconnect:
                    return
                self.stop_evt.wait(1.0)
                continue
            self.eng.set_serial_state(True, time.monotonic())
            self.connected_at = time.monotonic()
            sp = LineSplitter()
            try:
                while not self.stop_evt.is_set():
                    data = ser.read(ser.in_waiting or 1)
                    for line in sp.feed(data):
                        self._emit(line)
                    self.consider_auto_reset()
                    self._write_controls(ser)
                    if self.raw and time.monotonic() - last_flush >= 1.0:
                        self.raw.flush()
                        last_flush = time.monotonic()
            except Exception as exc:                    # device removed
                self.eng.set_serial_state(False, time.monotonic(), str(exc))
            finally:
                try:
                    ser.close()
                except Exception:
                    pass
            if not self.reconnect:
                return
            self.stop_evt.wait(1.0)

    def _proc(self):
        while not (self.stop_evt.is_set() and not self.t_read.is_alive() and self.q.empty()):
            try:
                line, mono, wall = self.q.get(timeout=0.5)
            except queue.Empty:
                self.eng.tick(time.monotonic())
                continue
            self.eng.feed_line(line, mono, wall)      # never raises


class BridgeSession(LiveSession):
    """Receive raw NUS binary frames directly over BLE or via USB-UART."""

    def __init__(self, cfg, engine, port, baud=115200, reconnect=True, opener=open_port):
        super().__init__(cfg, engine, port, baud, reconnect, opener)
        self.bad_sample = max(1, int(getattr(cfg, "bridge_bad_sample", 10)))
        self.bad_seen = 0
        self.decoder = ble.StreamDecoder(self._handle_damaged)
        self._decoder_counts = (0, 0, 0, 0)
        self.auto_reset = False

    def stop(self, end: bool = False):
        super().stop(end=end)
        self.decoder.reset()

    def _emit_frame(self, packet, mono, wall):
        frame = packet["_frame"]
        if self.raw:
            self.raw.write(f"{wall.isoformat(timespec='milliseconds')}\t{frame.hex()}\n")
        try:
            self.q.put_nowait((packet, mono, wall))
        except queue.Full:
            self.dropped += 1
            with self.eng.lock:
                self.eng.counts["host_dropped"] += 1

    def _handle_damaged(self, event):
        """Count every damaged frame; retain only each configured Nth payload."""
        self.bad_seen += 1
        with self.eng.lock:
            self.eng.counts["bridge_bad_frames"] += 1
        if self.bad_seen % self.bad_sample:
            return
        mono, wall = time.monotonic(), datetime.now(self.eng.tz)
        event["bad_index"] = self.bad_seen
        if self.raw:
            self.raw.write(f"{wall.isoformat(timespec='milliseconds')}\tBAD:{event['status']}\t"
                           f"{event['frame'].hex()}\n")
        try:
            self.q.put_nowait((event, mono, wall))
        except queue.Full:
            self.dropped += 1
            with self.eng.lock:
                self.eng.counts["host_dropped"] += 1

    def _sync_decoder_counts(self):
        current = (self.decoder.bad_crc, self.decoder.bad_length,
                   self.decoder.truncated, self.decoder.discarded)
        with self.eng.lock:
            for key, new, old in zip(("bridge_bad_crc", "bridge_bad_length",
                                      "bridge_truncated", "bridge_discarded_bytes"),
                                     current, self._decoder_counts):
                self.eng.counts[key] += new - old
        self._decoder_counts = current

    def _read(self):
        last_flush = time.monotonic()
        while not self.stop_evt.is_set():
            try:
                ser = self.opener(self.port, self.baud)
            except Exception as exc:
                self.eng.set_serial_state(False, time.monotonic(), str(exc))
                if not self.reconnect:
                    return
                self.stop_evt.wait(1.0)
                continue
            self.decoder.reset()                 # never join frames across connections
            self.eng.set_serial_state(True, time.monotonic())
            self.connected_at = time.monotonic()
            try:
                while not self.stop_evt.is_set():
                    data = ser.read(ser.in_waiting or 1)
                    for packet in self.decoder.feed(data):
                        self._emit_frame(packet, time.monotonic(), datetime.now(self.eng.tz))
                    self._sync_decoder_counts()
                    if self.raw and time.monotonic() - last_flush >= 1.0:
                        self.raw.flush()
                        last_flush = time.monotonic()
            except Exception as exc:
                self.eng.set_serial_state(False, time.monotonic(), str(exc))
            finally:
                self.decoder.finish()
                self._sync_decoder_counts()
                try:
                    ser.close()
                except Exception:
                    pass
            if not self.reconnect:
                return
            self.stop_evt.wait(1.0)

    def _proc(self):
        while not (self.stop_evt.is_set() and not self.t_read.is_alive() and self.q.empty()):
            try:
                packet, mono, wall = self.q.get(timeout=0.5)
            except queue.Empty:
                self.eng.tick(time.monotonic())
                continue
            if "status" in packet and "frame" in packet:
                self.eng.feed_bridge_damaged(packet, mono, wall)
            else:
                self.eng.feed_bridge_frame(packet, mono, wall)


def session_type_for(port: str, bridge: bool = False):
    """Binary decoder for direct BLE and Bridge; text parser for plain UART."""
    return BridgeSession if bridge or ble.is_ble_port(port) else LiveSession
