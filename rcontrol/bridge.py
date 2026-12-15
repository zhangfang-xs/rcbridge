"""stdio ↔ HTTP 橋：給只支持本地命令方式（stdio）接入 MCP 的智能體用，例如 Claude Desktop。

用法：rcontrol bridge --url https://你的中繼/mcp   （令牌放在環境變量 RCONTROL_TOKEN）
"""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request

from .config import client_ssl_context


def run_bridge(url: str, token: str, timeout: float = 960) -> None:
    out_lock = threading.Lock()
    ctx = client_ssl_context() if url.startswith("https://") else None
    stdout = sys.stdout.buffer

    def emit(obj) -> None:
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        with out_lock:
            stdout.write(data)
            stdout.flush()

    def handle(line: bytes) -> None:
        try:
            msg = json.loads(line)
        except ValueError:
            emit({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            return
        req = urllib.request.Request(url, data=line, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
                body = r.read()
                if r.status == 202 or not body:
                    return
                emit(json.loads(body))
        except urllib.error.HTTPError as e:
            if isinstance(msg, dict) and "id" in msg:
                try:
                    emit(json.loads(e.read()))
                except Exception:
                    emit({"jsonrpc": "2.0", "id": msg.get("id"),
                          "error": {"code": -32000, "message": f"HTTP {e.code}"}})
        except Exception as e:
            if isinstance(msg, dict) and "id" in msg:
                emit({"jsonrpc": "2.0", "id": msg.get("id"),
                      "error": {"code": -32000, "message": f"連不上遠控橋：{e}"}})

    threads: list[threading.Thread] = []
    for raw in sys.stdin.buffer:
        line = raw.strip()
        if not line:
            continue
        th = threading.Thread(target=handle, args=(line,), daemon=True)
        th.start()
        threads = [t for t in threads if t.is_alive()] + [th]
    for th in threads:  # 輸入結束後等未完成的請求回來
        th.join(timeout)


def main_bridge(url: str, token_env: str) -> None:
    token = os.environ.get(token_env, "")
    if not token:
        print(f"缺少令牌：請設置環境變量 {token_env}", file=sys.stderr)
        sys.exit(2)
    run_bridge(url, token)
