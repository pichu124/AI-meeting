"""Giữ máy không ngủ trong lúc họp (laptop gập nắp vẫn cần chỉnh riêng trong cài đặt nguồn)."""
from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


@contextlib.contextmanager
def keep_awake():
    proc = None
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)
        elif sys.platform == "darwin" and shutil.which("caffeinate"):
            proc = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
    except Exception:
        pass  # không giữ được thì thôi, không làm hỏng cuộc họp
    try:
        yield
    finally:
        try:
            if sys.platform == "win32":
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(_ES_CONTINUOUS)
            if proc:
                proc.terminate()
        except Exception:
            pass
