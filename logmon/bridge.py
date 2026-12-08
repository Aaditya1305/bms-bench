"""Compatibility names for the BLE binary stream decoder."""
from .ble import BINARY_FRAME_SIZE as FRAME_SIZE
from .ble import BINARY_MAGIC as MAGIC
from .ble import StreamDecoder

__all__ = ("FRAME_SIZE", "MAGIC", "StreamDecoder")
