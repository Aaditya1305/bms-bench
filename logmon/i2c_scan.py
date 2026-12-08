"""Read-only I2C bus scan: which addresses answer, and which of them is a MAX17332.

Probing is one-byte *reads* (no register pointer or data is written, unlike
SMBus quick-write scans). Identification writes a single register pointer and
reads DevName (0x021, expect 0x4130), so it is only done at the BMS candidate
addresses (the four configurable MAX17332 primary addresses), never at
unknown devices.
"""
from __future__ import annotations

import ctypes
import fcntl
import glob
import os
import re
from dataclasses import dataclass

from .max17332 import (ADDRESS_PAIRS, DEVICE_NAME, I2C_M_RD, I2C_RDWR, I2C_RETRIES,
                       I2C_TIMEOUT, PRIMARY_ADDRESSES, BY_NAME, I2CError, LinuxI2CBus,
                       _Msg, _RdwrData)

FIRST, LAST = 0x03, 0x77
DEFAULT_CANDIDATES = PRIMARY_ADDRESSES


@dataclass
class Hit:
    bus: int
    address: int
    bms: bool = False
    note: str = ""

    @property
    def label(self) -> str:
        return f"0x{self.address:02X}" + (f"  {self.note}" if self.note else "")


def list_buses() -> list[int]:
    out = []
    for path in glob.glob("/dev/i2c-[0-9]*"):
        m = re.fullmatch(r"/dev/i2c-(\d+)", path)
        if m:
            out.append(int(m.group(1)))
    return sorted(out)


def _open(bus: int, timeout_s: float):
    fd = os.open(f"/dev/i2c-{bus}", os.O_RDWR | os.O_CLOEXEC)
    fcntl.ioctl(fd, I2C_TIMEOUT, max(1, round(timeout_s * 100)))
    fcntl.ioctl(fd, I2C_RETRIES, 0)
    return fd


def probe(fd: int, address: int) -> bool:
    """True when a device acknowledges a one-byte read at `address`."""
    buf = (ctypes.c_uint8 * 1)()
    msg = (_Msg * 1)(_Msg(address, I2C_M_RD, 1, ctypes.cast(buf, ctypes.c_void_p)))
    try:
        fcntl.ioctl(fd, I2C_RDWR, bytes(_RdwrData(msg, 1)))
        return True
    except OSError:
        return False


def is_max17332(bus: int, address: int, timeout_s: float = 0.25) -> bool:
    try:
        with LinuxI2CBus(bus, address, timeout_s) as b:
            return b.read_word_le(BY_NAME["DevName"].addr) == DEVICE_NAME
    except (I2CError, OSError, ValueError):
        return False


def scan_bus(bus: int, candidates=DEFAULT_CANDIDATES, timeout_s: float = 0.1) -> list[Hit]:
    """Answering addresses on one bus, in address order. Raises OSError when the bus cannot be opened."""
    fd = _open(bus, timeout_s)
    try:
        present = [a for a in range(FIRST, LAST + 1) if probe(fd, a)]
    finally:
        os.close(fd)
    hits = [Hit(bus, a) for a in present]
    for h in hits:
        if h.address in candidates and is_max17332(bus, h.address):
            sid = next(sid for sid, pair in ADDRESS_PAIRS.items() if pair[0] == h.address)
            h.bms, h.note = True, f"MAX17332 (BMS, I2CSid {sid})"
    return hits


def scan_all(buses=None, candidates=DEFAULT_CANDIDATES) -> tuple[list[Hit], dict[int, str]]:
    """Scan several buses; returns (hits, {bus: error}) so one bad bus does not hide the rest."""
    hits, errors = [], {}
    for bus in (list_buses() if buses is None else buses):
        try:
            hits.extend(scan_bus(bus, candidates))
        except OSError as exc:
            errors[bus] = str(exc)
    return hits, errors
