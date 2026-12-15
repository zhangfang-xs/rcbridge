#!/usr/bin/env python3
"""把一鍵安裝包整理成下載頁要放的一組文件（給 https://relay.example.com/download/ 用）。

用法（在項目根目錄，先用 build-oneclick.py --standalone 打好安裝包）：
    python3 scripts/build-download-page.py --from 安裝包目錄 --out 下載頁目錄

--from 目錄裡要有 build-oneclick.py 生成的：
    遠控橋一鍵安裝-<域名>-windows-x64.zip  -macos.zip  -linux-x64.zip  以及普通版 遠控橋一鍵安裝-<域名>.zip

--out 目錄裡生成（文件名只用英文字母，網址裡不用轉碼）：
    rcbridge-<版本>-windows-x64.zip  rcbridge-<版本>-macos.zip  rcbridge-<版本>-linux-x64.zip
    rcbridge-<版本>-python.zip  index.html  SHA256SUMS.txt
整個目錄原樣放進服務器的下載目錄即可。
"""
from __future__ import annotations

import argparse
import hashlib
import html
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# (來源文件名結尾, 頁面上的文件名結尾, 標題, 說明)
ITEMS = [
    ("-windows-x64.zip", "windows-x64.zip", "Windows",
     "Windows 10 / 11（64 位），不需要 Python。解壓後雙擊「雙擊安裝（Windows）.cmd」。"),
    ("-macos.zip", "macos.zip", "Mac",
     "Apple 芯片和 Intel 都可以，不需要 Python。解壓後雙擊「雙擊安裝（Mac）.command」；"
     "提示無法打開時，到「系統設置 → 隱私與安全性」點「仍要打開」。"),
    ("-linux-x64.zip", "linux-x64.zip", "Linux",
     "64 位，不需要 Python。解壓後右鍵「雙擊安裝（Linux）.sh」→「作為程序運行」。"),
    (".zip", "python.zip", "普通版（需要 Python）",
     "給上面三個用不了的電腦：Windows / Mac / Linux 通用，電腦上要有 Python 3.10 以上，安裝時會聯網下載依賴。"),
]


def version() -> str:
    m = re.search(r'__version__\s*=\s*"([^"]+)"', (ROOT / "rcontrol" / "__init__.py").read_text("utf-8"))
    if not m:
        sys.exit("讀不到 rcontrol/__init__.py 裡的版本號")
    return m.group(1)


def whats_new(ver: str) -> list[str]:
    """CHANGELOG.md 裡這個版本的要點（每條取粗體標題和第一句）。"""
    p = ROOT / "CHANGELOG.md"
    if not p.exists():
        return []
    text = p.read_text("utf-8")
    m = re.search(rf"^## {re.escape(ver)}\b.*?$(.*?)(?=^## |\Z)", text, re.S | re.M)
    if not m:
        return []
    out = []
    for line in m.group(1).splitlines():
        if line.startswith("- "):  # 只取頂層條目，縮進的細節（命令參數）不上頁面
            line = re.sub(r"`([^`]*)`", r"\1", line[2:])
            line = re.sub(r"\*\*([^*]*)\*\*", r"\1", line).replace("： ", "：")
            out.append(line.split("。")[0] + "。")
    return out


def fmt_size(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB" if n >= 1024 * 1024 else f"{max(1, round(n / 1024))} KB"


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_source(src: Path, suffix: str) -> Path:
    cands = sorted(p for p in src.glob("遠控橋一鍵安裝-*.zip") if p.name.endswith(suffix))
    if suffix == ".zip":  # 普通版：名字裡沒有系統後綴，也不是「手機也可批准」那份
        cands = [p for p in cands if not re.search(r"-(windows-x64|macos|linux-x64)\.zip$", p.name)
                 and "手機也可批准" not in p.name]
    else:
        cands = [p for p in cands if "手機也可批准" not in p.name]
    if len(cands) != 1:
        sys.exit(f"在 {src} 裡找 *{suffix} 找到 {len(cands)} 個：{[p.name for p in cands]}")
    return cands[0]


CSS = """
:root{color-scheme:light dark;--bg:#f6f7f9;--card:#fff;--text:#1d2129;--muted:#5c6370;--line:#e3e6eb;--accent:#2563eb}
@media (prefers-color-scheme:dark){:root{--bg:#15171a;--card:#1e2125;--text:#e8eaed;--muted:#a0a6ad;--line:#2e3238;--accent:#60a5fa}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.6 -apple-system,"PingFang TC","Microsoft JhengHei","Noto Sans CJK TC",sans-serif}
main{max-width:760px;margin:0 auto;padding:32px 20px 48px}
h1{font-size:26px;margin:0 0 4px}
.sub{color:var(--muted);margin:0 0 24px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin:12px 0}
.row{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap}
.card h2{font-size:18px;margin:0}
.card p{margin:8px 0 0;color:var(--muted);font-size:15px}
a.btn{display:inline-block;background:var(--accent);color:#fff;text-decoration:none;padding:8px 16px;border-radius:8px;font-weight:600;white-space:nowrap}
.meta{font-size:13px;color:var(--muted);margin-top:6px;word-break:break-all}
h3{font-size:17px;margin:28px 0 8px}
ul{margin:0;padding-left:20px}
li{margin:4px 0}
footer{margin-top:28px;font-size:13px;color:var(--muted)}
footer a{color:var(--accent)}
"""


def page(ver: str, rows: list[tuple[str, str, str, int, str]], news: list[str]) -> str:
    e = html.escape
    cards = []
    for title, desc, name, size, digest in rows:
        cards.append(f"""<div class="card"><div class="row"><h2>{e(title)}</h2>
<a class="btn" href="{e(name)}" download>下載 · {e(fmt_size(size))}</a></div>
<p>{e(desc)}</p><div class="meta">{e(name)} · SHA256 {e(digest)}</div></div>""")
    news_html = ""
    if news:
        news_html = "<h3>這一版新增</h3><ul>" + "".join(f"<li>{e(n)}</li>" for n in news) + "</ul>"
    today = time.strftime("%Y-%m-%d", time.gmtime())
    return f"""<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>遠控橋 {e(ver)} 下載</title><style>{CSS}</style></head>
<body><main>
<h1>遠控橋 {e(ver)}</h1>
<p class="sub">被控端安裝包，中繼地址已經寫好。安裝完輸入對方給你的配對碼即可。更新日期 {today}</p>
{''.join(cards)}
{news_html}
<h3>安裝前</h3>
<ul>
<li>先把壓縮包解壓，再在解壓出來的文件夾裡雙擊安裝，不要在壓縮包裡直接雙擊。</li>
<li>被遠程操作時屏幕上有紅色提示條，隨時可以點「斷開」。</li>
</ul>
<footer>校驗碼：<a href="SHA256SUMS.txt">SHA256SUMS.txt</a></footer>
</main></body></html>
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="src", required=True, help="build-oneclick.py 的輸出目錄")
    ap.add_argument("--out", required=True, help="下載頁文件輸出目錄（會先清空）")
    a = ap.parse_args()
    ver = version()
    src, out = Path(a.src), Path(a.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    rows = []
    for suffix, tail, title, desc in ITEMS:
        s = find_source(src, suffix)
        name = f"rcbridge-{ver}-{tail}"
        shutil.copyfile(s, out / name)
        p = out / name
        rows.append((title, desc, name, p.stat().st_size, sha256(p)))

    (out / "index.html").write_text(page(ver, rows, whats_new(ver)), "utf-8")
    sums = "".join(f"{d}  {n}\n" for _, _, n, _, d in rows)
    (out / "SHA256SUMS.txt").write_text(sums, "utf-8")
    for _, _, n, size, d in rows:
        print(f"{n}\t{size}\t{d}")
    print(f"已生成下載頁：{out}（版本 {ver}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
