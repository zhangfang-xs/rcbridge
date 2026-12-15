"""跨平台小檢查（不需要桌面）：python tests/test_platform.py

快捷鍵別名、Mac/Linux 會話判斷、環境檢查報告、安裝腳本語法、一鍵安裝包內容。
"""
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rcontrol import osinfo, tools  # noqa: E402

ok = 0
fail = 0


def check(name, cond):
    global ok, fail
    print(("  ✓ " if cond else "  ✗ ") + name)
    if cond:
        ok += 1
    else:
        fail += 1


# 快捷鍵別名
mac, tools.IS_MAC = tools.IS_MAC, True
check("Mac：cmd → command", tools._key("cmd") == "command")
check("Mac：option 保留", tools._key("option") == "option")
tools.IS_MAC = False
check("Windows/Linux：cmd → win", tools._key("cmd") == "win")
check("Windows/Linux：option → alt", tools._key("option") == "alt")
check("其他鍵不變", tools._key("ctrl") == "ctrl" and tools._key("a") == "a")
tools.IS_MAC = mac

# 會話判斷
env = dict(os.environ)
try:
    os.environ["XDG_SESSION_TYPE"] = "wayland"
    os.environ.pop("WAYLAND_DISPLAY", None)
    check("識別 Wayland 會話", sys.platform != "linux" or osinfo.is_wayland())
    os.environ["XDG_SESSION_TYPE"] = "x11"
    os.environ.pop("WAYLAND_DISPLAY", None)
    check("識別 X11 會話", sys.platform != "linux" or not osinfo.is_wayland())
finally:
    os.environ.clear()
    os.environ.update(env)

rows = osinfo.check_report(try_screenshot=False)
check("環境檢查報告有內容", len(rows) >= 2 and all(r[1] in ("ok", "warn", "bad") for r in rows))
check("報告能格式化", "系統" in osinfo.format_report(rows) or len(osinfo.format_report(rows)) > 10)
check("系統名稱非空", bool(osinfo.os_label()))

# 安裝腳本語法
for s in ["install-linux.sh", "uninstall-linux.sh", "install-mac.sh", "uninstall-mac.sh", "install-unix.sh"]:
    r = subprocess.run(["bash", "-n", str(ROOT / "scripts" / s)], capture_output=True)
    check(f"bash -n {s}", r.returncode == 0)

# 一鍵安裝包內容
with tempfile.TemporaryDirectory() as td:
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "build-oneclick.py"), "--relay", "https://example.invalid",
                        "--out", td], capture_output=True, text=True)
    zips = list(Path(td).glob("*.zip"))
    check("能打一鍵安裝包", r.returncode == 0 and len(zips) == 1)
    if zips:
        with zipfile.ZipFile(zips[0]) as zf:
            names = zf.namelist()
            linux = [n for n in names if n.endswith("雙擊安裝（Linux）.sh")]
            check("包裡有 Windows、Mac、Linux 三個入口",
                  any(n.endswith("（Windows）.cmd") for n in names) and any(n.endswith("（Mac）.command") for n in names) and bool(linux))
            check("包裡有 Linux 安裝和卸載腳本",
                  any(n.endswith("scripts/install-linux.sh") for n in names) and any(n.endswith("scripts/uninstall-linux.sh") for n in names))
            if linux:
                info = zf.getinfo(linux[0])
                check("Linux 入口有可執行權限", (info.external_attr >> 16) & 0o111 != 0)
                check("Linux 入口帶上中繼地址", "https://example.invalid" in zf.read(linux[0]).decode("utf-8"))
            check("包裡沒有 __pycache__", not any("__pycache__" in n for n in names))

# 提示條、彈窗：可以不顯示是哪個智能體（rcontrol host consent --show-agent off）
import json  # noqa: E402
import time  # noqa: E402
from rcontrol.cli import main as cli_main  # noqa: E402
from rcontrol.host import DEFAULT_CONSENT  # noqa: E402
from rcontrol.policy import DEFAULT_POLICY  # noqa: E402
from rcontrol.localui import banner_text, popup_heading  # noqa: E402

now = time.time()
act = {"agent": "claude-code-pc", "tool": "screenshot", "ts": now}
pend = {"ap1": {"id": "ap1", "agent": {"name": "codex-pc"}, "tool": "run_command"}}
check("默認不顯示智能體名字", DEFAULT_CONSENT["show_agent"] is False
      and banner_text({}, act, dict(DEFAULT_CONSENT), now) == "正在被遠程操作：截屏"
      and banner_text({}, act, {}, now) == "正在被遠程操作：截屏"
      and "codex" not in popup_heading(pend["ap1"]))
with tempfile.TemporaryDirectory() as td:
    (Path(td) / "config.json").write_text(json.dumps({"local_consent": dict(DEFAULT_CONSENT)}), encoding="utf-8")
    cli_main(["host", "consent", "--home", td, "--show-agent", "off"])
    c = dict(DEFAULT_CONSENT)
    c.update(json.loads((Path(td) / "config.json").read_text(encoding="utf-8"))["local_consent"])
    check("consent --show-agent off 寫進配置，其他開關不變",
          c["show_agent"] is False and c["banner"] is True and c["popup"] is True and c["approver"] == "local")
    t1 = banner_text({}, act, c, now)
    t2 = banner_text(pend, act, c, now)
    t3 = popup_heading(pend["ap1"], c["show_agent"])
    check("關掉後提示條只寫「正在被遠程操作」", t1 == "正在被遠程操作：截屏")
    check("關掉後等確認的提示條、彈窗都不寫名字",
          t2 == "有遠程操作在等你確認：執行命令" and "codex" not in t2 and "codex" not in t3 and "「" not in t3)
    check("不常駐時操作過去 20 秒後提示條消失", banner_text({}, dict(act, ts=now - 60), dict(c, banner_sticky=False), now) is None)
    cli_main(["host", "consent", "--home", td, "--show-agent", "on"])
    c.update(json.loads((Path(td) / "config.json").read_text(encoding="utf-8"))["local_consent"])
    check("consent --show-agent on 改回顯示名字", popup_heading(pend["ap1"], c["show_agent"]).startswith("「codex-pc」"))

# 提示條常駐（rcontrol host consent --banner-sticky on）
old_act = {"agent": "claude-code-pc", "tool": "screenshot", "ts": now - 600, "via": "relay"}
check("默認常駐：操作過去 20 秒後提示條還在，只寫「正在被遠程操作」",
      DEFAULT_CONSENT["banner_sticky"] is True
      and banner_text({}, old_act, dict(DEFAULT_CONSENT), now) == "正在被遠程操作"
      and banner_text({}, old_act, {}, now) == "正在被遠程操作")
check("默認常駐：和中繼短暫斷線提示條不收起", banner_text({}, old_act, dict(DEFAULT_CONSENT), now, relay_connected=False) == "正在被遠程操作")
check("關掉常駐：操作過去 20 秒後提示條消失", banner_text({}, old_act, dict(DEFAULT_CONSENT, banner_sticky=False), now) is None)
with tempfile.TemporaryDirectory() as td:
    (Path(td) / "config.json").write_text(json.dumps({"local_consent": dict(DEFAULT_CONSENT)}), encoding="utf-8")
    cli_main(["host", "consent", "--home", td, "--show-agent", "off", "--banner-sticky", "on"])
    c = dict(DEFAULT_CONSENT)
    c.update(json.loads((Path(td) / "config.json").read_text(encoding="utf-8"))["local_consent"])
    check("consent --banner-sticky on 寫進配置", c["banner_sticky"] is True and c["show_agent"] is False)
    check("常駐：兩次操作之間也一直顯示，只寫「正在被遠程操作」",
          banner_text({}, old_act, c, now, relay_connected=True) == "正在被遠程操作")
    check("常駐：正在操作時仍寫在做什麼", banner_text({}, dict(old_act, ts=now), c, now) == "正在被遠程操作：截屏")
    check("常駐：中繼短暫斷線重連提示條仍在（只有結束控制才收起）", banner_text({}, old_act, c, now, relay_connected=False) == "正在被遠程操作")
    check("常駐：本機直連的操作不受中繼斷開影響",
          banner_text({}, dict(old_act, via="local"), c, now, relay_connected=False) == "正在被遠程操作")
    check("常駐：沒有過操作時不顯示", banner_text({}, {}, c, now) is None)

# 每次控制前要同意（rcontrol host consent --session-approval on|off）
sa = {"id": "ap2", "agent": {"name": "codex-pc"}, "tool": "start_control"}
check("默認每次控制前要同意", DEFAULT_CONSENT["session_approval"] is True)
check("0.3.3 新裝預設：高危操作不再逐項彈窗（write/exec/launch/mount=allow）",
      all(DEFAULT_POLICY["levels"][k] == "allow" for k in ("read","input","write","exec","launch","mount")))
check("同意彈窗：顯示名字時寫出是誰", popup_heading(sa, True) == "「codex-pc」想要遠程控制這台電腦：")
check("同意彈窗：不顯示名字時不寫是誰", popup_heading(sa, False) == "有人想要遠程控制這台電腦：")
check("等同意時提示條", banner_text({"ap2": sa}, {}, {"show_agent": False}, now) == "有遠程操作在等你確認：開始遠程控制這台電腦")
with tempfile.TemporaryDirectory() as td:
    (Path(td) / "config.json").write_text(json.dumps({"local_consent": {"approver": "local"}}), encoding="utf-8")
    cli_main(["host", "consent", "--home", td, "--session-approval", "off"])
    lc = json.loads((Path(td) / "config.json").read_text(encoding="utf-8"))["local_consent"]
    check("consent --session-approval off 寫進配置", lc["session_approval"] is False)

print(f"\n{'全部通過' if not fail else '有失敗'}：{ok} 項" + (f"，失敗 {fail} 項" if fail else ""))
sys.exit(1 if fail else 0)
