"""獨立程序（PyInstaller 打包版）驗收：用打包出來的可執行文件當被控端，中繼和智能體用源碼。

運行：python tests/test_standalone.py --exe dist/standalone/rcbridge-linux-x64/app/rcontrol
      （Windows 傳 app\\rcontrol.exe，Mac 傳 app/RCBridge.app/Contents/MacOS/rcontrol）
需要：aiohttp。有圖形桌面（或 xvfb-run）時會加測截圖和鼠標。
"""
from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 控制台不是 UTF-8 時（例如英文版 Windows 的 cp1252）打印中文不報錯
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import aiohttp  # noqa: E402

from rcontrol.config import load_secrets, read_json, write_json  # noqa: E402
from rcontrol.relay import Relay, init_relay  # noqa: E402
from test_e2e import MCP, free_port, ok, wait_for, PASSED  # noqa: E402


def run(exe, *args, check=True):
    env = dict(os.environ)
    env.pop("RCONTROL_HOME", None)
    r = subprocess.run([str(exe), *map(str, args)], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env, timeout=120)
    if check and r.returncode != 0:
        raise AssertionError(f"{args} 退出碼 {r.returncode}\n{r.stdout}\n{r.stderr}")
    return r


async def main(exe: Path, gui: bool):
    tmp = Path(tempfile.mkdtemp(prefix="rc-standalone-"))
    relay_home, host_home, work = tmp / "relay", tmp / "host", tmp / "work"
    work.mkdir()
    (work / "hello.txt").write_text("你好，獨立版", encoding="utf-8")
    relay_port, host_port = free_port(), free_port()
    relay_url = f"http://127.0.0.1:{relay_port}"

    print("1. 打包版可執行文件")
    r = run(exe, "--version")
    ok("--version", r.stdout.strip() == __import__("rcontrol").__version__, r.stdout)
    r = run(exe, "--selftest")
    ok("--selftest 全部組件可載入", "自檢通過" in r.stdout, r.stdout)

    print("2. 初始化與配對（打包版）")
    relay_admin = init_relay(relay_home, "127.0.0.1", relay_port, relay_url)["admin_token"]
    run(exe, "host", "init", "--home", host_home, "--name", "frozen-pc", "--port", host_port,
        "--approver", "any", "--preset-relay", relay_url)
    cfg = read_json(host_home / "config.json")
    ok("預設中繼寫入配置", relay_url in str(cfg))
    cfg["policy"] = {"approval_timeout_sec": 5, "allow_roots": [],
                     "levels": {"write": "ask", "exec": "ask", "launch": "ask", "mount": "ask"}}  # 本測試驗證逐項批准機制；新裝預設已是 allow（見 test_platform）
    write_json(host_home / "config.json", cfg)

    relay = Relay(relay_home)
    relay_task = asyncio.create_task(relay.run())
    await asyncio.sleep(0.5)
    code = relay.create_pair_code("frozen-pc")["code"]
    await asyncio.to_thread(run, exe, "host", "pair", "--home", host_home, "--relay", relay_url,
                            "--code", code, "--insecure")
    ok("配對成功並保存令牌", load_secrets(host_home / "secrets.json").get("host_token", "").startswith("rch_"))

    env = dict(os.environ)
    env.pop("RCONTROL_HOME", None)
    host_args = [str(exe), "host", "run", "--home", str(host_home)] + ([] if gui else ["--no-gui"])
    log = open(tmp / "host.log", "w")
    proc = subprocess.Popen(host_args, stdout=log, stderr=subprocess.STDOUT, env=env)
    try:
        await wait_for(lambda: relay.conns, 30)
        ok("打包版被控端連上中繼", len(relay.conns) == 1)
        ag = relay.create_agent("tester", ["frozen-pc"])
        async with aiohttp.ClientSession() as s:
            m = MCP(s, f"{relay_url}/mcp", ag["token"])
            await m.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "t", "version": "1"}})
            print("3. 經中繼調用工具")
            res, txt = await m.call("list_computers")
            ok("list_computers 顯示在線", "frozen-pc" in txt and "在線" in txt, txt)

            async def approve_all():
                for ap_id in list(relay.approvals):
                    async with s.post(f"{relay_url}/admin/api/approve", json={"id": ap_id},
                                      headers={"Authorization": f"Bearer {relay_admin}"}) as resp:
                        await resp.json()

            async def call_approving(name, args):
                call = asyncio.create_task(m.call(name, args))
                while not call.done():
                    await approve_all()
                    await asyncio.sleep(0.2)
                return await call

            call = asyncio.create_task(m.call("system_info", {"computer": "frozen-pc"}))
            await wait_for(lambda: relay.approvals, 10)
            ap = next(iter(relay.approvals.values()))["approval"]
            ok("默認每次控制前先請求同意", ap.get("tool") == "start_control" and not call.done(), ap)
            await approve_all()
            res, txt = await call
            ok("同意後 system_info", not res["isError"] and "主機名" in txt, txt)
            res, txt = await m.call("read_file", {"path": str(work / "hello.txt")})
            ok("讀文件（中文）", "你好，獨立版" in txt, txt)
            res, txt = await m.call("process_list", {})
            ok("進程列表（psutil）", not res["isError"], txt[:200])

            async def approved(name, args):
                call = asyncio.create_task(m.call(name, args))
                await wait_for(lambda: relay.approvals, 10)
                ap_id = next(iter(relay.approvals))
                async with s.post(f"{relay_url}/admin/api/approve", json={"id": ap_id},
                                  headers={"Authorization": f"Bearer {relay_admin}"}) as resp:
                    assert (await resp.json())["ok"]
                return await call

            if os.name == "nt":
                cmd = "echo rc-ok"
            else:
                cmd = 'echo "rc-ok LD=${LD_LIBRARY_PATH:-none}"; ls / >/dev/null'
            res, txt = await approved("run_command", {"command": cmd})
            ok("批准後執行命令", not res["isError"] and "rc-ok" in txt, txt)
            if sys.platform.startswith("linux"):
                ok("子進程沒有繼承打包庫路徑（LD_LIBRARY_PATH 已恢復）", "_internal" not in txt, txt)
            res, txt = await approved("write_file", {"path": str(work / "out.txt"), "content": "寫入"})
            ok("批准後寫文件", (work / "out.txt").read_text(encoding="utf-8") == "寫入", txt)

            if gui:
                print("4. 截圖和鼠標（有圖形桌面）")
                res, txt = await m.call("screenshot", {"max_width": 400})
                imgs = [c for c in res["content"] if c["type"] == "image"]
                ok("截圖返回圖片", not res["isError"] and imgs, txt)
                res, txt = await m.call("mouse", {"action": "move", "x": 10, "y": 10})
                if res["isError"] and "批准" in txt:
                    pass
                ok("鼠標工具可調用", "Traceback" not in txt, txt)

            print("5. 一鍵斷開 / 恢復（打包版命令）")
            run(exe, "host", "pause", "--home", host_home)
            await asyncio.sleep(2.5)
            res, txt = await m.call("system_info", {"computer": "frozen-pc"})
            ok("斷開後工具被拒", res["isError"], txt)
            run(exe, "host", "resume", "--home", host_home)
            async def resumed():
                for _ in range(40):
                    res, txt = await call_approving("system_info", {"computer": "frozen-pc"})
                    if not res["isError"]:
                        return True
                    await asyncio.sleep(0.5)
                return False
            ok("恢復後工具可用", await resumed())
            r = run(exe, "host", "status", "--home", host_home)
            ok("host status 顯示運行中", "運行" in r.stdout and "沒有運行" not in r.stdout, r.stdout)
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        relay.stop()
        relay_task.cancel()
    print(f"\n全部通過：{len(PASSED)} 項")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", required=True)
    ap.add_argument("--gui", action="store_true", help="有圖形桌面時加測截圖、鼠標，並以帶界面模式運行被控端")
    a = ap.parse_args()
    asyncio.run(main(Path(a.exe).resolve(), a.gui))
