"""Read-only pointer state; no native subclass or Python window-procedure callback."""
import ctypes
import os


def primary_button_down():
    """Only used while a resize is pending; idle windows need no polling."""
    if os.name != 'nt':
        return False
    try:
        user = ctypes.windll.user32
        user.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user.GetAsyncKeyState.restype = ctypes.c_short
        user.GetSystemMetrics.argtypes = [ctypes.c_int]
        user.GetSystemMetrics.restype = ctypes.c_int
        key = 0x02 if user.GetSystemMetrics(23) else 0x01  # swapped primary button
        return bool(user.GetAsyncKeyState(key) & 0x8000)
    except (OSError, AttributeError):
        return False
