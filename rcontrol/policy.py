"""被控端的安全策略：每個工具按風險分級，決定 允許 / 需確認 / 拒絕。

注意：命令黑名單只是減速帶，不是沙箱。真正的保護是「執行命令」默認需要你確認。
"""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path
from typing import Any

ALLOW, ASK, DENY = "allow", "ask", "deny"

DEFAULT_POLICY: dict[str, Any] = {
    # 風險等級 → 默認處理方式
    # 0.3.3 起，新裝預設不再逐項彈窗：開始控制時彈一次「開始遠程控制」（見
    # local_consent.session_approval，預設開），同意之後控制端就能在這台電腦上
    # 執行命令、寫文件、打開程序，不再每次彈窗；整個過程屏幕頂部的紅色提示條一直在，
    # 隨時可按「斷開」結束。要恢復成每個高危操作都要確認：rcontrol host set exec ask
    # （write / launch / mount 同理）。
    "levels": {
        "read": ALLOW,     # 看信息、讀文件、截圖
        "input": ALLOW,    # 鼠標、鍵盤、寫剪貼板
        "write": ALLOW,    # 寫文件、建目錄（0.3.3 起預設 allow）
        "exec": ALLOW,     # 執行命令（0.3.3 起預設 allow）
        "launch": ALLOW,   # 打開程序 / 文件 / 網址（0.3.3 起預設 allow）
        "mount": ALLOW,    # 掛載的第三方 MCP 工具（0.3.3 起預設 allow）
    },
    # 單個工具覆蓋，例如 {"screenshot": "ask", "run_command": "allow"}
    "tool_overrides": {},
    # 只允許這些智能體（按名稱或 id，"*" 表示全部已授權的）
    "allowed_agents": ["*"],
    # 被控端本地封鎖名單：即使中繼放行也拒絕
    "blocked_agents": [],
    # 文件工具只能訪問這些目錄（空 = 不限制，但仍受 deny_paths 約束）
    "allow_roots": [],
    # 永遠拒絕訪問的路徑（按每一級目錄名/文件名匹配，不分大小寫）
    "deny_paths": [
        ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".config/gcloud",
        ".env", ".env.*", "*.pem", "*.key", "*.pfx", "*.p12", "*.kdbx", "*.ppk",
        "id_rsa*", "id_ed25519*", "id_ecdsa*", "credentials", "credentials.*",
        "secret", "secrets", "secret.*", "secrets.*", "*.secret", "Login Data", "Cookies", "Local State",
        "wallet.dat", "*.keystore",
    ],
    # 命令中出現這些（正則，不分大小寫）直接拒絕
    "deny_commands": [
        r"\bformat(\.com)?\s+[a-z]:",
        r"\bdiskpart\b",
        r"\bmkfs(\.\w+)?\b",
        r"\bdd\s+[^|]*\bof=/dev/",
        r"\brm\s+-[a-z]*r[a-z]*\s+(-[a-z]+\s+)*(/|~|\*|/\*)(\s|$)",
        r"\b(rd|rmdir)\s+/s\s+/q\s+[a-z]:\\?\s*$",
        r"\bdel\s+(/[a-z]\s+)*[a-z]:\\\*",
        r"\bvssadmin\s+delete\b",
        r"\bwbadmin\s+delete\b",
        r"\bbcdedit\b",
        r"\bcipher\s+/w\b",
        r"\bwevtutil\s+cl\b",
        r"\bclear-eventlog\b",
        r"\bset-mppreference\b",
        r"\breg\s+delete\s+hklm\b",
        r"\bnet\s+user\s+\S+\s+\S*\s*/add\b",
        r"\b(shutdown|stop-computer|restart-computer)\b",
        r"(^|[\s\\/\"'])\.ssh([\\/\s\"']|$)",
        r"\bid_(rsa|ed25519|ecdsa)\b",
        r"(^|[\s\\/\"'])\.env([\s\"']|$)",
        r"\brcontrol\b.*\b(secrets|agents)\.json\b",
    ],
    "approval_timeout_sec": 120,
    "command_timeout_sec": 120,
    "max_read_bytes": 5_000_000,
}


def merged_policy(user_policy: dict | None) -> dict:
    p = {k: (v.copy() if isinstance(v, (dict, list)) else v) for k, v in DEFAULT_POLICY.items()}
    for k, v in (user_policy or {}).items():
        if isinstance(v, dict) and isinstance(p.get(k), dict):
            p[k].update(v)
        else:
            p[k] = v
    return p


def _norm(path: str) -> str:
    p = os.path.realpath(os.path.abspath(os.path.expanduser(path)))
    return os.path.normcase(p)


def _is_within(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # 不同盤符
        return False


class Policy:
    def __init__(self, policy: dict, protected_dirs: list[Path]):
        self.p = policy
        self.protected = [_norm(str(d)) for d in protected_dirs]
        self._cmd_res = [re.compile(r, re.IGNORECASE) for r in policy.get("deny_commands", [])]

    # ---- 智能體 ----
    def agent_allowed(self, agent: dict) -> tuple[bool, str]:
        names = {agent.get("id", ""), agent.get("name", "")}
        blocked = set(self.p.get("blocked_agents", []))
        if names & blocked:
            return False, "這個智能體已在本機封鎖名單中"
        allowed = set(self.p.get("allowed_agents", ["*"]))
        if "*" in allowed or names & allowed:
            return True, ""
        return False, "這個智能體不在本機允許名單中"

    # ---- 路徑 ----
    def check_path(self, raw: str) -> tuple[bool, str]:
        if not raw:
            return False, "路徑為空"
        path = _norm(raw)
        for d in self.protected:
            if _is_within(path, d):
                return False, "不允許訪問遠控軟件自己的數據目錄"
        roots = [_norm(r) for r in self.p.get("allow_roots", [])]
        if roots and not any(_is_within(path, r) for r in roots):
            return False, "路徑不在允許的目錄範圍內"
        parts = [x for x in re.split(r"[\\/]+", path) if x]
        joined = "/".join(parts).lower()
        for pat in self.p.get("deny_paths", []):
            pat_l = pat.lower()
            if "/" in pat_l:
                if pat_l in joined:
                    return False, f"路徑命中受保護規則：{pat}"
                continue
            for part in parts:
                if fnmatch.fnmatch(part.lower(), pat_l):
                    return False, f"路徑命中受保護規則：{pat}"
        return True, ""

    # ---- 命令 ----
    def check_command(self, cmd: str) -> tuple[bool, str]:
        for rx in self._cmd_res:
            if rx.search(cmd or ""):
                return False, f"命令命中高危規則：{rx.pattern}"
        return True, ""

    # ---- 總決策 ----
    def decide(self, tool, args: dict, agent: dict) -> tuple[str, str]:
        ok, why = self.agent_allowed(agent)
        if not ok:
            return DENY, why
        for name in tool.path_args:
            val = args.get(name)
            if val:
                ok, why = self.check_path(str(val))
                if not ok:
                    return DENY, why
        if tool.command_arg:
            ok, why = self.check_command(str(args.get(tool.command_arg, "")))
            if not ok:
                return DENY, why
            cwd = args.get("cwd")
            if cwd:
                ok, why = self.check_path(str(cwd))
                if not ok:
                    return DENY, why
        override = self.p.get("tool_overrides", {}).get(tool.name)
        if override in (ALLOW, ASK, DENY):
            return override, "按工具單獨設置"
        action = self.p.get("levels", {}).get(tool.level, ASK)
        if action not in (ALLOW, ASK, DENY):
            action = ASK
        return action, f"風險等級 {tool.level}"
