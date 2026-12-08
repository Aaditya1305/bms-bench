"""Windows tray notifications for serious conditions, rate-limited."""
from __future__ import annotations

import time

from PySide6 import QtGui, QtWidgets

NOTIFY_TYPES = {
    "MCU_UART_UNRESPONSIVE": "The MCU stopped sending health records",
    "MCU_UPTIME_RESET_SUSPECTED": "The target MCU likely reset",
    "SERIAL_DISCONNECTED": "The serial port was lost",
    "BOOT_CHANGE": "The target rebooted",
    "MAIN_PATH_STALLED": "The main control path stalled",
    "SAMPLER_STALLED": "The battery sampler stalled",
    "PROCESSING_ERROR": "logmon could not process a line",
    "HOST_QUEUE_OVERFLOW": "logmon fell behind the serial stream",
    "TARGET_RESET_REQUESTED": "A DK reset was sent",
}
MIN_INTERVAL_S = 300.0


class Notifier:
    def __init__(self, parent, icon: QtGui.QIcon, enabled: bool = True):
        self.enabled = enabled
        self.last: dict[str, float] = {}
        self.tray = None
        if QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QtWidgets.QSystemTrayIcon(icon, parent)
            self.tray.setToolTip("logmon")
            self.tray.show()

    def due(self, kind: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if now - self.last.get(kind, -1e18) < MIN_INTERVAL_S:
            return False
        self.last[kind] = now
        return True

    def notify(self, kind: str, title: str, text: str, critical: bool = True) -> bool:
        if not self.enabled or not self.due(kind):
            return False
        if self.tray is not None:
            icon = QtWidgets.QSystemTrayIcon.Critical if critical else QtWidgets.QSystemTrayIcon.Information
            self.tray.showMessage(title, text, icon, 8000)
        return True

    def incidents(self, items) -> None:
        for inc in items:
            typ = inc.get("type")
            if typ in NOTIFY_TYPES:
                detail = inc.get("detail") or {}
                if typ == "MCU_UART_UNRESPONSIVE":
                    text = (f"No valid MCU_HEALTH_V1 for {detail.get('gap_s', '?')} s. "
                            f"Last MCU uptime: {detail.get('last_good_uptime_ms', '?')} ms; "
                            f"MCU log: {detail.get('last_good_mcu_log_time_s', '?')} s.")
                elif typ == "MCU_UPTIME_RESET_SUSPECTED":
                    text = (f"MCU uptime changed from {detail.get('previous_uptime_ms', '?')} to "
                            f"{detail.get('new_uptime_ms', '?')} ms. "
                            f"Reset command seen: {detail.get('reset_command_seen', False)}.")
                else:
                    text = f"{typ} · boot {inc.get('boot_id')} · {str(detail)[:120]}"
                self.notify(typ, f"logmon: {NOTIFY_TYPES[typ]}",
                            text,
                            inc.get("severity") == "high")
