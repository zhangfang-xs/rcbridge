"""掛載本機已有的 MCP 服務（例如 Windows-MCP、Desktop Commander），通過遠控橋統一授權、確認和記日誌。

配置示例（host config.json 的 "mounts"）：
  {"name": "win", "command": "uvx", "args": ["windows-mcp"], "level": "input",
   "tool_levels": {"Shell": "exec"}}
暴露給智能體的工具名是 "win__原工具名"。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re

from .tools import Tool

log = logging.getLogger("rcontrol.mounts")


def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", s)


class MountedServer:
    def __init__(self, cfg: dict):
        self.name = _safe(cfg["name"])
        self.command = cfg["command"]
        self.args = [str(a) for a in cfg.get("args", [])]
        self.env = {str(k): str(v) for k, v in (cfg.get("env") or {}).items()}
        self.cwd = cfg.get("cwd") or None
        self.level = cfg.get("level", "mount")
        self.tool_levels = cfg.get("tool_levels", {})
        self.timeout = float(cfg.get("timeout_sec", 120))
        self.proc: asyncio.subprocess.Process | None = None
        self._next = 1
        self._waiters: dict[int, asyncio.Future] = {}
        self._reader: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self.tools: list[dict] = []
        self.error = ""

    async def start(self) -> None:
        env = os.environ.copy()
        env.update(self.env)
        self.proc = await asyncio.create_subprocess_exec(
            self.command, *self.args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, cwd=self.cwd, env=env, limit=64 * 1024 * 1024)
        self._reader = asyncio.create_task(self._read_loop())
        asyncio.create_task(self._drain_stderr())
        await self._request("initialize", {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "rcontrol-mount", "version": "0.1"}})
        await self._notify("notifications/initialized")
        res = await self._request("tools/list", {})
        self.tools = res.get("tools", [])
        self.error = ""
        log.info("已掛載 %s：%d 個工具", self.name, len(self.tools))

    async def _drain_stderr(self):
        assert self.proc and self.proc.stderr
        while True:
            line = await self.proc.stderr.readline()
            if not line:
                return
            log.debug("[%s] %s", self.name, line.decode("utf-8", "replace").rstrip())

    async def _read_loop(self):
        assert self.proc and self.proc.stdout
        try:
            while True:
                line = await self.proc.stdout.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict) and "id" in msg and ("result" in msg or "error" in msg):
                    fut = self._waiters.pop(msg["id"], None)
                    if fut and not fut.done():
                        fut.set_result(msg)
        finally:
            for fut in self._waiters.values():
                if not fut.done():
                    fut.set_exception(ConnectionError(f"掛載的服務 {self.name} 已退出"))
            self._waiters.clear()

    async def _send(self, obj: dict):
        assert self.proc and self.proc.stdin
        self.proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        await self.proc.stdin.drain()

    async def _notify(self, method: str, params: dict | None = None):
        await self._send({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})})

    async def _request(self, method: str, params: dict) -> dict:
        rid = self._next
        self._next += 1
        fut = asyncio.get_running_loop().create_future()
        self._waiters[rid] = fut
        await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        msg = await asyncio.wait_for(fut, self.timeout)
        if "error" in msg:
            raise RuntimeError(msg["error"].get("message", "未知錯誤"))
        return msg.get("result", {})

    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def call(self, tool: str, args: dict) -> dict:
        async with self._lock:
            if not self.alive():
                await self.start()
        return await self._request("tools/call", {"name": tool, "arguments": args})

    async def stop(self):
        if self.alive():
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except asyncio.TimeoutError:
                self.proc.kill()

    def as_tools(self) -> list[Tool]:
        out = []
        for t in self.tools:
            orig = t.get("name", "")
            exposed = f"{self.name}__{_safe(orig)}"[:64]

            async def fn(_orig=orig, **args):
                return await self.call(_orig, args)

            out.append(Tool(
                name=exposed,
                description=f"[掛載自 {self.name}] " + (t.get("description") or ""),
                input_schema=t.get("inputSchema") or {"type": "object", "properties": {}},
                level=self.tool_levels.get(orig, self.level),
                fn=fn, source=f"mount:{self.name}", blocking=False))
        return out
