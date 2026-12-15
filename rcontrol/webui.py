"""管理頁面（手機也能用）：看在線電腦、管理智能體授權、批准高危操作、看操作日誌。

登錄用管理令牌；登錄後用 HttpOnly Cookie，寫操作要帶 X-RC-CSRF 頭。
命令行可直接用 Authorization: Bearer <管理令牌> 調用 /admin/api/*。
"""

from __future__ import annotations

import secrets
import time
from typing import Any, Protocol

from aiohttp import web

from .security import RateLimiter, token_matches

SESSION_TTL = 12 * 3600


class AdminBackend(Protocol):
    mode: str

    def admin_token_hash(self) -> str: ...
    def admin_state(self) -> dict: ...
    def admin_create_agent(self, name: str, hosts: list[str], url_token: bool) -> dict: ...
    def admin_revoke(self, kind: str, ident: str) -> bool: ...
    def admin_decide(self, approval_id: str, approved: bool, by: str) -> bool: ...
    def admin_pair_code(self, name: str) -> dict: ...
    # 只有被控端有：一鍵斷開 / 恢復（中繼上調用會拋 ValueError）
    # def admin_pause(self, paused: bool, by: str) -> None: ...


def client_ip(request: web.Request) -> str:
    peer = request.remote or ""
    if peer in ("127.0.0.1", "::1"):
        fwd = request.headers.get("X-Forwarded-For", "")
        if fwd:
            return fwd.split(",")[0].strip()
    return peer


def is_https(request: web.Request) -> bool:
    if request.secure:
        return True
    return (request.remote in ("127.0.0.1", "::1")
            and request.headers.get("X-Forwarded-Proto", "").lower() == "https")


def setup_admin(app: web.Application, backend: AdminBackend) -> None:
    sessions: dict[str, dict] = {}
    limiter = RateLimiter(limit=8, window=300)

    def _session(request: web.Request) -> dict | None:
        sid = request.cookies.get("rc_admin")
        s = sessions.get(sid or "")
        if s and s["exp"] > time.time():
            return s
        if sid:
            sessions.pop(sid, None)
        return None

    def _auth(request: web.Request, write: bool) -> str | None:
        h = request.headers.get("Authorization", "")
        if h.lower().startswith("bearer "):
            tok = h[7:].strip()
            if token_matches(tok, backend.admin_token_hash()):
                return "cli"
            limiter.fail(client_ip(request))
            return None
        s = _session(request)
        if not s:
            return None
        if write and request.headers.get("X-RC-CSRF") != s["csrf"]:
            return None
        return "web"

    async def page(request):
        return web.Response(text=ADMIN_HTML, content_type="text/html",
                            headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                                     "Content-Security-Policy": "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'",
                                     "Referrer-Policy": "no-referrer"})

    async def login(request):
        ip = client_ip(request)
        if limiter.blocked(ip):
            return web.json_response({"ok": False, "error": "嘗試次數過多，請 5 分鐘後再試"}, status=429)
        try:
            data = await request.json()
        except Exception:
            data = {}
        tok = str(data.get("token", "")).strip()
        if not tok or not token_matches(tok, backend.admin_token_hash()):
            limiter.fail(ip)
            return web.json_response({"ok": False, "error": "管理令牌不對"}, status=401)
        sid = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(16)
        sessions[sid] = {"exp": time.time() + SESSION_TTL, "csrf": csrf}
        resp = web.json_response({"ok": True})
        resp.set_cookie("rc_admin", sid, max_age=SESSION_TTL, httponly=True, samesite="Strict",
                        secure=is_https(request), path="/admin")
        return resp

    async def logout(request):
        sessions.pop(request.cookies.get("rc_admin", ""), None)
        resp = web.json_response({"ok": True})
        resp.del_cookie("rc_admin", path="/admin")
        return resp

    async def state(request):
        who = _auth(request, write=False)
        if not who:
            return web.json_response({"ok": False, "error": "未登錄"}, status=401)
        st = backend.admin_state()
        st["ok"] = True
        st["mode"] = backend.mode
        s = _session(request)
        if s:
            st["csrf"] = s["csrf"]
        return web.json_response(st, dumps=_dumps)

    async def action(request):
        who = _auth(request, write=True)
        if not who:
            return web.json_response({"ok": False, "error": "未登錄或缺少 CSRF"}, status=401)
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "請求格式錯誤"}, status=400)
        act = request.match_info["action"]
        try:
            if act == "approve" or act == "deny":
                ok = backend.admin_decide(str(data.get("id")), act == "approve", f"管理頁({who})")
                return web.json_response({"ok": ok, "error": "" if ok else "找不到這個請求，可能已超時"})
            if act == "revoke":
                ok = backend.admin_revoke(str(data.get("kind")), str(data.get("id")))
                return web.json_response({"ok": ok})
            if act == "end_control":
                fn = getattr(backend, "admin_end_control", None)
                if fn is None:
                    raise ValueError("只有中繼管理頁能遠程結束控制")
                return web.json_response({"ok": fn(str(data.get("id")), f"管理頁({who})")})
            if act == "create_agent":
                name = str(data.get("name", "")).strip()
                if not name:
                    return web.json_response({"ok": False, "error": "請填名稱"}, status=400)
                hosts = [h.strip() for h in str(data.get("hosts", "*")).split(",") if h.strip()] or ["*"]
                res = backend.admin_create_agent(name, hosts, bool(data.get("url_token")))
                return web.json_response({"ok": True, **res}, dumps=_dumps)
            if act in ("pause", "resume"):
                fn = getattr(backend, "admin_pause", None)
                if fn is None:
                    raise ValueError("只有被控電腦本機的管理頁能斷開或恢復遠程控制")
                fn(act == "pause", f"管理頁({who})")
                return web.json_response({"ok": True})
            if act == "pair_code":
                name = str(data.get("name", "")).strip()
                return web.json_response({"ok": True, **backend.admin_pair_code(name)}, dumps=_dumps)
        except ValueError as e:
            return web.json_response({"ok": False, "error": str(e)}, status=400)
        return web.json_response({"ok": False, "error": "未知操作"}, status=404)

    app.router.add_get("/admin", page)
    app.router.add_post("/admin/login", login)
    app.router.add_post("/admin/logout", logout)
    app.router.add_get("/admin/api/state", state)
    app.router.add_post("/admin/api/{action}", action)


def _dumps(o: Any) -> str:
    import json
    return json.dumps(o, ensure_ascii=False, default=str)


ADMIN_HTML = r"""<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>遠控橋 管理</title>
<style>
:root{color-scheme:light dark;--b:#8884;--a:#2563eb;--r:#dc2626;--g:#16a34a}
body{font-family:system-ui,-apple-system,"PingFang TC","Microsoft JhengHei",sans-serif;margin:0;padding:12px;max-width:900px;margin:auto;line-height:1.5}
h1{font-size:20px;margin:8px 0}h2{font-size:16px;margin:18px 0 6px;border-bottom:1px solid var(--b);padding-bottom:4px}
.card{border:1px solid var(--b);border-radius:10px;padding:10px;margin:8px 0}
button{font-size:15px;padding:8px 14px;border-radius:8px;border:1px solid var(--b);background:transparent;cursor:pointer;margin:2px}
button.p{background:var(--a);color:#fff;border:0}button.d{background:var(--r);color:#fff;border:0}button.ok{background:var(--g);color:#fff;border:0}
input{font-size:15px;padding:8px;border-radius:8px;border:1px solid var(--b);width:100%;box-sizing:border-box;margin:4px 0;background:transparent;color:inherit}
.muted{opacity:.7;font-size:13px}.tag{font-size:12px;padding:1px 6px;border-radius:6px;border:1px solid var(--b)}
.on{color:var(--g)}.off{opacity:.6}pre{white-space:pre-wrap;word-break:break-all;font-size:12px;margin:4px 0}
.row{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap}
code{word-break:break-all}
</style></head><body>
<h1>遠控橋 管理</h1>
<div id="login" class="card" style="display:none">
  <div>輸入管理令牌登錄（只在初始化時顯示過一次）。</div>
  <input id="tok" type="password" placeholder="rcadm_..." autocomplete="current-password">
  <button class="p" onclick="doLogin()">登錄</button> <span id="lerr" class="muted"></span>
</div>
<div id="main" style="display:none">
  <div class="row"><span class="muted" id="mode"></span><button onclick="logout()">退出</button></div>
  <div id="pausebox" class="card" style="display:none"></div>
  <h2>待確認操作 <span id="apn" class="tag">0</span></h2><div id="aps"></div>
  <div id="hostsec"><h2>被控電腦</h2><div id="hosts"></div>
    <div class="card"><div>新增被控電腦：先生成配對碼，10 分鐘內在那台電腦上用。</div>
    <input id="pname" placeholder="電腦名稱，例如 home-pc"><button onclick="pairCode()">生成配對碼</button><pre id="pout"></pre></div></div>
  <h2>智能體授權</h2><div id="agents"></div>
  <div class="card"><div>新增智能體（令牌只顯示這一次）</div>
    <input id="aname" placeholder="名稱，例如 claude-phone">
    <input id="ahosts" placeholder="允許控制的電腦，逗號分隔，* 表示全部" value="*">
    <label class="muted"><input type="checkbox" id="aurl" style="width:auto"> 生成「網址帶令牌」的接入地址（給不能設置請求頭的手機應用用，網址等同密碼）</label><br>
    <button class="p" onclick="createAgent()">生成</button><pre id="aout"></pre></div>
  <h2>最近操作日誌</h2><div id="audit"></div>
</div>
<script>
let S=null;
async function api(path,body){const h={'Content-Type':'application/json'};if(S&&S.csrf)h['X-RC-CSRF']=S.csrf;
 const r=await fetch(path,{method:body===undefined?'GET':'POST',headers:h,body:body===undefined?undefined:JSON.stringify(body),credentials:'same-origin'});
 let j={};try{j=await r.json()}catch(e){};j._status=r.status;return j}
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function t(ts){if(!ts)return'';const d=typeof ts==='number'?new Date(ts*1000):new Date(ts);return d.toLocaleString()}
async function doLogin(){const r=await api('/admin/login',{token:document.getElementById('tok').value});
 if(r.ok){document.getElementById('tok').value='';load()}else document.getElementById('lerr').textContent=r.error||'失敗'}
async function logout(){await api('/admin/logout',{});S=null;show(false)}
function show(on){document.getElementById('login').style.display=on?'none':'block';document.getElementById('main').style.display=on?'block':'none'}
async function load(){const r=await api('/admin/api/state');if(r._status===401){show(false);return}S=r;show(true);render()}
function render(){
 document.getElementById('mode').textContent=S.mode==='relay'?'中繼模式':'被控端本機模式（'+esc(S.host_name||'')+'）';
 const aps=S.approvals||[];document.getElementById('apn').textContent=aps.length;
 document.getElementById('aps').innerHTML=aps.length?aps.map(a=>`<div class="card"><div><b>${esc(a.agent&&a.agent.name)}</b> 想在 <b>${esc(a.host||'本機')}</b> 上 <b>${esc(a.tool)}</b></div>
  <pre>${esc(a.summary)}</pre><div class="muted">${esc(a.reason)} · ${Math.max(0,Math.round(a.expires-Date.now()/1000))} 秒後自動拒絕</div>
  ${(S.mode==='relay'&&a.remote_can_approve===false)?'<div class="muted"><b>需要對方在電腦上確認</b>（這台電腦設置為只能由電腦前的人批准）</div>':`<button class="ok" onclick="decide('approve','${esc(a.id)}')">批准</button><button class="d" onclick="decide('deny','${esc(a.id)}')">拒絕</button>`}</div>`).join(''):'<div class="muted">沒有待確認的操作</div>';
 const pb=document.getElementById('pausebox');if(S.mode==='relay'){pb.style.display='none'}else{pb.style.display='block';
  pb.innerHTML=S.paused?'<b>遠程控制已斷開</b>：所有智能體都不能操作這台電腦。 <button class="ok" onclick="pause(false)">恢復遠程控制</button>'
   :'遠程控制開著（'+esc(S.relay||'')+'）。 <button class="d" onclick="pause(true)">斷開所有遠程控制</button>'}
 const hs=document.getElementById('hostsec');if(S.mode!=='relay'){hs.style.display='none'}else{hs.style.display='block';
 document.getElementById('hosts').innerHTML=(S.hosts||[]).map(h=>`<div class="card row"><div><b>${esc(h.name)}</b> <span class="${h.online?'on':'off'}">${h.online?'● 在線':'○ 離線'}</span>
  ${h.revoked?'<span class="tag">已撤銷</span>':''}${(!h.online&&h.offline_reason)?'<span class="tag">'+esc(h.offline_reason)+'</span>':''}<div class="muted">${esc(h.platform||'')} · ${esc(h.id)}</div></div><div>${(h.online&&!h.revoked)?`<button onclick="endControl('${esc(h.id)}')">結束控制</button> `:''}${h.revoked?'':`<button class="d" onclick="revoke('host','${esc(h.id)}')">撤銷</button>`}</div></div>`).join('')||'<div class="muted">還沒有配對的電腦</div>'}
 document.getElementById('agents').innerHTML=(S.agents||[]).map(a=>`<div class="card row"><div><b>${esc(a.name)}</b> ${a.revoked?'<span class="tag">已撤銷</span>':''}
  <div class="muted">${a.hosts?'可控制：'+esc(a.hosts.join(', '))+' · ':''}${a.url_token?'網址令牌 · ':''}最近使用：${esc(t(a.last_used)||'從未')}</div></div>
  ${a.revoked?'':`<button class="d" onclick="revoke('agent','${esc(a.id)}')">撤銷</button>`}</div>`).join('')||'<div class="muted">還沒有授權的智能體</div>';
 document.getElementById('audit').innerHTML=(S.audit||[]).slice().reverse().slice(0,60).map(e=>`<div class="card"><div class="row"><span><b>${esc(e.agent)}</b> → ${esc(e.host||'')} <b>${esc(e.tool||e.event||'')}</b></span><span class="muted">${esc(e.ts)}</span></div>
  <div class="muted">${esc(e.decision||'')} ${e.ok===false?'· 失敗':''} ${e.error?esc(e.error):''}</div></div>`).join('')||'<div class="muted">暫無</div>';
}
async function pause(on){const r=await api('/admin/api/'+(on?'pause':'resume'),{});if(!r.ok)alert(r.error||'失敗');load()}
async function decide(k,id){const r=await api('/admin/api/'+k,{id});if(!r.ok)alert(r.error||'失敗');load()}
async function endControl(id){const r=await api('/admin/api/end_control',{id});if(!r.ok)alert(r.error||'失敗');else alert('已結束控制：對方屏幕上的提示條已收起，下次有操作時會再出現。');load()}
async function revoke(kind,id){if(!confirm('確定撤銷？撤銷後立即失效。'))return;await api('/admin/api/revoke',{kind,id});load()}
async function createAgent(){const r=await api('/admin/api/create_agent',{name:document.getElementById('aname').value,hosts:document.getElementById('ahosts').value,url_token:document.getElementById('aurl').checked});
 const o=document.getElementById('aout');if(!r.ok){o.textContent=r.error||'失敗';return}
 o.textContent='令牌（只顯示一次）：\n'+r.token+'\n\nMCP 地址：\n'+r.mcp_url+(r.mcp_url_with_token?'\n\n網址帶令牌的地址（等同密碼）：\n'+r.mcp_url_with_token:'');load()}
async function pairCode(){const r=await api('/admin/api/pair_code',{name:document.getElementById('pname').value});
 document.getElementById('pout').textContent=r.ok?('配對碼：'+r.code+'\n有效期到：'+t(r.expires)+'\n在那台電腦上運行：\n'+r.command):(r.error||'失敗')}
load();setInterval(()=>{if(S)load()},4000);
</script></body></html>
"""
