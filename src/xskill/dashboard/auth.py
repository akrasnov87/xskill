"""dashboard/auth.py — P2-2.2 登录与角色（D2 + Q2a）

身份复用不另造：
- 普通用户登录 = ``user_name`` + **dashboard token**。token 在 ``xskill connect
  --name`` 注册成功时由 server 发放（存 clients.dashboard_token，client 侧打印
  一次），跨设备同 name 同 token。
- admin = ``dashboard.admins`` 名单（user_name 列表）+ 单独强口令
  ``dashboard.admin_password``。口令为空 = admin 登录关闭（显式，非默认开）。

会话 = HMAC-SHA256 签名 cookie（无服务端 session 表）：
``base64url(json{u,role,exp}) . base64url(hmac)``。secret 随机生成落
``~/.xskill/dashboard_secret.json``（0600），server 重启会话仍有效。

角色enforcement走 FastAPI dependency（``require_user`` / ``require_admin``），
写路由本身只在 serve 内置形态挂载（D4）——依赖是第二道闸，不是唯一闸。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

logger = logging.getLogger("xskill.dashboard.auth")

SESSION_COOKIE = "xskill_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600

# Срок действия ссылок входа без пароля: чтобы пользователь успел скопировать из терминала и открыть, но не для длительного злоупотребления при утечке ссылки.
LOGIN_LINK_TTL_SECONDS = 600


# ---------------------------------------------------------------------------
# персистентность secret
# ---------------------------------------------------------------------------

def ensure_dashboard_secret(path: Path | str) -> str:
    """读取（或生成并 0600 落盘）dashboard 会话签名 secret。"""
    path = Path(path)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            sec = data.get("secret")
            if isinstance(sec, str) and sec:
                return sec
        except (json.JSONDecodeError, OSError):
            logger.warning("dashboard secret 文件损坏,重新生成: %s", path)
    sec = secrets.token_hex(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"secret": sec}), encoding="utf-8")
    path.chmod(0o600)
    return sec


# ---------------------------------------------------------------------------
# подпись сессии
# ---------------------------------------------------------------------------

def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode(
        "ascii", errors="strict"
    ).rstrip("=")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class SessionSigner:
    def __init__(self, secret: str):
        self._key = secret.encode()

    def _signed(self, payload_dict: dict) -> str:
        payload = json.dumps(payload_dict, separators=(",", ":")).encode()
        signature = hmac.new(self._key, payload, hashlib.sha256).digest()
        return f"{_b64e(payload)}.{_b64e(signature)}"

    def _verified(self, token: str) -> Optional[dict]:
        """签名合法且未过期 → payload dict；否则 None。"""
        try:
            p64, s64 = token.split(".", 1)
            payload = _b64d(p64)
            signature = _b64d(s64)
        except (ValueError, TypeError):
            return None
        want = hmac.new(self._key, payload, hashlib.sha256).digest()
        if not hmac.compare_digest(signature, want):
            return None
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            return None
        if int(data.get("exp", 0)) < time.time():
            return None
        return data

    def sign(self, user: str, role: str, *, ttl: int = SESSION_TTL_SECONDS) -> str:
        return self._signed({"u": user, "r": role, "exp": int(time.time()) + ttl})

    def verify(self, token: str) -> Optional[dict]:
        """合法且未过期 → {"user":…, "role":…}；否则 None。"""
        data = self._verified(token)
        # одноразовый токен ссылки входа нельзя использовать как cookie сессии (без прохода через шлюз обмена нет гарантии однократности).
        if data is None or data.get("ott"):
            return None
        return {"user": data.get("u", ""), "role": data.get("r", "")}

    def sign_login_link(self, user: str, *,
                        ttl: int = LOGIN_LINK_TTL_SECONDS) -> str:
        return self._signed({
            "u": user, "r": "user", "ott": secrets.token_hex(8),
            "exp": int(time.time()) + ttl,
        })

    def verify_login_link(self, token: str) -> Optional[dict]:
        """合法、未过期且带 ott 标记 → {"user", "link_id"}；否则 None。"""
        data = self._verified(token)
        if data is None or not data.get("ott"):
            return None
        return {"user": data.get("u", ""), "link_id": str(data["ott"])}


# ---------------------------------------------------------------------------
# auth-контекст уровня модуля (инжектируется при mount, эндпоинты читают его через зависимости)
# ---------------------------------------------------------------------------

class _AuthContext:
    def __init__(self):
        self.signer: SessionSigner | None = None
        self.admins: list[str] = []
        self.admin_password: str = ""
        # link_id → момент истечения. Однократность опирается на один процесс (uvicorn с одним worker'ом); перезапуск очищает
        # — это значит, что уже обмененная ссылка может быть обменена ещё раз в пределах оставшегося срока; перед деплоем с несколькими worker'ами нужно вынести в персистентный слой.
        self.redeemed_link_ids: dict[str, float] = {}
        # callable без аргументов → ClientRegistry | None. Провайдер, а не инстанс:
        # mount_dashboard выполняется при create_app, а ClientRegistry создаётся
        # только на старте app (инициализация team ctx) и разыменовывается лишь при входе.
        self.registry_provider = None


_ctx = _AuthContext()


def configure_auth(*, secret: str, admins: list[str], admin_password: str,
                   registry_provider=None) -> None:
    """serve 启动时调用一次。registry_provider 返回 None → 普通用户登录
    不可用（standalone 无 connect 身份，仅 admin 口令登录）。"""
    _ctx.signer = SessionSigner(secret)
    _ctx.admins = [a.strip() for a in admins if a and a.strip()]
    _ctx.admin_password = admin_password or ""
    _ctx.registry_provider = registry_provider


def issue_login_link_token(user_name: str) -> Optional[str]:
    """给命名用户签发一次性登录链接 token；auth 未配置（dashboard 关）→ None。

    供 team server 的 ``/api/v1/team/dashboard_link`` 调用；角色恒 user——
    admin 必须走口令登录（Q2a），免密链接不发放 admin 会话。
    """
    if _ctx.signer is None:
        return None
    return _ctx.signer.sign_login_link(user_name)


def _identity_from_request(request: Request) -> Optional[dict]:
    if _ctx.signer is None:
        return None
    raw = request.cookies.get(SESSION_COOKIE, "")
    if not raw:
        return None
    return _ctx.signer.verify(raw)


def require_user(request: Request) -> dict:
    """登录即可（user 或 admin）。未登录 401。"""
    ident = _identity_from_request(request)
    if ident is None:
        raise HTTPException(status_code=401, detail="login required")
    return ident


def require_admin(request: Request) -> dict:
    """仅 admin。未登录 401，非 admin 403。"""
    ident = _identity_from_request(request)
    if ident is None:
        raise HTTPException(status_code=401, detail="login required")
    if ident.get("role") != "admin":
        raise HTTPException(status_code=403, detail="admin only")
    return ident


# ---------------------------------------------------------------------------
# Эндпоинт входа
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    user_name: str
    secret: str  # Обычный пользователь = dashboard token; admin = dashboard.admin_password


def build_auth_router() -> APIRouter:
    router = APIRouter(prefix="/api/v1/dashboard")

    @router.post("/login")
    def login(req: LoginRequest, response: Response):
        if _ctx.signer is None:
            raise HTTPException(status_code=503, detail="auth not configured")
        user = req.user_name.strip()
        if not user or not req.secret:
            raise HTTPException(status_code=400, detail="user_name/secret required")
        role = _resolve_role(user, req.secret)
        if role is None:
            raise HTTPException(status_code=401, detail="invalid credentials")
        response.set_cookie(
            SESSION_COOKIE, _ctx.signer.sign(user, role),
            max_age=SESSION_TTL_SECONDS, httponly=True, samesite="lax",
        )
        return {"user": user, "role": role}

    @router.get("/login/link")
    def login_link(t: str):
        """兑换一次性登录链接：种会话 cookie 并 303 跳看板首页。"""
        if _ctx.signer is None:
            raise HTTPException(status_code=503, detail="auth not configured")
        link_data = _ctx.signer.verify_login_link(t)
        if link_data is None:
            raise HTTPException(
                status_code=401,
                detail="链接无效或已过期，请重新执行 xskill dashboard",
            )
        now = time.time()
        _ctx.redeemed_link_ids = {
            link_id: expiry
            for link_id, expiry in _ctx.redeemed_link_ids.items() if expiry > now
        }
        if link_data["link_id"] in _ctx.redeemed_link_ids:
            raise HTTPException(
                status_code=401,
                detail="链接已被使用，请重新执行 xskill dashboard",
            )
        _ctx.redeemed_link_ids[link_data["link_id"]] = now + LOGIN_LINK_TTL_SECONDS
        redirect = RedirectResponse("/", status_code=303)
        redirect.set_cookie(
            SESSION_COOKIE, _ctx.signer.sign(link_data["user"], "user"),
            max_age=SESSION_TTL_SECONDS, httponly=True, samesite="lax",
        )
        return redirect

    @router.post("/logout")
    def logout(response: Response):
        response.delete_cookie(SESSION_COOKIE)
        return {"ok": True}

    @router.get("/me")
    def me(request: Request):
        ident = _identity_from_request(request)
        if ident is None:
            raise HTTPException(status_code=401, detail="not logged in")
        return ident

    return router


def _resolve_role(user: str, secret: str) -> Optional[str]:
    """显式两分支判定（非 fallback 链）：
    ① user ∈ admins 且 admin_password 非空且匹配 → admin
    ② client_registry 里该 user_name 的 dashboard token 匹配 → user
    """
    if (user in _ctx.admins and _ctx.admin_password
            and hmac.compare_digest(secret, _ctx.admin_password)):
        return "admin"
    reg = _ctx.registry_provider() if _ctx.registry_provider else None
    if reg is not None:
        stored = reg.dashboard_token_for(user)
        if stored and hmac.compare_digest(secret, stored):
            # Именованный пользователь может состоять и в списке admins, но вход по токену даёт только роль user
            # — роль admin требует предъявления admin_password (Q2a «admin — отдельный сильный пароль»)
            return "user"
    return None
