"""命令行入口：rcontrol host ... / rcontrol relay ... / rcontrol bridge ..."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__
from .config import default_home, load_secrets, read_json, write_json


def _out(s: str = "") -> None:
    try:
        print(s)
    except UnicodeEncodeError:  # 老式 Windows 控制台
        print(s.encode(sys.stdout.encoding or "utf-8", "replace").decode(sys.stdout.encoding or "utf-8"))


def _home(args, role: str) -> Path:
    return Path(args.home) if args.home else default_home(role)


def _run_async(coro_factory, obj):
    async def main():
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, obj.stop)
            except (NotImplementedError, RuntimeError):
                pass
        await coro_factory()
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass


# ======================================================================= host

def cmd_host_init(args):
    from .host import init_host
    home = _home(args, "host")
    r = init_host(home, args.name or socket.gethostname(), args.port)
    if args.approver or args.preset_relay:
        cfg = read_json(home / "config.json", {})
        if args.approver:
            cfg.setdefault("local_consent", {})["approver"] = args.approver
        if args.preset_relay:
            from .pairing import PairError, check_relay_url
            try:
                cfg["preset_relay"] = check_relay_url(args.preset_relay)
            except PairError as e:
                sys.exit(str(e))
        write_json(home / "config.json", cfg, private=True)
        r["config"] = cfg
    _out(f"被控端已初始化：{home}")
    _out(f"電腦名稱：{r['config']['name']}")
    appr = (r["config"].get("local_consent") or {}).get("approver", "local")
    _out("高危操作由" + ("電腦前的人在彈窗裡確認（手機批准無效）" if appr == "local" else "電腦前的人或你的手機確認")
         + "。改：rcontrol host consent --approver local|any")
    if r["admin_token"]:
        _out("\n本機管理令牌（登錄 http://127.0.0.1:%s/admin 用，請記下，只顯示這一次）：" % r["config"]["listen_port"])
        _out(f"  {r['admin_token']}")
    _out("\n下一步：")
    _out("  本機智能體直連：rcontrol host add-agent --name codex-local")
    _out("  經中繼遠程控制：rcontrol host pair --relay "
         + (r["config"].get("preset_relay") or "https://relay.example.com") + " --code 配對碼（或 rcontrol host pair-gui）")
    _out("  啟動：rcontrol host run")


def cmd_host_pair(args):
    from .pairing import PairError, pair_host
    home = _home(args, "host")
    try:
        r = pair_host(home, args.relay, args.code, args.name, args.insecure)
    except PairError as e:
        sys.exit(str(e))
    _out(f"配對成功：這台電腦在中繼上的名稱是「{r['host_name']}」。")
    _out("被控端正在運行的話會在幾秒內自動連上中繼；沒運行的話運行 rcontrol host run。")


def cmd_host_pair_gui(args):
    """給不懂命令行的人：彈一個窗口輸入配對碼。退出碼 0 = 已連接，2 = 以後再說，1 = 出錯。"""
    from .setupui import run_pair_window
    home = _home(args, "host")
    sys.exit(run_pair_window(home, args.relay, insecure=args.insecure))


def cmd_host_run(args):
    from .host import HostApp, setup_logging
    home = _home(args, "host")
    setup_logging(home, args.verbose)
    gui = not args.no_gui
    if gui and (sys.platform == "darwin" or args.ui_main_thread):
        _run_host_ui_main(app_home=home)
        return
    app = HostApp(home, gui=gui)
    _run_async(app.run, app)


def _run_host_ui_main(app_home: Path) -> None:
    """界面在主線程（macOS 必須這樣），被控端的異步循環在後台線程。"""
    import threading
    from .host import HostApp
    from .localui import LocalUI, has_display
    app = HostApp(app_home, gui=False)
    if not app.consent.get("enabled", True) or not has_display():
        _run_async(app.run, app)
        return
    try:
        import tkinter as _tk
        del _tk
    except Exception:
        _run_async(app.run, app)
        return
    loop_box: dict = {}
    started = threading.Event()

    def bg():
        async def main():
            loop_box["loop"] = asyncio.get_running_loop()
            started.set()
            await app.run()
        try:
            asyncio.run(main())
        finally:
            started.set()
            if app.ui:
                app.ui.close()

    t = threading.Thread(target=bg, name="rc-host", daemon=True)
    t.start()
    started.wait(30)
    if "loop" not in loop_box:
        t.join()
        return
    ui = LocalUI(app, loop_box["loop"])
    app.ui = ui
    try:
        ui.run_on_main()
    except KeyboardInterrupt:
        pass
    finally:
        loop_box["loop"].call_soon_threadsafe(app.stop)
        t.join(10)


def cmd_host_check(args):
    """自檢：這台電腦上截圖、鼠標鍵盤、彈窗、剪貼板、macOS 權限、Linux 桌面會話是否可用。"""
    from .osinfo import check_report, format_report
    rows = check_report(try_screenshot=not args.no_screenshot)
    report = format_report(rows)
    _out(report)
    if getattr(args, "gui", False):
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            bad = any(s == "bad" for _k, s, _v in rows)
            (messagebox.showwarning if bad else messagebox.showinfo)("遠控橋 · 自檢", report, parent=root)
            root.destroy()
        except Exception:
            pass
    sys.exit(1 if any(s == "bad" for _k, s, _v in rows) else 0)


def cmd_host_add_agent(args):
    from .host import HostApp
    app = HostApp(_home(args, "host"))
    r = app.create_local_agent(args.name, args.url_token)
    _out(f"已授權本機智能體「{args.name}」。令牌只顯示這一次：\n  {r['token']}")
    _out(f"MCP 地址：{r['mcp_url']}")
    _out(f"REST 地址：{r['rest_url']}")
    if r.get("mcp_url_with_token"):
        _out(f"網址帶令牌（等同密碼）：{r['mcp_url_with_token']}")


def cmd_host_list(args):
    from .host import HostApp
    app = HostApp(_home(args, "host"))
    st = app.admin_state()
    _out(f"電腦名稱：{st['host_name']}；中繼：{app.cfg.get('relay_url') or '未配對'}")
    _out("本機授權的智能體：")
    for a in st["agents"]:
        last = time.strftime("%Y-%m-%d %H:%M", time.localtime(a["last_used"])) if a.get("last_used") else "從未"
        _out(f"  - {a['name']} ({a['id']}) {'[已撤銷]' if a.get('revoked') else ''} 最近使用：{last}")
    _out(f"本機封鎖名單：{', '.join(st['blocked_agents']) or '無'}")


def cmd_host_revoke(args):
    from .host import HostApp
    app = HostApp(_home(args, "host"))
    _out("已撤銷" if app.admin_revoke("agent", args.name) else "沒找到這個智能體（或已撤銷）")


def _edit_policy_list(home: Path, key: str, value: str, add: bool):
    cfg = read_json(home / "config.json", None)
    if cfg is None:
        sys.exit("請先運行 rcontrol host init")
    pol = cfg.setdefault("policy", {})
    lst = pol.setdefault(key, [])
    if add and value not in lst:
        lst.append(value)
    if not add and value in lst:
        lst.remove(value)
    write_json(home / "config.json", cfg, private=True)


def cmd_host_block(args):
    _edit_policy_list(_home(args, "host"), "blocked_agents", args.name, True)
    _out(f"已在本機封鎖「{args.name}」（經中繼或直連都會被拒絕，運行中的服務立即生效）。")


def cmd_host_unblock(args):
    _edit_policy_list(_home(args, "host"), "blocked_agents", args.name, False)
    _out(f"已解除封鎖「{args.name}」。")


def cmd_host_set(args):
    """修改風險等級的處理方式，例如：rcontrol host set exec allow"""
    home = _home(args, "host")
    cfg = read_json(home / "config.json", None)
    if cfg is None:
        sys.exit("請先運行 rcontrol host init")
    if args.action not in ("allow", "ask", "deny"):
        sys.exit("處理方式只能是 allow / ask / deny")
    pol = cfg.setdefault("policy", {})
    levels = ("read", "input", "write", "exec", "launch", "mount")
    if args.target in levels:
        pol.setdefault("levels", {})[args.target] = args.action
    else:
        pol.setdefault("tool_overrides", {})[args.target] = args.action
    write_json(home / "config.json", cfg, private=True)
    _out(f"已設置：{args.target} → {args.action}")


def _load_host_cfg(home: Path) -> dict:
    cfg = read_json(home / "config.json", None)
    if cfg is None:
        sys.exit("請先運行 rcontrol host init")
    return cfg


def cmd_host_pause(args, paused: bool):
    """一鍵斷開 / 恢復。直接改 config.json，運行中的被控端 1 秒內生效；重啟後保持。"""
    home = _home(args, "host")
    cfg = _load_host_cfg(home)
    cfg["paused"] = paused
    write_json(home / "config.json", cfg, private=True)
    if paused:
        msg = "已斷開所有遠程控制：智能體都不能再操作這台電腦，正在等的確認全部拒絕。"
        _out(msg + "恢復：rcontrol host resume")
        gui_msg = msg + "\n\n想恢復時，再雙擊桌面上的「遠程控制」。"
    else:
        msg = "已恢復遠程控制。有人操作時屏幕頂部會出現紅色提示條，高危操作會彈窗讓你確認。"
        _out(msg)
        gui_msg = msg + "\n\n想斷開時，再雙擊桌面上的「遠程控制」。"
    if getattr(args, "gui", False):
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            messagebox.showinfo("遠控橋", gui_msg, parent=root)
            root.destroy()
        except Exception:
            pass


def cmd_host_toggle(args):
    """一鍵切換斷開 / 恢復，給桌面「遠程控制」圖標用：先看當前狀態，再問一句要不要切換。"""
    home = _home(args, "host")
    cfg = _load_host_cfg(home)
    paused_now = bool(cfg.get("paused"))
    gui = getattr(args, "gui", False)
    if gui:
        ok = True
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            if paused_now:
                ok = messagebox.askyesno("遠控橋", "遠程控制目前已斷開。\n\n要恢復嗎？", parent=root)
            else:
                ok = messagebox.askyesno("遠控橋", "遠程控制目前已開啟。\n\n要斷開嗎？", parent=root)
            root.destroy()
        except Exception:
            ok = True
        if not ok:
            return
    # 複用 pause/resume 的寫入和提示
    cmd_host_pause(args, not paused_now)


def cmd_host_consent(args):
    """本機確認設置：誰能批准高危操作、是否彈窗 / 提示條 / 托盤。"""
    from .host import DEFAULT_CONSENT
    home = _home(args, "host")
    cfg = _load_host_cfg(home)
    c = dict(DEFAULT_CONSENT)
    c.update(cfg.get("local_consent") or {})
    if args.approver:
        c["approver"] = args.approver
    for k in ("popup", "banner", "tray", "show_agent", "banner_sticky", "session_approval"):
        v = getattr(args, k)
        if v:
            c[k] = v == "on"
    if args.enabled:
        c["enabled"] = args.enabled == "on"
    cfg["local_consent"] = c
    write_json(home / "config.json", cfg, private=True)
    who = "只有電腦前的人" if c["approver"] == "local" else "電腦前的人或你的手機（中繼管理頁）"
    _out(f"本機確認：{'開' if c['enabled'] else '關'}；誰能批准高危操作：{who}；"
         f"彈窗 {'開' if c['popup'] else '關'}，提示條 {'開' if c['banner'] else '關'}，托盤 {'開' if c['tray'] else '關'}，"
         f"顯示智能體名字 {'開' if c.get('show_agent', False) else '關'}，"
         f"提示條常駐 {'開' if c.get('banner_sticky', True) else '關'}，"
         f"每次控制前要同意 {'開' if c.get('session_approval', True) else '關'}")
    if not c["enabled"]:
        _out("注意：關掉後電腦前的人看不到遠程操作，高危操作可由中繼管理頁批准。只建議在你自己的電腦上這樣用。")
    _out("彈窗、提示條、托盤的開關在重啟被控端後生效；誰能批准、是否顯示智能體名字、提示條常駐、每次控制前要同意立即生效。")


def _local_admin(home: Path, method: str, path: str, body: dict | None = None):
    cfg = read_json(home / "config.json", {})
    sec = load_secrets(home / "secrets.json")
    url = f"http://127.0.0.1:{cfg.get('listen_port', 8765)}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {sec.get('admin_token', '')}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())
    except Exception as e:
        sys.exit(f"連不上本機被控端服務（是否已運行 rcontrol host run？）：{e}")


def cmd_host_approvals(args):
    st = _local_admin(_home(args, "host"), "GET", "/admin/api/state")
    aps = st.get("approvals", [])
    if not aps:
        _out("沒有待確認的操作。")
    for a in aps:
        left = int(a["expires"] - time.time())
        _out(f"[{a['id']}] {a['agent'].get('name')} → {a['tool']}（{left} 秒後自動拒絕）\n    {a['summary']}")


def cmd_host_decide(args, approve: bool):
    r = _local_admin(_home(args, "host"), "POST", f"/admin/api/{'approve' if approve else 'deny'}", {"id": args.id})
    _out(("已批准" if approve else "已拒絕") if r.get("ok") else (r.get("error") or "失敗"))


def cmd_host_status(args):
    home = _home(args, "host")
    cfg = read_json(home / "config.json", {})
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{cfg.get('listen_port', 8765)}/healthz", timeout=5) as r:
            st = json.loads(r.read())
        _out(f"運行中：{st['name']}（v{st['version']}），中繼狀態：{st['relay']}")
    except Exception:
        _out("沒有運行。")
    if cfg.get("paused"):
        _out("遠程控制已斷開（rcontrol host resume 恢復）。")
    _out(f"數據目錄：{home}")


# ======================================================================= relay

def cmd_relay_init(args):
    from .relay import init_relay
    home = _home(args, "relay")
    r = init_relay(home, args.listen, args.port, args.public_url or "")
    _out(f"中繼已初始化：{home}")
    _out(f"監聽：{r['config']['listen_host']}:{r['config']['listen_port']}，對外地址：{r['config']['public_url']}")
    if r["admin_token"]:
        _out(f"\n管理令牌（登錄 {r['config']['public_url']}/admin 用，請記下，只顯示這一次）：\n  {r['admin_token']}")


def cmd_relay_run(args):
    from .host import setup_logging
    from .relay import Relay
    home = _home(args, "relay")
    setup_logging(home, args.verbose)
    relay = Relay(home)
    _run_async(relay.run, relay)


def _relay(args):
    from .relay import Relay
    return Relay(_home(args, "relay"))


def cmd_relay_pair_host(args):
    r = _relay(args).create_pair_code(args.name)
    _out(f"配對碼：{r['code']}（10 分鐘內有效，只能用一次）")
    _out(f"在要被控制的電腦上運行：\n  {r['command']}")


def cmd_relay_add_agent(args):
    hosts = [h.strip() for h in args.hosts.split(",") if h.strip()] or ["*"]
    try:
        r = _relay(args).create_agent(args.name, hosts, args.url_token)
    except ValueError as e:
        sys.exit(str(e))
    _out(f"已授權智能體「{args.name}」，可控制：{', '.join(hosts)}")
    _out(f"令牌（只顯示這一次）：\n  {r['token']}")
    _out(f"MCP 地址：{r['mcp_url']}")
    _out(f"REST 地址：{r['rest_url']}")
    if r.get("mcp_url_with_token"):
        _out(f"網址帶令牌（等同密碼，給不能設請求頭的應用）：\n  {r['mcp_url_with_token']}")


def cmd_relay_list(args):
    rl = _relay(args)
    _out("被控電腦：")
    for h in rl.hosts():
        _out(f"  - {h['name']} ({h['id']}) {'[已撤銷]' if h.get('revoked') else ''} {h.get('platform', '')}")
    _out("智能體：")
    for a in rl.agents():
        _out(f"  - {a['name']} ({a['id']}) 可控制 {', '.join(a.get('hosts', []))} "
             f"{'[已撤銷]' if a.get('revoked') else ''}{' [網址令牌]' if a.get('url_token') else ''}")


def cmd_relay_revoke(args):
    ok = _relay(args).revoke(args.kind, args.name)
    _out("已撤銷，運行中的中繼 2 秒內生效。" if ok else "沒找到（或已撤銷）。")


# ======================================================================= main

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rcontrol", description="RC Bridge 遠控橋：讓你的智能體遠程控制授權的電腦")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--home", help="數據目錄（默認 D:\\RemoteControl\\data\\<角色>，或 ~/.rcontrol/<角色>）")
        return sp

    host = sub.add_parser("host", help="被控端（裝在要被控制的電腦上）")
    hs = host.add_subparsers(dest="sub", required=True)
    sp = common(hs.add_parser("init", help="初始化"))
    sp.add_argument("--name", help="電腦名稱")
    sp.add_argument("--port", type=int, default=8765)
    sp.add_argument("--approver", choices=["local", "any"], default=None,
                    help="誰能批准高危操作：local 只有電腦前的人（默認）；any 電腦前的人或你的手機")
    sp.add_argument("--preset-relay", default="", help="預設的中繼地址（配對窗口直接用它）")
    sp.set_defaults(fn=cmd_host_init)
    sp = common(hs.add_parser("pair", help="用中繼生成的配對碼把這台電腦加入中繼"))
    sp.add_argument("--relay", required=True)
    sp.add_argument("--code", required=True)
    sp.add_argument("--name")
    sp.add_argument("--insecure", action="store_true", help="允許 http 中繼（只用於測試）")
    sp.set_defaults(fn=cmd_host_pair)
    sp = common(hs.add_parser("pair-gui", help="彈出窗口輸入配對碼（給不用命令行的人）"))
    sp.add_argument("--relay", default="", help="中繼地址；不填就用安裝時預設的")
    sp.add_argument("--insecure", action="store_true", help="允許 http 中繼（只用於測試）")
    sp.set_defaults(fn=cmd_host_pair_gui)
    sp = common(hs.add_parser("run", help="啟動被控端"))
    sp.add_argument("-v", "--verbose", action="store_true")
    sp.add_argument("--no-gui", action="store_true", help="不顯示本機彈窗、提示條和托盤")
    sp.add_argument("--ui-main-thread", action="store_true", help=argparse.SUPPRESS)
    sp.set_defaults(fn=cmd_host_run)
    sp = common(hs.add_parser("add-agent", help="授權一個直連本機的智能體"))
    sp.add_argument("--name", required=True)
    sp.add_argument("--url-token", action="store_true", help="同時生成網址帶令牌的地址")
    sp.set_defaults(fn=cmd_host_add_agent)
    common(hs.add_parser("list", help="查看本機授權")).set_defaults(fn=cmd_host_list)
    sp = common(hs.add_parser("revoke-agent", help="撤銷直連智能體"))
    sp.add_argument("name")
    sp.set_defaults(fn=cmd_host_revoke)
    sp = common(hs.add_parser("block-agent", help="在本機封鎖某個智能體（包括經中繼來的）"))
    sp.add_argument("name")
    sp.set_defaults(fn=cmd_host_block)
    sp = common(hs.add_parser("unblock-agent", help="解除本機封鎖"))
    sp.add_argument("name")
    sp.set_defaults(fn=cmd_host_unblock)
    sp = common(hs.add_parser("set", help="設置風險等級或單個工具的處理方式：allow / ask / deny"))
    sp.add_argument("target", help="read / input / write / exec / launch / mount，或工具名如 screenshot")
    sp.add_argument("action")
    sp.set_defaults(fn=cmd_host_set)
    common(hs.add_parser("approvals", help="查看待確認的操作")).set_defaults(fn=cmd_host_approvals)
    sp = common(hs.add_parser("approve", help="批准"))
    sp.add_argument("id")
    sp.set_defaults(fn=lambda a: cmd_host_decide(a, True))
    sp = common(hs.add_parser("deny", help="拒絕"))
    sp.add_argument("id")
    sp.set_defaults(fn=lambda a: cmd_host_decide(a, False))
    common(hs.add_parser("status", help="運行狀態")).set_defaults(fn=cmd_host_status)
    sp = common(hs.add_parser("check", help="自檢：截圖、鍵鼠、彈窗、剪貼板、macOS 權限、Linux 桌面會話"))
    sp.add_argument("--no-screenshot", action="store_true", help="不試截圖")
    sp.add_argument("--gui", action="store_true", help="用彈窗顯示結果")
    sp.set_defaults(fn=cmd_host_check)
    sp = common(hs.add_parser("pause", help="一鍵斷開所有遠程控制"))
    sp.add_argument("--gui", action="store_true", help="用彈窗顯示結果（桌面快捷方式用）")
    sp.set_defaults(fn=lambda a: cmd_host_pause(a, True))
    sp = common(hs.add_parser("resume", help="恢復遠程控制"))
    sp.add_argument("--gui", action="store_true", help="用彈窗顯示結果（桌面快捷方式用）")
    sp.set_defaults(fn=lambda a: cmd_host_pause(a, False))
    sp = common(hs.add_parser("toggle", help="一鍵切換：斷開 / 恢復（桌面「遠程控制」圖標用）"))
    sp.add_argument("--gui", action="store_true", help="用彈窗先問再切換（桌面快捷方式用）")
    sp.set_defaults(fn=cmd_host_toggle)
    sp = common(hs.add_parser("consent", help="本機確認設置：誰能批准、彈窗、提示條、托盤"))
    sp.add_argument("--approver", choices=["local", "any"],
                    help="local：只有電腦前的人能批准；any：電腦前的人或手機都能批准")
    sp.add_argument("--popup", choices=["on", "off"])
    sp.add_argument("--banner", choices=["on", "off"])
    sp.add_argument("--tray", choices=["on", "off"])
    sp.add_argument("--show-agent", dest="show_agent", choices=["on", "off"],
                    help="提示條和彈窗上是否寫出是哪個智能體在操作（off：只寫「正在被遠程操作」）")
    sp.add_argument("--banner-sticky", dest="banner_sticky", choices=["on", "off"],
                    help="on：智能體開始操作後紅色提示條一直顯示，遠控橋斷開才消失；off：最後一次操作 20 秒後消失")
    sp.add_argument("--session-approval", dest="session_approval", choices=["on", "off"],
                    help="on：每次開始遠程控制都要電腦前的人在彈窗裡同意，結束控制、斷開或連接中斷後要重新同意")
    sp.add_argument("--enabled", choices=["on", "off"], help="整個本機確認功能")
    sp.set_defaults(fn=cmd_host_consent)

    relay = sub.add_parser("relay", help="中繼（裝在你自己的服務器上）")
    rs = relay.add_subparsers(dest="sub", required=True)
    sp = common(rs.add_parser("init", help="初始化"))
    sp.add_argument("--listen", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8770)
    sp.add_argument("--public-url", help="對外地址，例如 https://rc.example.com")
    sp.set_defaults(fn=cmd_relay_init)
    sp = common(rs.add_parser("run", help="啟動中繼"))
    sp.add_argument("-v", "--verbose", action="store_true")
    sp.set_defaults(fn=cmd_relay_run)
    sp = common(rs.add_parser("pair-host", help="生成被控電腦的配對碼"))
    sp.add_argument("--name", default="電腦")
    sp.set_defaults(fn=cmd_relay_pair_host)
    sp = common(rs.add_parser("add-agent", help="授權一個智能體"))
    sp.add_argument("--name", required=True)
    sp.add_argument("--hosts", default="*", help="可控制的電腦，逗號分隔，* 為全部")
    sp.add_argument("--url-token", action="store_true")
    sp.set_defaults(fn=cmd_relay_add_agent)
    common(rs.add_parser("list", help="查看授權")).set_defaults(fn=cmd_relay_list)
    sp = common(rs.add_parser("revoke", help="撤銷電腦或智能體"))
    sp.add_argument("kind", choices=["host", "agent"])
    sp.add_argument("name")
    sp.set_defaults(fn=cmd_relay_revoke)

    sp = sub.add_parser("bridge", help="stdio↔HTTP 橋，給只支持本地命令接入 MCP 的智能體")
    sp.add_argument("--url", required=True, help="例如 https://rc.example.com/mcp")
    sp.add_argument("--token-env", default="RCONTROL_TOKEN", help="存放令牌的環境變量名")
    sp.set_defaults(fn=lambda a: __import__("rcontrol.bridge", fromlist=["x"]).main_bridge(a.url, a.token_env))
    return p


def main(argv=None):
    if os.name == "nt":
        try:
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    args.fn(args)
