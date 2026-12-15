"""中繼：部署在你自己的服務器（例如阿里雲 ECS），讓手機等外網智能體控制家裡/公司的電腦。

- 被控端用 WSS 主動連進來（/ws/host），所以電腦那邊不用開端口。
- 智能體用 MCP（/mcp）或 REST（/api/v1）調用，帶自己的令牌，只能控制被授權的電腦。
- 對外請放在 Caddy/Nginx 後面用 HTTPS（見 deploy/），或直接配置 tls_cert/tls_key。
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import ssl
import time
from pathlib import Path

from aiohttp import WSMsgType, web

from . import __version__
from .audit import AuditLog
from .config import WatchedJson, load_secrets, read_json, save_secrets, write_json
from .host import LIST_COMPUTERS_TOOL, add_rest_api
from .mcp import bearer, make_mcp_handler
from .security import (RateLimiter, hash_token, new_id, new_pairing_code, new_token,
                       normalize_code)
from .tools import text
from .webui import client_ip, setup_admin

log = logging.getLogger("rcontrol.relay")

DEFAULT_PORT = 8770
PAIR_TTL = 600
CALL_TIMEOUT = 900  # 含等待你確認的時間


def init_relay(home: Path, listen_host: str = "127.0.0.1", port: int = DEFAULT_PORT,
               public_url: str = "") -> dict:
    home.mkdir(parents=True, exist_ok=True)
    cfg = read_json(home / "config.json", {}) or {}
    cfg.setdefault("listen_host", listen_host)
    cfg.setdefault("listen_port", port)
    if public_url:
        cfg["public_url"] = public_url.rstrip("/")
    cfg.setdefault("public_url", f"http://127.0.0.1:{port}")
    write_json(home / "config.json", cfg, private=True)
    if not (home / "store.json").exists():
        write_json(home / "store.json", {"hosts": [], "agents": [], "pair_codes": []}, private=True)
    sec = load_secrets(home / "secrets.json")
    new_admin = None
    if not sec.get("admin_token_hash"):
        new_admin = new_token("rcadm")
        sec["admin_token_hash"] = hash_token(new_admin)
        save_secrets(home / "secrets.json", sec)
    return {"config": cfg, "admin_token": new_admin}


class HostConn:
    def __init__(self, ws: web.WebSocketResponse, host: dict):
        self.ws = ws
        self.host = host
        self.info: dict = {}
        self.tools: list[dict] = []
        self.pending: dict[str, asyncio.Future] = {}


class Relay:
    mode = "relay"

    def __init__(self, home: Path):
        if not (home / "config.json").exists():
            raise SystemExit(f"還沒有初始化，請先運行：rcontrol relay init（數據目錄 {home}）")
        self.home = home
        self.cfg = read_json(home / "config.json", {})
        self.secrets = load_secrets(home / "secrets.json")
        self.store = WatchedJson(home / "store.json", {"hosts": [], "agents": [], "pair_codes": []})
        self.audit = AuditLog(home / "audit")
        self.conns: dict[str, HostConn] = {}
        self.approvals: dict[str, dict] = {}  # approval_id -> {"host_id", "approval"}
        self.offline_reason: dict[str, str] = {}  # host_id -> 為什麼離線
        self.pair_limiter = RateLimiter(limit=10, window=600)
        self.auth_limiter = RateLimiter(limit=30, window=60)
        self._stop = asyncio.Event()

    @property
    def public_url(self) -> str:
        return self.cfg.get("public_url", "").rstrip("/")

    # ------------------------------------------------------------ 授權數據
    def hosts(self) -> list[dict]:
        return self.store.data.setdefault("hosts", [])

    def agents(self) -> list[dict]:
        return self.store.data.setdefault("agents", [])

    def find_host(self, ident: str) -> dict | None:
        for h in self.hosts():
            if not h.get("revoked") and ident in (h["id"], h["name"]):
                return h
        return None

    def create_pair_code(self, name: str) -> dict:
        code = new_pairing_code()
        exp = time.time() + PAIR_TTL
        codes = [c for c in self.store.data.setdefault("pair_codes", []) if c["expires"] > time.time() and not c.get("used")]
        codes.append({"code_hash": hash_token(code), "name": name, "expires": exp})
        self.store.data["pair_codes"] = codes
        self.store.save()
        return {"code": code, "expires": exp,
                "command": f'rcontrol host pair --relay {self.public_url} --code {code}'}

    def create_agent(self, name: str, hosts: list[str], url_token: bool = False) -> dict:
        if any(a["name"] == name and not a.get("revoked") for a in self.agents()):
            raise ValueError(f"已有同名智能體：{name}（先撤銷或換個名字）")
        token = new_token("rca")
        agent = {"id": new_id("ag"), "name": name, "token_hash": hash_token(token), "hosts": hosts or ["*"],
                 "created": time.time(), "revoked": False, "url_token": url_token}
        self.agents().append(agent)
        self.store.save()
        out = {"token": token, "agent": {k: v for k, v in agent.items() if k != "token_hash"},
               "mcp_url": self.public_url + "/mcp", "rest_url": self.public_url + "/api/v1"}
        if url_token:
            out["mcp_url_with_token"] = self.public_url + f"/mcp/k/{token}"
        return out

    def revoke(self, kind: str, ident: str) -> bool:
        items = self.hosts() if kind == "host" else self.agents() if kind == "agent" else []
        for it in items:
            if ident in (it["id"], it["name"]) and not it.get("revoked"):
                it["revoked"] = True
                it["revoked_at"] = time.time()
                self.store.save()
                if kind == "host":
                    try:
                        asyncio.get_running_loop().create_task(self._kick_host(it["id"]))
                    except RuntimeError:  # 命令行裡運行：由運行中的中繼在 2 秒內踢下線
                        pass
                return True
        return False

    async def _kick_host(self, host_id: str):
        c = self.conns.get(host_id)
        if c and not c.ws.closed:
            try:
                await c.ws.send_json({"type": "revoked"})
            except Exception:
                pass
            await c.ws.close()

    def auth_agent(self, request: web.Request) -> dict | None:
        ip = client_ip(request)
        if self.auth_limiter.blocked(ip):
            return None
        tok = bearer(request)
        if not tok:
            return None
        url_form = not request.headers.get("Authorization")
        h = hash_token(tok)
        for a in self.agents():
            if a.get("token_hash") == h and not a.get("revoked"):
                if url_form and not a.get("url_token"):
                    return None
                a["last_used"] = time.time()
                return {"id": a["id"], "name": a["name"], "hosts": a.get("hosts", ["*"])}
        self.auth_limiter.fail(ip)
        return None

    def allowed_hosts(self, agent: dict) -> list[dict]:
        allow = set(agent.get("hosts", ["*"]))
        return [h for h in self.hosts() if not h.get("revoked")
                and ("*" in allow or h["id"] in allow or h["name"] in allow)]

    # ------------------------------------------------------------ 智能體接口
    async def list_tools(self, agent: dict) -> list[dict]:
        hosts = self.allowed_hosts(agent)
        online = [self.conns[h["id"]] for h in hosts if h["id"] in self.conns]
        names = [h["name"] for h in hosts]
        merged: dict[str, dict] = {}
        for c in online:
            for t in c.tools:
                merged.setdefault(t["name"], t)
        out = [LIST_COMPUTERS_TOOL]
        for t in merged.values():
            t = json.loads(json.dumps(t))
            schema = t.setdefault("inputSchema", {"type": "object", "properties": {}})
            props = schema.setdefault("properties", {})
            props["computer"] = {"type": "string", "description": "要操作的電腦名稱（只有一台在線時可省略）",
                                 **({"enum": names} if names else {})}
            out.append(t)
        return out

    async def call_tool(self, agent: dict, name: str, args: dict) -> dict:
        hosts = self.allowed_hosts(agent)
        if name == "list_computers":
            lines = []
            for h in hosts:
                c = self.conns.get(h["id"])
                why = self.offline_reason.get(h["id"])
                state = f"在線 · {c.info.get('platform', '')}" if c else ("離線（" + why + "）" if why else "離線")
                lines.append(f"- {h['name']}：{state}")
            return {"content": text("你可以控制的電腦：\n" + ("\n".join(lines) or "（沒有）")), "isError": False}
        args = dict(args)
        want = args.pop("computer", None)
        if want:
            target = next((h for h in hosts if want in (h["name"], h["id"])), None)
            if target is None:
                return {"content": text(f"沒有權限控制「{want}」，或這台電腦不存在。"), "isError": True}
        else:
            online = [h for h in hosts if h["id"] in self.conns]
            if len(online) == 1:
                target = online[0]
            elif not online:
                whys = [f"{h['name']}：{self.offline_reason[h['id']]}" for h in hosts if h["id"] in self.offline_reason]
                return {"content": text("你可以控制的電腦目前都不在線。" + ("（" + "；".join(whys) + "）" if whys else "")),
                        "isError": True}
            else:
                return {"content": text("有多台電腦在線，請用 computer 參數指定："
                                        + "、".join(h["name"] for h in online)), "isError": True}
        conn = self.conns.get(target["id"])
        if conn is None:
            why = self.offline_reason.get(target["id"])
            msg = f"「{target['name']}」不在線" + (f"：{why}。請不要重試，等對方恢復。" if why else "。")
            return {"content": text(msg), "isError": True}
        if not any(t["name"] == name for t in conn.tools):
            return {"content": text(f"「{target['name']}」上沒有工具 {name}"), "isError": True}
        call_id = secrets.token_hex(8)
        fut = asyncio.get_running_loop().create_future()
        conn.pending[call_id] = fut
        started = time.monotonic()
        try:
            await conn.ws.send_json({"type": "call", "id": call_id, "tool": name, "arguments": args,
                                     "agent": {"id": agent["id"], "name": agent["name"]}})
            res = await asyncio.wait_for(fut, CALL_TIMEOUT)
        except asyncio.TimeoutError:
            res = {"content": text("被控端沒有及時回應"), "isError": True}
        except ConnectionError as e:
            res = {"content": text(str(e)), "isError": True}
        finally:
            conn.pending.pop(call_id, None)
        self.audit.write(agent=agent["name"], agent_id=agent["id"], host=target["name"], tool=name,
                         arguments=args, ok=not res.get("isError"), ms=int((time.monotonic() - started) * 1000))
        return res

    # ------------------------------------------------------------ 被控端接口
    async def pair_handler(self, request: web.Request) -> web.Response:
        ip = client_ip(request)
        if self.pair_limiter.blocked(ip):
            return web.json_response({"error": "嘗試次數過多，請稍後再試"}, status=429)
        try:
            body = await request.json()
            code = normalize_code(str(body["code"]))
        except Exception:
            return web.json_response({"error": "請求格式錯誤"}, status=400)
        h = hash_token(code)
        now = time.time()
        for c in self.store.data.get("pair_codes", []):
            if c["code_hash"] == h and not c.get("used") and c["expires"] > now:
                c["used"] = True
                name = str(body.get("name") or c.get("name") or "電腦").strip()[:40]
                base = name
                n = 2
                while self.find_host(name):
                    name = f"{base}-{n}"
                    n += 1
                token = new_token("rch")
                host = {"id": new_id("pc"), "name": name, "token_hash": hash_token(token),
                        "platform": str(body.get("platform", ""))[:120], "created": now, "revoked": False}
                self.hosts().append(host)
                self.store.save()
                self.audit.write(event="host_paired", host=name, agent="-")
                return web.json_response({"host_id": host["id"], "host_name": name, "host_token": token,
                                          "relay_version": __version__})
        self.pair_limiter.fail(ip)
        return web.json_response({"error": "配對碼無效或已過期"}, status=403)

    async def host_ws(self, request: web.Request) -> web.StreamResponse:
        ip = client_ip(request)
        if self.auth_limiter.blocked(ip):
            return web.Response(status=429)
        tok = bearer(request)
        h = hash_token(tok) if tok else ""
        host = next((x for x in self.hosts() if x.get("token_hash") == h and not x.get("revoked")), None)
        if host is None:
            self.auth_limiter.fail(ip)
            return web.Response(status=401, text="unauthorized")
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=64 * 1024 * 1024)
        await ws.prepare(request)
        old = self.conns.get(host["id"])
        if old:
            await old.ws.close()
        conn = HostConn(ws, host)
        self.conns[host["id"]] = conn
        self.offline_reason.pop(host["id"], None)
        log.info("被控端上線：%s (%s)", host["name"], ip)
        try:
            async for m in ws:
                if m.type != WSMsgType.TEXT:
                    continue
                try:
                    msg = json.loads(m.data)
                except ValueError:
                    continue
                t = msg.get("type")
                if t == "hello":
                    conn.info = {"platform": msg.get("platform", ""), "version": msg.get("version", ""),
                                 "name": msg.get("name", "")}
                    conn.tools = [x for x in msg.get("tools", []) if isinstance(x, dict) and "name" in x]
                    host["platform"] = conn.info["platform"]
                elif t == "tools":
                    conn.tools = [x for x in msg.get("tools", []) if isinstance(x, dict) and "name" in x]
                elif t == "result":
                    fut = conn.pending.get(str(msg.get("id")))
                    if fut and not fut.done():
                        res = msg.get("result") or {}
                        fut.set_result({"content": res.get("content", []), "isError": bool(res.get("isError"))})
                elif t == "approval_request":
                    ap = msg.get("approval") or {}
                    if ap.get("id"):
                        ap["host"] = host["name"]
                        self.approvals[str(ap["id"])] = {"host_id": host["id"], "approval": ap}
                elif t == "approval_closed":
                    self.approvals.pop(str(msg.get("approval_id")), None)
                elif t == "bye":
                    conn.info["bye"] = str(msg.get("reason") or "")
        finally:
            if self.conns.get(host["id"]) is conn:
                del self.conns[host["id"]]
                if conn.info.get("bye") == "paused":
                    self.offline_reason[host["id"]] = "電腦前的人斷開了遠程控制"
                else:
                    self.offline_reason.pop(host["id"], None)
            for fut in conn.pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError(f"「{host['name']}」連接中斷"))
            for k in [k for k, v in self.approvals.items() if v["host_id"] == host["id"]]:
                self.approvals.pop(k, None)
            log.info("被控端下線：%s", host["name"])
        return ws

    # ------------------------------------------------------------ 管理頁接口
    def admin_token_hash(self) -> str:
        return self.secrets.get("admin_token_hash", "")

    def admin_state(self) -> dict:
        hosts = [{"id": h["id"], "name": h["name"], "platform": h.get("platform", ""), "revoked": h.get("revoked"),
                  "online": h["id"] in self.conns, "offline_reason": self.offline_reason.get(h["id"], "")}
                 for h in self.hosts()]
        agents = [{k: v for k, v in a.items() if k != "token_hash"} for a in self.agents()]
        return {"hosts": hosts, "agents": agents, "approvals": [v["approval"] for v in self.approvals.values()],
                "audit": self.audit.tail(60), "public_url": self.public_url}

    def admin_create_agent(self, name: str, hosts: list[str], url_token: bool) -> dict:
        r = self.create_agent(name, hosts, url_token)
        return {k: r.get(k) for k in ("token", "mcp_url", "mcp_url_with_token", "rest_url")}

    def admin_revoke(self, kind: str, ident: str) -> bool:
        return self.revoke(kind, ident)

    def admin_end_control(self, ident: str, by: str = "中繼管理頁") -> bool:
        """讓被控電腦收起紅色提示條（結束這次遠程控制），不撤銷、不斷開。"""
        h = next((x for x in self.hosts() if ident in (x["id"], x["name"]) and not x.get("revoked")), None)
        conn = self.conns.get(h["id"]) if h else None
        if conn is None or conn.ws.closed:
            raise ValueError("這台電腦不在線，提示條會在它和中繼斷開時自動收起。")
        asyncio.get_running_loop().create_task(conn.ws.send_json({"type": "end_control", "by": by}))
        self.audit.write(event="end_control", by=by, host=h["name"])
        return True

    def admin_decide(self, approval_id: str, approved: bool, by: str) -> bool:
        item = self.approvals.get(approval_id)
        if not item:
            return False
        if item["approval"].get("remote_can_approve") is False:
            raise ValueError("這台電腦設置為只能由電腦前的人確認，請讓對方在電腦上的彈窗裡批准或拒絕。")
        conn = self.conns.get(item["host_id"])
        if not conn:
            return False
        asyncio.get_running_loop().create_task(conn.ws.send_json(
            {"type": "approval_decision", "approval_id": approval_id, "approved": approved, "by": by}))
        self.approvals.pop(approval_id, None)
        return True

    def admin_pair_code(self, name: str) -> dict:
        return self.create_pair_code(name or "電腦")

    # ------------------------------------------------------------ 服務
    def build_app(self) -> web.Application:
        app = web.Application(client_max_size=64 * 1024 * 1024)

        async def authenticate(request):
            return self.auth_agent(request)

        h = make_mcp_handler(authenticate, self.list_tools, self.call_tool, "rcontrol-relay", lambda o: False)
        app.router.add_route("*", "/mcp", h)
        app.router.add_route("*", "/mcp/k/{url_token}", h)
        add_rest_api(app, authenticate, self.list_tools, self.call_tool)
        app.router.add_post("/api/v1/pair/host", self.pair_handler)
        app.router.add_get("/ws/host", self.host_ws)
        setup_admin(app, self)

        async def health(request):
            return web.json_response({"ok": True, "version": __version__, "online_hosts": len(self.conns)})

        app.router.add_get("/healthz", health)
        return app

    async def _watch_store(self):
        """命令行改了授權（撤銷等），運行中的中繼 2 秒內生效。"""
        while not self._stop.is_set():
            await asyncio.sleep(2)
            if self.store.reload():
                for hid, c in list(self.conns.items()):
                    h = next((x for x in self.hosts() if x["id"] == hid), None)
                    if h is None or h.get("revoked"):
                        await self._kick_host(hid)

    async def run(self):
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
            log.warning("中繼監聽在 %s 但沒有 TLS！對外必須用 HTTPS（放在 Caddy 後面或配置證書）", host)
        site = web.TCPSite(runner, host, port, ssl_context=ssl_ctx)
        await site.start()
        log.info("中繼已啟動：%s:%s，對外地址 %s", host, port, self.public_url)
        watcher = asyncio.create_task(self._watch_store())
        try:
            await self._stop.wait()
        finally:
            watcher.cancel()
            await runner.cleanup()

    def stop(self):
        self._stop.set()
