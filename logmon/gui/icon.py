"""The logmon icon, drawn in code so the window, taskbar and installer share
one source (packaging/make_icon.py writes logmon.ico from it)."""
from __future__ import annotations

import struct

from PySide6 import QtCore, QtGui

SIZES = (16, 24, 32, 48, 64, 128, 256)


def render_icon(size: int) -> QtGui.QImage:
    """A rounded accent tile with a battery and a pulse line."""
    img = QtGui.QImage(size, size, QtGui.QImage.Format_ARGB32_Premultiplied)
    img.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(img)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    s = size / 64.0
    p.setPen(QtCore.Qt.NoPen)
    p.setBrush(QtGui.QColor("#0a74b9"))
    p.drawRoundedRect(QtCore.QRectF(2 * s, 2 * s, 60 * s, 60 * s), 14 * s, 14 * s)
    pen = QtGui.QPen(QtGui.QColor("#ffffff"), max(1.0, 3.2 * s))
    pen.setJoinStyle(QtCore.Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(QtCore.Qt.NoBrush)
    p.drawRoundedRect(QtCore.QRectF(10 * s, 20 * s, 38 * s, 24 * s), 4 * s, 4 * s)
    p.setBrush(QtGui.QColor("#ffffff"))
    p.setPen(QtCore.Qt.NoPen)
    p.drawRoundedRect(QtCore.QRectF(49 * s, 27 * s, 5 * s, 10 * s), 1.5 * s, 1.5 * s)
    p.setBrush(QtGui.QColor("#4ade80"))
    p.drawRoundedRect(QtCore.QRectF(14 * s, 24 * s, 21 * s, 16 * s), 2 * s, 2 * s)
    if size >= 32:
        line = QtGui.QPen(QtGui.QColor("#ffffff"), max(1.0, 2.2 * s))
        line.setCapStyle(QtCore.Qt.RoundCap)
        line.setJoinStyle(QtCore.Qt.RoundJoin)
        p.setPen(line)
        path = QtGui.QPainterPath(QtCore.QPointF(12 * s, 52 * s))
        for x, y in ((22, 52), (26, 46), (31, 57), (35, 49), (52, 49)):
            path.lineTo(x * s, y * s)
        p.drawPath(path)
    p.end()
    return img


def app_icon() -> QtGui.QIcon:
    icon = QtGui.QIcon()
    for n in SIZES:
        icon.addPixmap(QtGui.QPixmap.fromImage(render_icon(n)))
    return icon


def png_bytes(img: QtGui.QImage) -> bytes:
    buf = QtCore.QBuffer()
    buf.open(QtCore.QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def ico_bytes(sizes=SIZES) -> bytes:
    """A Windows .ico with PNG-compressed images (Vista and later)."""
    images = [png_bytes(render_icon(n)) for n in sizes]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, data = b"", b""
    for n, png in zip(sizes, images):
        dim = 0 if n >= 256 else n
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset + len(data))
        data += png
    return header + entries + data
