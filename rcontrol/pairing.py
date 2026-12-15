"""被控端加入中繼（命令行和配對窗口共用）。"""
from __future__ import annotations

import json
import platform
import socket
import urllib.error
import urllib.request
from pathlib import Path

from .config import client_ssl_context, load_secrets, read_json, save_secrets, write_json


class PairError(Exception):
    pass


def check_relay_url(relay: str, insecure: bool = False) -> str:
    from .host import is_loopback_url
    relay = (relay or "").strip().rstrip("/")
    if not relay:
        raise PairError("沒有中繼地址")
    if "://" not in relay:
        relay = "https://" + relay
    if not relay.startswith("https://") and not is_loopback_url(relay) and not insecure:
        raise PairError("中繼地址必須是 https://（全程加密）。僅測試時可加 --insecure。")
    return relay


def pair_host(home: Path, relay: str, code: str, name: str | None = None,
              insecure: bool = False, timeout: float = 20) -> dict:
    """用配對碼把這台電腦加入中繼，成功後把中繼地址和電腦令牌寫進本機配置。"""
    cfg = read_json(home / "config.json", None)
    if cfg is None:
        raise PairError("請先運行 rcontrol host init")
    relay = check_relay_url(relay, insecure)
    code = (code or "").strip()
    if not code:
        raise PairError("請輸入配對碼")
    body = json.dumps({"code": code, "name": (name or "").strip() or cfg.get("name"),
                       "platform": f"{platform.system()} {platform.release()} / {socket.gethostname()}"}).encode()
    req = urllib.request.Request(relay + "/api/v1/pair/host", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout,
                                    context=client_ssl_context() if relay.startswith("https://") else None) as r:
            res = json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error")
        except Exception:
            msg = f"HTTP {e.code}"
        raise PairError(f"配對失敗：{msg}") from None
    except Exception as e:
        raise PairError(f"連不上中繼（{relay}）：{e}") from None
    sec = load_secrets(home / "secrets.json")
    sec["host_token"] = res["host_token"]
    save_secrets(home / "secrets.json", sec)
    cfg = read_json(home / "config.json", cfg)  # 重新讀，避免覆蓋別的進程剛寫的設置
    cfg["relay_url"] = relay
    cfg["relay_host_id"] = res["host_id"]
    cfg["name"] = res["host_name"]
    if insecure:
        cfg["allow_insecure_relay"] = True
    write_json(home / "config.json", cfg, private=True)
    return {"relay": relay, "host_name": res["host_name"], "host_id": res["host_id"]}
