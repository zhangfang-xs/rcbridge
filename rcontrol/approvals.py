"""待確認的高危操作。智能體的調用會在這裡等待，直到你批准、拒絕或超時。"""

from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable


@dataclass
class Approval:
    id: str
    agent: dict
    tool: str
    summary: str
    arguments: dict
    reason: str
    host: str = ""
    created: float = field(default_factory=time.time)
    expires: float = 0.0
    future: asyncio.Future | None = None
    decided_by: str = ""

    def public(self) -> dict:
        return {"id": self.id, "agent": self.agent, "tool": self.tool, "summary": self.summary,
                "arguments": self.arguments, "reason": self.reason, "host": self.host,
                "created": self.created, "expires": self.expires}


Listener = Callable[[str, dict], Awaitable[None] | None]


class ApprovalCenter:
    def __init__(self):
        self.pending: dict[str, Approval] = {}
        self.listeners: list[Listener] = []

    async def _emit(self, kind: str, payload: dict) -> None:
        for fn in list(self.listeners):
            try:
                r = fn(kind, payload)
                if asyncio.iscoroutine(r):
                    await r
            except Exception:
                pass

    async def request(self, agent: dict, tool: str, summary: str, arguments: dict, reason: str,
                      timeout: float, host: str = "") -> tuple[bool, str]:
        loop = asyncio.get_running_loop()
        ap = Approval(id="ap_" + secrets.token_hex(5), agent=agent, tool=tool, summary=summary,
                      arguments=arguments, reason=reason, host=host, expires=time.time() + timeout,
                      future=loop.create_future())
        self.pending[ap.id] = ap
        await self._emit("request", ap.public())
        try:
            approved = await asyncio.wait_for(asyncio.shield(ap.future), timeout)
            return approved, ap.decided_by or "未知"
        except asyncio.TimeoutError:
            return False, "timeout"
        finally:
            self.pending.pop(ap.id, None)
            await self._emit("closed", {"id": ap.id})

    def decide(self, approval_id: str, approved: bool, by: str) -> bool:
        ap = self.pending.get(approval_id)
        if not ap or not ap.future or ap.future.done():
            return False
        ap.decided_by = by
        ap.future.set_result(bool(approved))
        return True

    def list(self) -> list[dict]:
        return [a.public() for a in self.pending.values()]
