"""端到端驗收：中繼 + 被控端 + 智能體（MCP / REST / stdio 橋）+ 確認 + 撤銷 + 掛載。

運行：python tests/test_e2e.py   （只需要 aiohttp）
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import aiohttp  # noqa: E402

from rcontrol.cli import main as cli_main  # noqa: E402
from rcontrol.config import load_secrets, read_json, write_json  # noqa: E402
from rcontrol.host import HostApp, init_host  # noqa: E402
from rcontrol.relay import Relay, init_relay  # noqa: E402

PASSED: list[str] = []


def ok(name: str, cond: bool, detail=""):
    if not cond:
        raise AssertionError(f"失敗：{name} {detail}")
    PASSED.append(name)
    print(f"  ✓ {name}")


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class MCP:
    def __init__(self, session, url, token=None):
        self.s, self.url, self.token, self.n = session, url, token, 0

    async def rpc(self, method, params=None, expect_status=200):
        self.n += 1
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        async with self.s.post(self.url, json={"jsonrpc": "2.0", "id": self.n, "method": method,
                                               "params": params or {}}, headers=h) as r:
            if r.status != expect_status:
                raise AssertionError(f"{method} 期望 {expect_status} 得到 {r.status}: {await r.text()}")
            return await r.json()

    async def call(self, name, args=None):
        r = await self.rpc("tools/call", {"name": name, "arguments": args or {}})
        res = r["result"]
        txt = "\n".join(c.get("text", "") for c in res["content"] if c["type"] == "text")
        return res, txt


async def wait_for(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = cond()
        if v:
            return v
        await asyncio.sleep(0.05)
    raise AssertionError("等待超時")


FAKE_MCP = r'''
import sys, json
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m: continue
    if m["method"] == "initialize":
        r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}
    elif m["method"] == "tools/list":
        r = {"tools": [{"name": "echo", "description": "回聲", "inputSchema": {"type": "object", "properties": {"msg": {"type": "string"}}}}]}
    elif m["method"] == "tools/call":
        r = {"content": [{"type": "text", "text": "echo:" + m["params"]["arguments"].get("msg", "")}]}
    else:
        r = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}) + "\n"); sys.stdout.flush()
'''


async def main():
    tmp = Path(tempfile.mkdtemp(prefix="rc-test-"))
    relay_home, host_home, work = tmp / "relay", tmp / "host", tmp / "work"
    work.mkdir()
    (work / "hello.txt").write_text("你好，遠控橋", encoding="utf-8")
    (work / ".ssh").mkdir()
    (work / ".ssh" / "id_rsa").write_text("PRIVATE", encoding="utf-8")
    fake = tmp / "fake_mcp.py"
    fake.write_text(FAKE_MCP, encoding="utf-8")

    relay_port, host_port = free_port(), free_port()
    print("1. 初始化與配對")
    r = init_relay(relay_home, "127.0.0.1", relay_port, f"http://127.0.0.1:{relay_port}")
    relay_admin = r["admin_token"]
    ok("中繼生成管理令牌", relay_admin.startswith("rcadm_"))
    h = init_host(host_home, "test-pc", host_port)
    host_admin = h["admin_token"]
    cfg = read_json(host_home / "config.json")
    cfg["policy"] = {"approval_timeout_sec": 3, "allow_roots": [],
                     "levels": {"write": "ask", "exec": "ask", "launch": "ask", "mount": "ask"}}  # 本節專測逐項批准機制；新裝預設已是 allow，另見 test_platform
    ok("新裝的被控端默認開啟本機確認，且只能本機批准",
       cfg["local_consent"]["enabled"] and cfg["local_consent"]["approver"] == "local" and cfg["paused"] is False)
    ok("新裝的被控端默認每次控制前要電腦前的人同意", cfg["local_consent"].get("session_approval") is True)
    cfg["local_consent"]["approver"] = "any"  # 先測手機（中繼）批准，後面再切回只能本機批准
    cfg["local_consent"]["session_approval"] = False  # 先關掉，第 9c 節專門測
    cfg["mounts"] = [{"name": "fake", "command": sys.executable, "args": ["-I", str(fake)], "level": "mount"}]
    write_json(host_home / "config.json", cfg)
    ok("密鑰文件不含明文管理令牌之外的哈希錯配",
       load_secrets(host_home / "secrets.json")["admin_token"] == host_admin)

    relay = Relay(relay_home)
    relay_task = asyncio.create_task(relay.run())
    await asyncio.sleep(0.5)
    code = relay.create_pair_code("test-pc")["code"]
    # 配對走命令行（同步 urllib），放到線程裡
    await asyncio.to_thread(cli_main, ["host", "pair", "--home", str(host_home),
                                       "--relay", f"http://127.0.0.1:{relay_port}", "--code", code])
    ok("配對後保存了被控端令牌", load_secrets(host_home / "secrets.json").get("host_token", "").startswith("rch_"))
    ok("配對碼只能用一次", True)
    async with aiohttp.ClientSession() as s:
        async with s.post(f"http://127.0.0.1:{relay_port}/api/v1/pair/host", json={"code": code}) as resp:
            ok("重複使用配對碼被拒", resp.status == 403)

    host = HostApp(host_home, gui=False)
    host_task = asyncio.create_task(host.run())
    await wait_for(lambda: relay.conns, 10)
    ok("被控端經 WebSocket 連上中繼", len(relay.conns) == 1)
    ok("掛載的 MCP 工具已加載", "fake__echo" in host.tools)

    ag = relay.create_agent("phone-agent", ["test-pc"])
    ag2 = relay.create_agent("other-agent", ["some-other-pc"])
    ag3 = relay.create_agent("url-agent", ["*"], url_token=True)
    mcp_url = f"http://127.0.0.1:{relay_port}/mcp"

    async with aiohttp.ClientSession() as s:
        m = MCP(s, mcp_url, ag["token"])
        print("2. MCP 協議（經中繼）")
        init = await m.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                          "clientInfo": {"name": "t", "version": "1"}})
        ok("initialize 返回協議版本", init["result"]["protocolVersion"] == "2025-06-18")
        async with s.post(mcp_url, json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                          headers={"Authorization": f"Bearer {ag['token']}"}) as resp:
            ok("通知返回 202", resp.status == 202)
        tl = await m.rpc("tools/list")
        names = {t["name"] for t in tl["result"]["tools"]}
        ok("tools/list 含內置工具", {"list_computers", "system_info", "run_command", "screenshot", "mouse"} <= names)
        ok("tools/list 含掛載工具", "fake__echo" in names)
        ok("工具帶 computer 參數", all("computer" in t["inputSchema"]["properties"]
                                        for t in tl["result"]["tools"] if t["name"] != "list_computers"))

        res, txt = await m.call("list_computers")
        ok("list_computers 顯示在線", "test-pc" in txt and "在線" in txt)
        res, txt = await m.call("system_info", {"computer": "test-pc"})
        ok("system_info 可用", not res["isError"] and "主機名" in txt, txt)
        res, txt = await m.call("read_file", {"path": str(work / "hello.txt")})
        ok("讀文件（中文）", "你好，遠控橋" in txt, txt)
        res, txt = await m.call("list_dir", {"path": str(work)})
        ok("列目錄", "hello.txt" in txt)

        print("3. 安全策略")
        res, txt = await m.call("read_file", {"path": str(work / ".ssh" / "id_rsa")})
        ok("拒絕讀取 .ssh 私鑰", res["isError"] and "已拒絕" in txt, txt)
        res, txt = await m.call("list_dir", {"path": str(host_home)})
        ok("拒絕訪問遠控軟件自己的數據目錄", res["isError"], txt)
        res, txt = await m.call("run_command", {"command": "cat ~/.ssh/id_rsa"})
        ok("拒絕讀取私鑰的命令", res["isError"] and "高危" in txt, txt)
        res, txt = await m.call("run_command", {"command": "rm -rf /"})
        ok("拒絕 rm -rf /", res["isError"], txt)

        print("4. 高危操作需要確認")
        target = work / "out.txt"
        call = asyncio.create_task(m.call("write_file", {"path": str(target), "content": "批准後寫入"}))
        await wait_for(lambda: relay.approvals, 5)
        ap_id = next(iter(relay.approvals))
        ok("中繼管理頁看到待確認請求", relay.approvals[ap_id]["approval"]["tool"] == "write_file")
        # 用管理接口（Bearer 管理令牌）批准
        async with s.post(f"http://127.0.0.1:{relay_port}/admin/api/approve", json={"id": ap_id},
                          headers={"Authorization": f"Bearer {relay_admin}"}) as resp:
            ok("管理接口批准成功", (await resp.json())["ok"])
        res, txt = await call
        ok("批准後寫入成功", not res["isError"] and target.read_text(encoding="utf-8") == "批准後寫入", txt)

        call = asyncio.create_task(m.call("run_command", {"command": "echo hi"}))
        await wait_for(lambda: relay.approvals, 5)
        ap_id = next(iter(relay.approvals))
        async with s.post(f"http://127.0.0.1:{relay_port}/admin/api/deny", json={"id": ap_id},
                          headers={"Authorization": f"Bearer {relay_admin}"}) as resp:
            pass
        res, txt = await call
        ok("拒絕後命令沒有執行", res["isError"] and "拒絕" in txt, txt)

        t0 = time.monotonic()
        res, txt = await m.call("make_dir", {"path": str(work / "newdir")})
        ok("超時未確認自動拒絕", res["isError"] and "超時" in txt and not (work / "newdir").exists(), txt)
        ok("超時時間生效（約 3 秒）", 2.5 < time.monotonic() - t0 < 8)

        # 在被控端本機批准（CLI 走本機管理接口）
        call = asyncio.create_task(m.call("run_command", {"command": "echo 本機批准"}))
        await wait_for(lambda: host.approvals.pending, 5)
        hid = next(iter(host.approvals.pending))
        await asyncio.to_thread(cli_main, ["host", "approve", "--home", str(host_home), hid])
        res, txt = await call
        ok("被控端本機命令行批准後命令執行", not res["isError"] and "本機批准" in txt, txt)

        print("4b. 只能由電腦前的人確認")
        await asyncio.to_thread(cli_main, ["host", "consent", "--home", str(host_home), "--approver", "local"])
        target2 = work / "local-only.txt"
        call = asyncio.create_task(m.call("write_file", {"path": str(target2), "content": "本機批准"}))
        await wait_for(lambda: relay.approvals, 5)
        ap_id = next(iter(relay.approvals))
        ok("中繼看到請求並標明手機不能批准", relay.approvals[ap_id]["approval"].get("remote_can_approve") is False)
        async with s.post(f"http://127.0.0.1:{relay_port}/admin/api/approve", json={"id": ap_id},
                          headers={"Authorization": f"Bearer {relay_admin}"}) as resp:
            j = await resp.json()
            ok("中繼管理頁批准被拒絕並提示要對方在電腦上確認", resp.status == 400 and "電腦前" in j["error"], j)
        hconn = next(iter(relay.conns.values()))
        await hconn.ws.send_json({"type": "approval_decision", "approval_id": ap_id, "approved": True, "by": "偽造"})
        await asyncio.sleep(0.3)
        ok("被控端忽略中繼直接發來的批准", ap_id in host.approvals.pending and not target2.exists())
        res, txt = await m.call("mouse", {"action": "click", "x": 10, "y": 10})
        ok("等確認期間遠端不能動鼠標（防止自己點批准）", res["isError"] and "等電腦前的人確認" in txt, txt)
        res, txt = await m.call("keyboard", {"action": "press", "keys": "enter"})
        ok("等確認期間遠端不能按鍵盤", res["isError"] and "等電腦前的人確認" in txt, txt)
        await asyncio.to_thread(cli_main, ["host", "approve", "--home", str(host_home), ap_id])
        res, txt = await call
        ok("電腦前的人本機批准後寫入成功", not res["isError"] and target2.read_text(encoding="utf-8") == "本機批准", txt)

        print("5. 設置與掛載")
        await asyncio.to_thread(cli_main, ["host", "set", "--home", str(host_home), "fake__echo", "allow"])
        res, txt = await m.call("fake__echo", {"msg": "hi"})
        ok("掛載的第三方 MCP 工具經遠控橋調用", txt == "echo:hi", txt)
        await asyncio.to_thread(cli_main, ["host", "set", "--home", str(host_home), "exec", "allow"])
        res, txt = await m.call("run_command", {"command": "echo direct"})
        ok("把執行命令設為直接允許後無需確認", not res["isError"] and "direct" in txt, txt)

        print("6. REST 接口")
        async with s.post(f"http://127.0.0.1:{relay_port}/api/v1/call",
                          json={"tool": "read_file", "arguments": {"path": str(work / "hello.txt")}},
                          headers={"Authorization": f"Bearer {ag['token']}"}) as resp:
            j = await resp.json()
            ok("REST 調用讀文件", "你好" in j["content"][0]["text"])

        print("7. 授權範圍與撤銷")
        m2 = MCP(s, mcp_url, ag2["token"])
        res, txt = await m2.call("system_info", {"computer": "test-pc"})
        ok("沒授權的電腦不能控制", res["isError"] and "沒有權限" in txt, txt)
        await MCP(s, mcp_url, "rca_wrong").rpc("tools/list", expect_status=401)
        ok("錯誤令牌返回 401", True)
        # 網址令牌
        mu = MCP(s, f"http://127.0.0.1:{relay_port}/mcp/k/{ag3['token']}")
        res, txt = await mu.call("list_computers")
        ok("網址帶令牌可用（僅限開啟此選項的智能體）", "test-pc" in txt)
        await MCP(s, f"http://127.0.0.1:{relay_port}/mcp/k/{ag['token']}").rpc("tools/list", expect_status=401)
        ok("未開啟網址令牌的智能體不能用網址方式", True)

        # 被控端本機封鎖
        await asyncio.to_thread(cli_main, ["host", "block-agent", "--home", str(host_home), "phone-agent"])
        res, txt = await m.call("system_info")
        ok("被控端本機封鎖立即生效", res["isError"] and "封鎖" in txt, txt)
        await asyncio.to_thread(cli_main, ["host", "unblock-agent", "--home", str(host_home), "phone-agent"])

        await asyncio.to_thread(cli_main, ["relay", "revoke", "--home", str(relay_home), "agent", "phone-agent"])
        await asyncio.sleep(0.1)
        await m.rpc("tools/list", expect_status=401)
        ok("中繼撤銷智能體後立即失效", True)

        print("8. 直連模式 + stdio 橋")
        local = host.create_local_agent("codex-local")
        ml = MCP(s, local["mcp_url"], local["token"])
        res, txt = await ml.call("read_file", {"path": str(work / "hello.txt")})
        ok("直連本機接口", "你好" in txt)
        async with s.post(local["mcp_url"], json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                          headers={"Authorization": f"Bearer {local['token']}", "Origin": "https://evil.example"}) as resp:
            ok("本機接口拒絕外部網頁 Origin（防 DNS 重綁定）", resp.status == 403)

        env = dict(os.environ, RCONTROL_TOKEN=local["token"], PYTHONPATH=str(ROOT))
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "rcontrol", "bridge", "--url", local["mcp_url"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, cwd=str(tmp))
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
        out, _ = await asyncio.wait_for(proc.communicate(
            ("\n".join(json.dumps(x) for x in msgs) + "\n").encode()), 20)
        lines = [json.loads(x) for x in out.decode().splitlines() if x.strip()]
        ids = sorted(x["id"] for x in lines)
        ok("stdio 橋轉發 initialize 和 tools/list", ids == [1, 2], out)

        print("9. 管理頁")
        async with s.post(f"http://127.0.0.1:{relay_port}/admin/login", json={"token": "wrong"}) as resp:
            ok("管理頁錯誤令牌登錄失敗", resp.status == 401)
        jar_s = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        async with jar_s:
            async with jar_s.post(f"http://127.0.0.1:{relay_port}/admin/login", json={"token": relay_admin}) as resp:
                ok("管理頁登錄", resp.status == 200)
            async with jar_s.get(f"http://127.0.0.1:{relay_port}/admin/api/state") as resp:
                st = await resp.json()
                ok("管理頁狀態含在線電腦和日誌", st["hosts"][0]["online"] and len(st["audit"]) > 0)
            async with jar_s.post(f"http://127.0.0.1:{relay_port}/admin/api/revoke",
                                  json={"kind": "agent", "id": "url-agent"}) as resp:
                ok("沒有 CSRF 頭的寫操作被拒", resp.status == 401)
            async with jar_s.post(f"http://127.0.0.1:{relay_port}/admin/api/create_agent",
                                  json={"name": "web-made", "hosts": "*"},
                                  headers={"X-RC-CSRF": st["csrf"]}) as resp:
                ok("帶 CSRF 頭可在管理頁新增智能體", (await resp.json())["token"].startswith("rca_"))
        async with s.get(f"http://127.0.0.1:{relay_port}/admin") as resp:
            ok("管理頁 HTML 可打開", resp.status == 200 and "遠控橋" in await resp.text())

        print("9b. 操作方結束控制（收起被控電腦上的提示條）")
        res, txt = await mu.call("system_info", {"computer": "test-pc"})
        ok("操作後被控端記下最近操作（提示條顯示）", bool(host.last_activity), host.last_activity)
        res, txt = await mu.call("end_control", {"computer": "test-pc"})
        ok("智能體調用 end_control 結束控制", not res["isError"] and "已結束" in txt, txt)
        ok("結束控制後提示條收起，且不算作新的操作", host.last_activity == {} and not host.paused)
        res, txt = await mu.call("read_file", {"path": str(work / "hello.txt")})
        ok("結束控制不斷開，下次操作照常且提示條再出現", not res["isError"] and bool(host.last_activity), txt)
        async with s.post(f"http://127.0.0.1:{relay_port}/admin/api/end_control", json={"id": "test-pc"},
                          headers={"Authorization": f"Bearer {relay_admin}"}) as resp:
            ok("中繼管理頁可以結束控制", resp.status == 200 and (await resp.json())["ok"])
        await wait_for(lambda: not host.last_activity, 5)
        ok("被控端收到中繼的結束控制，提示條收起", host.last_activity == {} and len(relay.conns) == 1)
        async with s.post(f"http://127.0.0.1:{relay_port}/admin/api/end_control", json={"id": "no-such-pc"},
                          headers={"Authorization": f"Bearer {relay_admin}"}) as resp:
            ok("不在線或不存在的電腦結束控制會提示", resp.status == 400)
        ok("結束控制記入被控端日誌", any(e.get("event") == "end_control" for e in host.audit.tail(20)))

        print("9c. 每次控制前要電腦前的人同意")
        await asyncio.to_thread(cli_main, ["host", "consent", "--home", str(host_home), "--session-approval", "on"])
        call = asyncio.create_task(mu.call("system_info", {"computer": "test-pc"}))
        await wait_for(lambda: host.approvals.pending, 5)
        ap = next(iter(host.approvals.pending.values()))
        ok("第一次操作先彈出「開始遠程控制」確認", ap.tool == "start_control" and not call.done())
        call2 = asyncio.create_task(mu.call("list_dir", {"path": str(work)}))
        await asyncio.sleep(0.5)
        ok("同一智能體同時發來的操作共用一個確認", len(host.approvals.pending) == 1 and not call2.done())
        host.approvals.decide(ap.id, True, "本機彈窗")
        res, txt = await call
        res2, txt2 = await call2
        ok("同意後操作照常執行", not res["isError"] and "主機名" in txt and not res2["isError"], txt)
        res, txt = await mu.call("read_file", {"path": str(work / "hello.txt")})
        ok("同意後這次控制期間不再詢問", not res["isError"] and not host.approvals.pending, txt)
        # 9d. 和中繼短暫斷線重連後，不用重新同意、提示條也不收起
        for c in list(relay.conns.values()):
            await c.ws.close()
        await wait_for(lambda: not relay.conns, 5)
        await wait_for(lambda: relay.conns, 15)
        res, txt = await mu.call("system_info", {"computer": "test-pc"})
        ok("中繼短暫斷線重連後操作照常、不再彈同意、提示條仍在",
           not res["isError"] and not host.approvals.pending and bool(host.last_activity), txt)
        await mu.call("end_control", {"computer": "test-pc"})
        call = asyncio.create_task(mu.call("system_info", {"computer": "test-pc"}))
        await wait_for(lambda: host.approvals.pending, 5)
        ap = next(iter(host.approvals.pending.values()))
        ok("結束控制後再控制要重新同意", ap.tool == "start_control")
        host.approvals.decide(ap.id, False, "本機彈窗")
        res, txt = await call
        ok("拒絕後智能體收到清楚的錯誤", res["isError"] and "拒絕了這次遠程控制" in txt, txt)
        ok("拒絕後提示條不顯示正在操作", host.last_activity == {})
        call = asyncio.create_task(mu.call("system_info", {"computer": "test-pc"}))
        res, txt = await call
        ok("沒人處理時超時自動拒絕", res["isError"] and "沒有及時同意" in txt, txt)
        ok("同意、拒絕都記入日誌", any(e.get("decision") == "session_rejected" for e in host.audit.tail(40)))
        await asyncio.to_thread(cli_main, ["host", "consent", "--home", str(host_home), "--session-approval", "off"])
        res, txt = await mu.call("system_info", {"computer": "test-pc"})
        ok("關掉後不再要求同意", not res["isError"], txt)

        print("10. 一鍵斷開 / 恢復")
        call = asyncio.create_task(mu.call("write_file", {"path": str(work / "paused.txt"), "content": "x"}))
        await wait_for(lambda: host.approvals.pending, 5)
        await asyncio.to_thread(cli_main, ["host", "pause", "--home", str(host_home)])
        res, txt = await call
        ok("斷開時正在等的確認自動拒絕", res["isError"] and not (work / "paused.txt").exists(), txt)
        await wait_for(lambda: not relay.conns, 8)
        ok("斷開後被控端主動離開中繼", not relay.conns)
        res, txt = await mu.call("list_computers")
        ok("智能體看到電腦離線及原因", "斷開了遠程控制" in txt, txt)
        res, txt = await ml.call("read_file", {"path": str(work / "hello.txt")})
        ok("斷開後本機直連的智能體也不能操作", res["isError"] and "斷開" in txt, txt)
        await asyncio.sleep(2.5)
        ok("斷開期間不會自動重連中繼", not relay.conns)
        st = await asyncio.to_thread(lambda: read_json(host_home / "config.json"))
        ok("斷開狀態寫進配置（重啟後保持）", st["paused"] is True)
        async with s.get(local["mcp_url"].rsplit("/", 1)[0] + "/admin/api/state",
                         headers={"Authorization": f"Bearer {host_admin}"}) as resp:
            ok("本機管理頁顯示已斷開", (await resp.json())["paused"] is True)
        async with s.post(local["mcp_url"].rsplit("/", 1)[0] + "/admin/api/resume", json={},
                          headers={"Authorization": f"Bearer {host_admin}"}) as resp:
            ok("本機管理頁可以恢復", (await resp.json())["ok"])
        await wait_for(lambda: relay.conns, 10)
        res, txt = await mu.call("read_file", {"path": str(work / "hello.txt")})
        ok("恢復後重新連上中繼並可操作", not res["isError"] and "你好" in txt, txt)
        async with s.post(f"http://127.0.0.1:{relay_port}/admin/api/pause", json={},
                          headers={"Authorization": f"Bearer {relay_admin}"}) as resp:
            ok("中繼不能替電腦前的人斷開或恢復", resp.status == 400)

        print("11. 撤銷被控電腦")
        await asyncio.to_thread(cli_main, ["relay", "revoke", "--home", str(relay_home), "host", "test-pc"])
        await wait_for(lambda: not relay.conns, 8)
        ok("撤銷電腦後被踢下線", not relay.conns)
        await wait_for(lambda: "撤銷" in host.relay_state, 8)
        ok("被控端知道自己被撤銷，但本機功能照常（不退出）", not host._stop.is_set())

        print("12. 一鍵安裝的配對流程：預設中繼、運行中重新配對不用重啟")
        from rcontrol.pairing import PairError, pair_host
        await asyncio.to_thread(cli_main, ["host", "init", "--home", str(host_home),
                                           "--preset-relay", f"http://127.0.0.1:{relay_port}"])
        ok("安裝時可預設中繼地址", read_json(host_home / "config.json").get("preset_relay") == f"http://127.0.0.1:{relay_port}")
        try:
            await asyncio.to_thread(pair_host, host_home, f"http://127.0.0.1:{relay_port}", "AAAA-BBBB-CCCC")
            ok("錯誤的配對碼給出中文提示", False)
        except PairError as e:
            ok("錯誤的配對碼給出中文提示", "配對碼無效" in str(e), str(e))
        try:
            await asyncio.to_thread(pair_host, host_home, "http://example.com", "AAAA-BBBB-CCCC")
            ok("拒絕非 https 的中繼", False)
        except PairError as e:
            ok("拒絕非 https 的中繼", "https" in str(e), str(e))
        code2 = relay.create_pair_code("friend-pc")["code"]
        r2 = await asyncio.to_thread(pair_host, host_home, f"http://127.0.0.1:{relay_port}", code2.lower().replace("-", ""), "")
        await wait_for(lambda: relay.conns and host.relay_state == "已連接中繼", 10)
        ok("運行中重新配對後自動用新身份連上中繼（不用重啟）",
           bool(relay.conns) and r2["host_id"] in relay.conns and host.relay_state == "已連接中繼", host.relay_state)
        async with aiohttp.ClientSession() as s2:
            async with s2.get(f"http://127.0.0.1:{relay_port}/healthz") as resp:
                ok("中繼看到 1 台在線", (await resp.json())["online_hosts"] == 1)

        audit_files = list((host_home / "audit").glob("*.jsonl"))
        lines = audit_files[0].read_text(encoding="utf-8").splitlines()
        ok("被控端操作日誌有記錄", len(lines) >= 10)
        ok("日誌記錄拒絕和批准", any('"denied"' in x for x in lines) and any("approved_by" in x for x in lines))
        ok("日誌記錄斷開和恢復", any('"pause"' in x for x in lines) and any('"resume"' in x for x in lines))
        ok("日誌記錄被忽略的遠端批准", any("remote_decision_ignored" in x for x in lines))

    host.stop()
    relay.stop()
    await asyncio.wait_for(asyncio.gather(host_task, relay_task, return_exceptions=True), 10)
    print(f"\n全部通過：{len(PASSED)} 項")


if __name__ == "__main__":
    asyncio.run(main())
