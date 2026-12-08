"""Kênh log hoạt động: in ra terminal và giữ một bộ đệm trong RAM để giao diện web hiển thị trực tiếp."""
from __future__ import annotations

import collections
import threading
from datetime import datetime
from pathlib import Path

_lock = threading.Lock()
_buffers: dict[str, collections.deque] = {}
_seq = 0


def emit(workspace: Path | str, line: str) -> None:
    global _seq
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        print(line.encode("ascii", "replace").decode(), flush=True)
    with _lock:
        _seq += 1
        buf = _buffers.setdefault(str(Path(workspace).resolve()), collections.deque(maxlen=1500))
        buf.append({"seq": _seq, "ts": datetime.now().strftime("%H:%M:%S"), "line": line})


def since(workspace: Path | str, after: int) -> list[dict]:
    with _lock:
        buf = _buffers.get(str(Path(workspace).resolve()), ())
        return [e for e in buf if e["seq"] > after]
