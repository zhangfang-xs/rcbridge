"""被控端：裝在要被控制的電腦上。

兩種接入方式可同時開啟：
  1) 直連：本機監聽 127.0.0.1:8765/mcp，給同一台電腦上（或經 EasyTier 內網）的智能體用。
  2) 中繼：主動用 WSS 連到你的中繼服務器（例如你的 ECS），手機等外網智能體經中繼控制這台電腦。
     被控端只往外連，不需要在路由器上開端口。
"""

from __future__ import annotations

import asyncio
import json
import logging
import platform
import socket
import ssl
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
from aiohttp import web

from . import __version__
from .approvals import ApprovalCenter
from .audit import AuditLog
from .config import WatchedJson, client_ssl_context, load_secrets, read_json, save_secrets, write_json
from .mcp import bearer, local_origin_ok, make_mcp_handler
from .mounts import MountedServer
from .policy import ASK, DENY, Policy, merged_policy
from .security import hash_token, new_id, new_token
from .tools import Tool, ToolError, builtin_tools, text
from .webui import setup_admin

log = logging.getLogger("rcontrol.host")

DEFAULT_PORT = 8765

# 電腦前的人能看見、能確認、能一鍵斷開。默認全部打開。
DEFAULT_CONSENT = {
    "enabled": True,
    # local：高危操作只能由電腦前的人確認（本機彈窗、本機命令行、本機管理頁），手機/中繼批准無效
    # any：電腦前的人和你的手機（中繼管理頁）都能確認，誰先點算誰
    "approver": "local",
    "popup": True,          # 高危操作彈窗
    "banner": True,         # 屏幕頂部「正在被遠程操作」提示條
    "tray": True,           # 任務欄托盤圖標（斷開 / 恢復 / 打開管理頁）
    "show_agent": False,    # 提示條和彈窗上是否寫出是哪個智能體在操作；默認不寫，只寫「正在被遠程操作」
    "banner_seconds": 20,   # 最後一次操作後提示條保留多久
    # 常駐：智能體開始操作後提示條一直顯示，直到遠控橋斷開（「斷開」按鈕、經中繼來的操作在中繼斷線時、被控端退出）
    "banner_sticky": True,   # 默認常駐：開始操作後一直顯示，到結束控制、斷開或斷線才消失
    # 每次開始遠程控制（每個智能體）都要電腦前的人在彈窗裡同意；同意後到結束控制、斷開或連接中斷為止不再問
    "session_approval": True,
}
# 操作方用完後調用：收起被控電腦上的紅色提示條，下次有操作時再出現。不暫停遠程控制，也不用重新配對。
END_CONTROL_TOOL = Tool(
    "end_control",
    "結束這次遠程控制：用完這台電腦後調用，被控電腦屏幕上的紅色提示條會收起，下次有操作時再出現。"
    "不會斷開遠控橋，也不用重新配對。",
    {"type": "object", "properties": {}, "required": []}, "read", None, title="結束控制")
# 「開始遠程控制」確認在確認中心裡用的名字（不是真正的工具）
START_CONTROL = "start_control"
# 有操作在等確認時，遠端不能用這些工具（防止智能體自己去點彈窗上的「批准」）
INPUT_TOOLS = {"mouse", "keyboard", "clipboard_set"}


def _platform_label() -> str:
    return f"{platform.system()} {platform.release()} / {socket.gethostname()}"


def is_loopback_url(url: str) -> bool:
    h = (urlparse(url).hostname or "").lower()
    return h in ("localhost", "127.0.0.1", "::1")


def init_host(home: Path, name: str, port: int = DEFAULT_PORT) -> dict:
    home.mkdir(parents=True, exist_ok=True)
    cfg_path = home / "config.json"
    cfg = read_json(cfg_path, {}) or {}
    cfg.setdefault("name", name)
    cfg.setdefault("listen_host", "127.0.0.1")
    cfg.setdefault("listen_port", port)
    cfg.setdefault("relay_url", "")
    cfg.setdefault("policy", {})
    cfg.setdefault("mounts", [])
    cfg.setdefault("local_consent", dict(DEFAULT_CONSENT))
    cfg.setdefault("paused", False)
    write_json(cfg_path, cfg, private=True)
    sec = load_secrets(home / "secrets.json")
    new_admin = None
    if not sec.get("admin_token"):
        new_admin = new_token("rcadm")
        sec["admin_token"] = new_admin
        sec["admin_token_hash"] = hash_token(new_admin)
        save_secrets(home / "secrets.json", sec)
    if not (home / "agents.json").exists():
        write_json(home / "agents.json", {"agents": []}, private=True)
    return {"config": cfg, "admin_token": new_admin}


def summarize_call(tool: str, args: dict) -> str:
    if tool == "run_command":
        s = f"命令（{args.get('shell', 'auto')}）：{args.get('command', '')}"
        if args.get("cwd"):
            s += f"\n目錄：{args['cwd']}"
        return s[:1500]
    if tool == "write_file":
        c = args.get("content") or ("<二進制內容>" if args.get("content_base64") else "")
        return f"寫入文件：{args.get('path')}（{args.get('mode', 'overwrite')}）\n內容開頭：{c[:300]}"
    if tool == "open_target":
        return f"打開：{args.get('target')}"
    s = json.dumps(args, ensure_ascii=False)
    return s[:1500]


def normalize_result(res) -> dict:
    if isinstance(res, dict) and "content" in res:
        return {"content": res.get("content") or [], "isError": bool(res.get("isError", False))}
    if isinstance(res, list):
        return {"content": res, "isError": False}
    if isinstance(res, str):
        return {"content": text(res), "isError": False}
    return {"content": text(json.dumps(res, ensure_ascii=False, default=str)), "isError": False}


def error_result(msg: str) -> dict:
    return {"content": text(msg), "isError": True}


class HostApp:
    mode = "host"

    def __init__(self, home: Path, gui: bool = True):
        self.home = home
        self._relay_task = None
        self._relay_sig_applied = None
        self.gui = gui
        self.ui = None  # LocalUI（有桌面時）
        self.last_activity: dict = {}
        self._sessions: set[tuple[str, str]] = set()   # 已經得到同意的遠程控制（來源, 智能體）
        self._session_waits: dict[tuple[str, str], asyncio.Task] = {}
        self._applied_paused: bool | None = None
        self.cfg_store = WatchedJson(home / "config.json", {})
        if not (home / "config.json").exists():
            raise SystemExit(f"還沒有初始化，請先運行：rcontrol host init（數據目錄 {home}）")
        self.secrets = load_secrets(home / "secrets.json")
        self.agents = WatchedJson(home / "agents.json", {"agents": []})
        self.audit = AuditLog(home / "audit")
        self.approvals = ApprovalCenter()
        self.approvals.listeners.append(self._on_approval_event)
        self.mounts: list[MountedServer] = []
        self.relay_ws: aiohttp.ClientWebSocketResponse | None = None
        self.relay_state = "未配置"
        self._stop = asyncio.Event()
        self._last_used_save = 0.0
        self._policy_mtime = None
        self._policy: Policy | None = None
        self.tools: dict[str, Tool] = {}
        self._build_tools()

    # ------------------------------------------------------------ 配置
    @property
    def cfg(self) -> dict:
        return self.cfg_store.data

    @property
    def name(self) -> str:
        return self.cfg.get("name") or socket.gethostname()

    @property
    def policy(self) -> Policy:
        self.cfg_store.reload()
        if self._policy is None or self._policy_mtime != self.cfg_store._mtime:
            self._policy = Policy(merged_policy(self.cfg.get("policy")), [self.home])
            self._policy_mtime = self.cfg_store._mtime
        return self._policy

    def _build_tools(self) -> None:
        tools = {t.name: t for t in builtin_tools(self.policy.p)}
        tools[END_CONTROL_TOOL.name] = END_CONTROL_TOOL
        for m in self.mounts:
            for t in m.as_tools():
                tools[t.name] = t
        self.tools = tools

    @property
    def consent(self) -> dict:
        c = dict(DEFAULT_CONSENT)
        c.update(self.cfg.get("local_consent") or {})
        if c.get("approver") not in ("local", "any"):
            c["approver"] = "local"
        return c

    @property
    def remote_can_approve(self) -> bool:
        c = self.consent
        return not c["enabled"] or c["approver"] == "any"

    @property
    def paused(self) -> bool:
        self.cfg_store.reload()
        return bool(self.cfg.get("paused"))

    def set_paused(self, paused: bool, by: str = "本機") -> None:
        """一鍵斷開 / 恢復。寫進 config.json，重啟後保持。"""
        self.cfg_store.reload()
        self.cfg_store.data["paused"] = bool(paused)
        self.cfg_store.save()
        self._pause_by = by
        self._apply_paused()

    def _apply_paused(self) -> None:
        p = self.paused
        if p == self._applied_paused:
            return
        first = self._applied_paused is None
        self._applied_paused = p
        by = getattr(self, "_pause_by", None) or "命令行或配置文件"
        self._pause_by = None
        if not first:
            self.audit.write(event="pause" if p else "resume", by=by, host=self.name)
            log.warning("%s遠程控制（%s）", "已斷開所有" if p else "已恢復", by)
        if p:
            self.end_sessions()
            for ap_id in list(self.approvals.pending):
                self.approvals.decide(ap_id, False, "電腦前的人斷開了遠程控制")
            ws = self.relay_ws
            if ws is not None and not ws.closed:
                async def _bye():
                    try:
                        await ws.send_json({"type": "bye", "reason": "paused"})
                    finally:
                        await ws.close()
                try:
                    asyncio.get_running_loop().create_task(_bye())
                except RuntimeError:
                    pass
            self.relay_state = "已暫停：電腦前的人斷開了遠程控制"
            self.last_activity = {}
        elif self.relay_state.startswith("已暫停"):
            self.relay_state = "恢復中"
        if self.ui:
            self.ui.notify("paused", p)

    async def _watch_config(self):
        """命令行或別的進程改了 config.json（例如 rcontrol host pause）也立即生效。"""
        while not self._stop.is_set():
            for fn in (self._apply_paused, self._check_relay_change):
                try:
                    fn()
                except Exception as e:  # pragma: no cover
                    log.warning("watch config (%s): %r", fn.__name__, e)
            try:
                await asyncio.wait_for(self._stop.wait(), 1.0)
            except asyncio.TimeoutError:
                pass

    def _relay_sig(self) -> tuple:
        return (self.cfg.get("relay_url"), self.cfg.get("relay_host_id"))

    def _check_relay_change(self) -> None:
        """重新配對（例如用配對窗口）後不用重啟：換新的中繼憑證重新連接。"""
        sig = self._relay_sig()
        if getattr(self, "_relay_task", None) is None or sig == self._relay_sig_applied:
            return
        self._relay_sig_applied = sig
        self.secrets = load_secrets(self.home / "secrets.json")
        log.info("中繼配對有變化，重新連接：%s", sig[0])
        self._relay_task.cancel()
        self._relay_task = asyncio.create_task(self.relay_loop())

    def tool_list(self) -> list[dict]:
        return [t.to_mcp() for t in self.tools.values()]

    # ------------------------------------------------------------ 執行
    async def execute(self, agent: dict, name: str, args: dict) -> dict:
        args = dict(args)
        args.pop("computer", None)
        started = time.monotonic()
        base = {"agent": agent.get("name"), "agent_id": agent.get("id"), "via": agent.get("via"),
                "host": self.name, "tool": name, "arguments": args}
        if name == END_CONTROL_TOOL.name:
            self.end_control(by=str(agent.get("name") or "智能體"), via=agent.get("via"))
            return {"content": text("已結束這次遠程控制：被控電腦上的紅色提示條已收起，下次有操作時會再出現。"
                                    "遠控橋沒有斷開，也不用重新配對。"), "isError": False}
        if self.paused:
            self.audit.write(**base, decision="denied", reason="paused", ok=False)
            return error_result("電腦前的人已斷開遠程控制，現在不能操作。請不要重試，等對方恢復後再說。")
        tool = self.tools.get(name)
        if tool is None:
            self.audit.write(**base, decision="unknown_tool", ok=False)
            return error_result(f"沒有這個工具：{name}")
        denied = await self._ensure_session(agent, base)
        if denied is not None:
            return denied
        if self.consent["enabled"] and self.approvals.pending and \
                (name in INPUT_TOOLS or tool.source != "builtin"):
            self.audit.write(**base, decision="denied", reason="input_locked", ok=False)
            return error_result("有操作正在等電腦前的人確認，確認完之前不能操作鼠標、鍵盤和剪貼板。")
        self.last_activity = {"agent": agent.get("name") or "智能體", "tool": name, "ts": time.time(),
                              "via": agent.get("via")}
        if self.ui:
            self.ui.notify("activity", dict(self.last_activity))
        policy = self.policy
        decision, reason = policy.decide(tool, args, agent)
        if decision == DENY:
            self.audit.write(**base, decision="denied", reason=reason, ok=False)
            return error_result(f"已拒絕：{reason}")
        decided = "allowed"
        if decision == ASK:
            timeout = float(policy.p.get("approval_timeout_sec", 120))
            approved, by = await self.approvals.request(
                agent, name, summarize_call(name, args), _short_args(args), reason, timeout, host=self.name)
            if not approved:
                why = "等待確認超時，已自動拒絕" if by == "timeout" else f"用戶拒絕了這個操作（{by}）"
                self.audit.write(**base, decision="rejected" if by != "timeout" else "timeout", ok=False)
                return error_result(why + "。請不要反覆重試同一個操作。")
            decided = f"approved_by:{by}"
        try:
            if tool.blocking:
                cap = float(policy.p.get("command_timeout_sec", 120)) + 60
                res = await asyncio.wait_for(asyncio.to_thread(tool.fn, **args), cap)
            else:
                res = await tool.fn(**args)
            out = normalize_result(res)
            err = None
        except TypeError as e:
            out, err = error_result(f"參數錯誤：{e}"), str(e)
        except ToolError as e:
            out, err = error_result(str(e)), str(e)
        except asyncio.TimeoutError:
            out, err = error_result("執行超時"), "timeout"
        except Exception as e:
            out, err = error_result(f"執行失敗：{type(e).__name__}: {e}"), f"{type(e).__name__}: {e}"
        self.audit.write(**base, decision=decided, ok=not out["isError"], error=err,
                         ms=int((time.monotonic() - started) * 1000))
        return out

    # ------------------------------------------------------------ 本機智能體授權（直連模式）
    def auth_local_agent(self, token: str, url_form: bool = False) -> dict | None:
        if not token:
            return None
        h = hash_token(token)
        for a in self.agents.data.get("agents", []):
            if a.get("token_hash") == h and not a.get("revoked"):
                if url_form and not a.get("url_token"):
                    return None
                a["last_used"] = time.time()
                if time.time() - self._last_used_save > 60:
                    self._last_used_save = time.time()
                    self.agents.save()
                return {"id": a["id"], "name": a["name"], "via": "local"}
        return None

    def create_local_agent(self, name: str, url_token: bool = False) -> dict:
        token = new_token("rca")
        agent = {"id": new_id("ag"), "name": name, "token_hash": hash_token(token),
                 "created": time.time(), "revoked": False, "url_token": url_token}
        self.agents.data.setdefault("agents", []).append(agent)
        self.agents.save()
        return {"token": token, "agent": agent, **self.local_urls(token if url_token else None)}

    def local_urls(self, url_token: str | None = None) -> dict:
        host = self.cfg.get("listen_host", "127.0.0.1")
        shown = "127.0.0.1" if host in ("0.0.0.0", "::") else host
        scheme = "https" if self.cfg.get("tls_cert") else "http"
        base = f"{scheme}://{shown}:{self.cfg.get('listen_port', DEFAULT_PORT)}"
        d = {"mcp_url": base + "/mcp", "rest_url": base + "/api/v1"}
        if url_token:
            d["mcp_url_with_token"] = base + f"/mcp/k/{url_token}"
        return d

    # ------------------------------------------------------------ 管理頁接口
    def admin_token_hash(self) -> str:
        return self.secrets.get("admin_token_hash", "")

    def admin_state(self) -> dict:
        agents = [{k: v for k, v in a.items() if k != "token_hash"} for a in self.agents.data.get("agents", [])]
        return {"host_name": self.name, "relay": self.relay_state, "agents": agents,
                "approvals": self.approvals.list(), "audit": self.audit.tail(60),
                "blocked_agents": self.policy.p.get("blocked_agents", []),
                "paused": self.paused, "consent": self.consent}

    # ------------------------------------------------------------ 每次控制前要同意
    @staticmethod
    def _session_key(agent: dict) -> tuple[str, str]:
        return (str(agent.get("via") or ""), str(agent.get("id") or agent.get("name") or ""))

    def end_sessions(self, via: str | None = None) -> None:
        """結束已同意的遠程控制，下次控制要重新同意。via 給定時只結束這個來源的（例如中繼斷線）。"""
        if via is None:
            self._sessions.clear()
        else:
            self._sessions = {k for k in self._sessions if k[0] != via}

    async def _ask_session(self, agent: dict, key: tuple[str, str]) -> tuple[bool, str]:
        timeout = float(self.policy.p.get("approval_timeout_sec", 120))
        summary = ("同意後，這次遠程控制期間的操作不再逐個詢問（高危操作仍按設置確認）。\n"
                   "對方結束控制、你按「斷開」或連接中斷後，下次控制要重新同意。")
        approved, by = await self.approvals.request(agent, START_CONTROL, summary, {},
                                                    "每次開始遠程控制都要你同意", timeout, host=self.name)
        if approved and self.consent.get("session_approval", True) and not self.paused:
            self._sessions.add(key)
            self.audit.write(event="session_start", agent=agent.get("name"), via=agent.get("via"),
                             host=self.name, by=by)
        return approved, by

    async def _ensure_session(self, agent: dict, base: dict) -> dict | None:
        """要求每次控制前同意時，沒同意過的智能體先在被控電腦上彈窗。返回 None 表示可以繼續。"""
        c = self.consent
        if not (c["enabled"] and c.get("session_approval", True)):
            return None
        key = self._session_key(agent)
        if key in self._sessions:
            return None
        task = self._session_waits.get(key)
        if task is None:
            task = asyncio.get_running_loop().create_task(self._ask_session(agent, key))
            self._session_waits[key] = task
            task.add_done_callback(lambda t, k=key: self._session_waits.pop(k, None))
        approved, by = await asyncio.shield(task)
        if approved and key in self._sessions:
            return None
        if approved:  # 剛同意就被斷開或改了設置
            return error_result("遠程控制已結束，請稍後重新發起。")
        self.audit.write(**base, decision="session_rejected" if by != "timeout" else "session_timeout", ok=False)
        if by == "timeout":
            return error_result("電腦前的人沒有及時同意這次遠程控制，已自動拒絕。請不要反覆重試，先和對方說好再控制。")
        return error_result(f"電腦前的人拒絕了這次遠程控制（{by}）。請不要重試，等對方同意後再說。")

    def end_control(self, by: str = "本機", via: str | None = None) -> None:
        """操作方結束這次遠程控制：清掉最近操作記錄，屏幕上的提示條收起，下次控制要重新同意（在等確認的請求不受影響）。"""
        self.last_activity = {}
        self.end_sessions()
        self.audit.write(event="end_control", by=by, via=via, host=self.name)
        if self.ui:
            self.ui.notify("activity", {})

    def admin_pause(self, paused: bool, by: str) -> None:
        self.set_paused(paused, by)

    def admin_create_agent(self, name: str, hosts: list[str], url_token: bool) -> dict:
        r = self.create_local_agent(name, url_token)
        return {"token": r["token"], "mcp_url": r["mcp_url"], "mcp_url_with_token": r.get("mcp_url_with_token")}

    def admin_revoke(self, kind: str, ident: str) -> bool:
        if kind != "agent":
            return False
        for a in self.agents.data.get("agents", []):
            if ident in (a["id"], a["name"]) and not a.get("revoked"):
                a["revoked"] = True
                a["revoked_at"] = time.time()
                self.agents.save()
                return True
        return False

    def admin_decide(self, approval_id: str, approved: bool, by: str) -> bool:
        return self.approvals.decide(approval_id, approved, by)

    def admin_pair_code(self, name: str) -> dict:
        raise ValueError("配對碼在中繼上生成")

    # ------------------------------------------------------------ 本機 HTTP 服務
    def build_app(self) -> web.Application:
        app = web.Application(client_max_size=64 * 1024 * 1024)

        async def authenticate(request):
            return self.auth_local_agent(bearer(request), url_form=not request.headers.get("Authorization"))

        async def list_tools(agent):
            return self.tool_list() + [LIST_COMPUTERS_TOOL]

        async def call_tool(agent, name, args):
            if name == "list_computers":
                return {"content": text(f"直連模式，只有這一台：{self.name}（{_platform_label()}）"),
                        "isError": False}
            return await self.execute(agent, name, args)

        bind = self.cfg.get("listen_host", "127.0.0.1")
        origin_ok = local_origin_ok if bind in ("127.0.0.1", "localhost", "::1") else (lambda o: False)
        h = make_mcp_handler(authenticate, list_tools, call_tool, "rcontrol-host", origin_ok)
        app.router.add_route("*", "/mcp", h)
        app.router.add_route("*", "/mcp/k/{url_token}", h)
        add_rest_api(app, authenticate, list_tools, call_tool)
        setup_admin(app, self)

        async def health(request):
            return web.json_response({"ok": True, "name": self.name, "version": __version__,
                                      "relay": self.relay_state})
        app.router.add_get("/healthz", health)
        return app

    # ------------------------------------------------------------ 中繼連接
    async def _on_approval_event(self, kind: str, payload: dict):
        ws = self.relay_ws
        if ws is None or ws.closed:
            return
        if kind == "request":
            await ws.send_json({"type": "approval_request",
                                "approval": {**payload, "remote_can_approve": self.remote_can_approve}})
        elif kind == "closed":
            await ws.send_json({"type": "approval_closed", "approval_id": payload["id"]})

    async def _handle_relay_call(self, ws, msg: dict):
        agent = dict(msg.get("agent") or {})
        agent["via"] = "relay"
        try:
            res = await self.execute(agent, str(msg.get("tool")), msg.get("arguments") or {})
        except Exception as e:
            res = error_result(f"被控端內部錯誤：{e}")
        if not ws.closed:
            await ws.send_json({"type": "result", "id": msg.get("id"), "result": res})

    async def relay_loop(self):
        relay_url = (self.cfg.get("relay_url") or "").rstrip("/")
        token = self.secrets.get("host_token")
        if not relay_url or not token:
            self.relay_state = "未配對中繼（只用直連）"
            return
        if not relay_url.startswith("https://") and not is_loopback_url(relay_url) \
                and not self.cfg.get("allow_insecure_relay"):
            self.relay_state = "中繼地址必須是 https://"
            log.error("中繼地址必須用 https://（全程加密），當前：%s", relay_url)
            return
        ws_url = "ws" + relay_url[4:] + "/ws/host"
        ssl_ctx = client_ssl_context(self.cfg.get("relay_ca_file") or None) \
            if relay_url.startswith("https://") else None
        backoff = 1.0
        revoked = False
        async with aiohttp.ClientSession() as session:
            while not self._stop.is_set():
                if self.paused:
                    self.relay_state = "已暫停：電腦前的人斷開了遠程控制"
                    try:
                        await asyncio.wait_for(self._stop.wait(), 1.0)
                    except asyncio.TimeoutError:
                        pass
                    backoff = 1.0
                    continue
                try:
                    self.relay_state = "連接中"
                    async with session.ws_connect(ws_url, headers={"Authorization": f"Bearer {token}"},
                                                  heartbeat=25, max_msg_size=64 * 1024 * 1024,
                                                  ssl=ssl_ctx if ssl_ctx else False) as ws:
                        self.relay_ws = ws
                        self.relay_state = "已連接中繼"
                        log.info("已連接中繼 %s", relay_url)
                        backoff = 1.0
                        await ws.send_json({"type": "hello", "name": self.name, "version": __version__,
                                            "platform": _platform_label(), "tools": self.tool_list()})
                        for ap in self.approvals.list():
                            await ws.send_json({"type": "approval_request", "approval": {
                                **ap, "remote_can_approve": self.remote_can_approve}})
                        async for m in ws:
                            if m.type != aiohttp.WSMsgType.TEXT:
                                if m.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSE):
                                    break
                                continue
                            try:
                                msg = json.loads(m.data)
                            except ValueError:
                                continue
                            t = msg.get("type")
                            if t == "call":
                                asyncio.create_task(self._handle_relay_call(ws, msg))
                            elif t == "approval_decision":
                                if not self.remote_can_approve:
                                    log.warning("忽略中繼發來的確認：這台電腦設置為只能在本機確認")
                                    self.audit.write(event="remote_decision_ignored", host=self.name,
                                                     approval_id=str(msg.get("approval_id")))
                                    continue
                                self.approvals.decide(str(msg.get("approval_id")), bool(msg.get("approved")),
                                                      str(msg.get("by") or "中繼管理頁"))
                            elif t == "end_control":
                                self.end_control(by=str(msg.get("by") or "中繼管理頁"), via="relay")
                            elif t == "revoked":
                                log.warning("中繼已撤銷這台電腦的授權，停止連接中繼（重新配對後會自動連上）")
                                self.relay_state = "已被中繼撤銷，重新配對後恢復"
                                revoked = True
                                break
                except aiohttp.WSServerHandshakeError as e:
                    if e.status in (401, 403):
                        self.relay_state = "中繼拒絕：令牌無效或已撤銷"
                        log.error("中繼拒絕連接（%s），5 分鐘後重試", e.status)
                        backoff = 300
                    else:
                        log.warning("連接中繼失敗：%s", e)
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
                    log.warning("連接中繼失敗：%s", e)
                finally:
                    self.relay_ws = None
                    # 和中繼短暫斷線重連不結束遠程控制，也不收起提示條：
                    # 已同意的控制只在對方按「斷開」、操作方 end_control 或被控端重啟時才結束。
                if self._stop.is_set() or revoked:
                    break
                if self.paused:
                    continue
                if not self.relay_state.startswith("中繼拒絕"):
                    self.relay_state = f"已斷開，{int(backoff)} 秒後重連"
                try:
                    await asyncio.wait_for(self._stop.wait(), backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2, 60) if backoff < 300 else backoff

    # ------------------------------------------------------------ 啟動
    async def start_mounts(self):
        for mc in self.cfg.get("mounts", []):
            if mc.get("enabled", True) is False:
                continue
            m = MountedServer(mc)
            try:
                await m.start()
                self.mounts.append(m)
            except Exception as e:
                log.error("掛載 %s 失敗：%s", mc.get("name"), e)
        self._build_tools()

    async def run(self):
        await self.start_mounts()
        app = self.build_app()
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        host = self.cfg.get("listen_host", "127.0.0.1")
        port = int(self.cfg.get("listen_port", DEFAULT_PORT))
        ssl_ctx = None
        if self.cfg.get("tls_cert") and self.cfg.get("tls_key"):
            ssl_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            ssl_ctx.load_cert_chain(self.cfg["tls_cert"], self.cfg["tls_key"])
        elif host not in ("127.0.0.1", "localhost", "::1"):
            log.warning("本機接口監聽在 %s 且沒有 TLS：只應在 EasyTier 等加密內網中這樣用", host)
        site = web.TCPSite(runner, host, port, ssl_context=ssl_ctx)
        await site.start()
        log.info("被控端「%s」已啟動：本機接口 %s，管理頁 %s/admin", self.name,
                 self.local_urls()["mcp_url"], self.local_urls()["mcp_url"].rsplit("/", 1)[0])
        self._applied_paused = None
        self._apply_paused()
        self._platform_startup_checks()
        watch_task = asyncio.create_task(self._watch_config())
        self._relay_sig_applied = self._relay_sig()
        self._relay_task = asyncio.create_task(self.relay_loop())
        if self.gui and self.consent["enabled"]:
            try:
                from .localui import LocalUI
                ui = LocalUI(self, asyncio.get_running_loop())
                if ui.start():
                    self.ui = ui
            except Exception as e:
                log.warning("本機提示界面沒有啟動（%s）：高危操作仍可用 rcontrol host approvals 確認", e)
        try:
            await self._stop.wait()
        finally:
            if self.ui:
                self.ui.close()
                self.ui = None
            watch_task.cancel()
            self._relay_task.cancel()
            for m in self.mounts:
                await m.stop()
            await runner.cleanup()

    def stop(self):
        self._stop.set()

    def _platform_startup_checks(self) -> None:
        """macOS：沒有屏幕錄製 / 輔助功能權限就請系統彈請求（一天最多一次）；Linux：Wayland 時記一條提醒。"""
        try:
            from . import osinfo
            if osinfo.IS_MAC and self.gui:
                import threading
                threading.Thread(target=lambda: log.info("macOS 權限：%s",
                                                         osinfo.mac_request_permissions_once(self.home)),
                                 name="rc-macperm", daemon=True).start()
            elif osinfo.is_wayland():
                log.warning("Wayland 桌面：%s", osinfo.WAYLAND_INPUT_HINT)
        except Exception as e:  # pragma: no cover
            log.debug("平台檢查失敗：%s", e)


LIST_COMPUTERS_TOOL = {
    "name": "list_computers",
    "title": "在線電腦",
    "description": "列出你可以控制的電腦和在線狀態。其他工具用 computer 參數指定電腦（只有一台時可省略）。",
    "inputSchema": {"type": "object", "properties": {}, "required": []},
    "annotations": {"readOnlyHint": True},
}


def _short_args(args: dict) -> dict:
    out = {}
    for k, v in args.items():
        if k == "content_base64":
            out[k] = "<二進制內容>"
        elif isinstance(v, str) and len(v) > 500:
            out[k] = v[:500] + "…"
        else:
            out[k] = v
    return out


def add_rest_api(app: web.Application, authenticate, list_tools, call_tool):
    """給不支持 MCP 的智能體：GET /api/v1/tools，POST /api/v1/call。"""

    async def tools_h(request):
        agent = await authenticate(request)
        if agent is None:
            return web.json_response({"error": "未授權"}, status=401)
        return web.json_response({"tools": await list_tools(agent)},
                                 dumps=lambda o: json.dumps(o, ensure_ascii=False))

    async def call_h(request):
        agent = await authenticate(request)
        if agent is None:
            return web.json_response({"error": "未授權"}, status=401)
        try:
            body = await request.json()
            tool = body["tool"]
            args = body.get("arguments") or {}
            if body.get("computer"):
                args = {**args, "computer": body["computer"]}
        except Exception:
            return web.json_response({"error": "請求格式：{\"tool\": 名稱, \"arguments\": {...}, \"computer\": 可選}"},
                                     status=400)
        res = await call_tool(agent, tool, args)
        return web.json_response(res, dumps=lambda o: json.dumps(o, ensure_ascii=False))

    app.router.add_get("/api/v1/tools", tools_h)
    app.router.add_post("/api/v1/call", call_h)


def setup_logging(home: Path, verbose: bool = False):
    (home / "logs").mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.FileHandler(home / "logs" / "rcontrol.log", encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
