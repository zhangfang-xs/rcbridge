"""操作日誌：每次調用一行 JSON，按月分文件。參數裡的長內容會截斷，不記錄寫入文件的全文。"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

_MAX_FIELD = 300


def _summarize(value: Any, depth: int = 0) -> Any:
    if isinstance(value, str):
        return value if len(value) <= _MAX_FIELD else value[:_MAX_FIELD] + f"…(共 {len(value)} 字)"
    if isinstance(value, dict) and depth < 3:
        return {k: ("<已省略>" if k in ("content_base64", "token") else _summarize(v, depth + 1))
                for k, v in value.items()}
    if isinstance(value, list) and depth < 3:
        return [_summarize(v, depth + 1) for v in value[:20]]
    return value


class AuditLog:
    def __init__(self, directory: Path):
        self.dir = directory
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.recent: deque = deque(maxlen=200)

    def write(self, **event: Any) -> dict:
        event = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **event}
        if "arguments" in event:
            event["arguments"] = _summarize(event["arguments"])
        line = json.dumps(event, ensure_ascii=False)
        path = self.dir / f"audit-{time.strftime('%Y-%m')}.jsonl"
        with self._lock:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            self.recent.append(event)
        return event

    def tail(self, n: int = 50) -> list[dict]:
        if len(self.recent) < n:
            files = sorted(self.dir.glob("audit-*.jsonl"))
            lines: list[str] = []
            for p in reversed(files[-2:]):
                try:
                    lines = p.read_text(encoding="utf-8").splitlines() + lines
                except OSError:
                    pass
                if len(lines) >= n:
                    break
            out = []
            for ln in lines[-n:]:
                try:
                    out.append(json.loads(ln))
                except ValueError:
                    pass
            return out
        return list(self.recent)[-n:]
