"""MCP（Model Context Protocol）服務端：Streamable HTTP 傳輸，JSON 回應模式。

Claude Code、Codex、Claude Desktop（經 stdio 橋）、Hermes 等支持 MCP 的智能體都能直接接入。
不支持 MCP 的智能體可以用 /api/v1 的普通 HTTP 接口。
"""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable

from aiohttp import web

from . import __version__

SUPPORTED_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]

INSTRUCTIONS = (
    "這是 RC Bridge（遠控橋），用來操作用戶自己授權的電腦。"
    "先調用 list_computers 看有哪些電腦在線（直連模式只有一台）。"
    "截圖後點擊時，若座標取自截圖圖片，請給 mouse 傳 from_screenshot=true。"
    "寫文件、執行命令、打開程序默認需要確認（通常由電腦前的人在彈窗裡批准），調用會等待，被拒絕時不要反覆重試。"
    "等確認期間不能操作鼠標鍵盤；如果提示電腦前的人已斷開遠程控制，停止操作，等對方恢復。"
    "不要嘗試讀取密鑰、.ssh、.env 等受保護文件。"
)

ListTools = Callable[[dict], Awaitable[list[dict]]]
CallTool = Callable[[dict, str, dict], Awaitable[dict]]


def _err(id_: Any, code: int, msg: str) -> dict:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": msg}}


async def handle_message(msg: Any, agent: dict, list_tools: ListTools, call_tool: CallTool,
                         server_name: str) -> dict | None:
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _err(None, -32600, "Invalid Request")
    method = msg.get("method")
    id_ = msg.get("id")
    is_notification = "id" not in msg
    params = msg.get("params") or {}
    if method is None:  # 客戶端發來的 response，忽略
        return None
    if is_notification:
        return None
    try:
        if method == "initialize":
            want = params.get("protocolVersion")
            ver = want if want in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[1]
            result = {
                "protocolVersion": ver,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": server_name, "title": "RC Bridge 遠控橋", "version": __version__},
                "instructions": INSTRUCTIONS,
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": await list_tools(agent)}
        elif method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str):
                return _err(id_, -32602, "缺少工具名稱")
            args = params.get("arguments") or {}
            if not isinstance(args, dict):
                return _err(id_, -32602, "arguments 必須是對象")
            result = await call_tool(agent, name, args)
        elif method in ("resources/list", "prompts/list"):
            result = {method.split("/")[0]: []}
        else:
            return _err(id_, -32601, f"不支持的方法：{method}")
    except Exception as e:  # 不把內部堆棧給出去
        return _err(id_, -32603, f"內部錯誤：{type(e).__name__}: {e}")
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def make_mcp_handler(authenticate: Callable[[web.Request], Awaitable[dict | None]],
                     list_tools: ListTools, call_tool: CallTool, server_name: str,
                     allowed_origins: Callable[[str], bool]):
    async def handler(request: web.Request) -> web.StreamResponse:
        origin = request.headers.get("Origin")
        if origin and not allowed_origins(origin):
            return web.json_response(_err(None, -32000, "Origin 不允許"), status=403)
        if request.method != "POST":
            # 不提供服務端推送流
            return web.Response(status=405, headers={"Allow": "POST"})
        agent = await authenticate(request)
        if agent is None:
            return web.json_response(_err(None, -32001, "未授權：令牌無效或已撤銷"), status=401,
                                     headers={"WWW-Authenticate": 'Bearer realm="rcontrol"'})
        try:
            body = await request.json(loads=json.loads)
        except Exception:
            return web.json_response(_err(None, -32700, "Parse error"), status=400)
        if isinstance(body, list):
            out = [r for r in [await handle_message(m, agent, list_tools, call_tool, server_name)
                               for m in body] if r is not None]
            if not out:
                return web.Response(status=202)
            return web.json_response(out, dumps=lambda o: json.dumps(o, ensure_ascii=False))
        resp = await handle_message(body, agent, list_tools, call_tool, server_name)
        if resp is None:
            return web.Response(status=202)
        return web.json_response(resp, dumps=lambda o: json.dumps(o, ensure_ascii=False))

    return handler


def local_origin_ok(origin: str) -> bool:
    """防 DNS 重綁定：瀏覽器網頁不能偷偷調用本機接口。"""
    from urllib.parse import urlparse
    host = (urlparse(origin).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1")


def bearer(request: web.Request) -> str:
    h = request.headers.get("Authorization", "")
    if h.lower().startswith("bearer "):
        return h[7:].strip()
    return request.match_info.get("url_token", "")
