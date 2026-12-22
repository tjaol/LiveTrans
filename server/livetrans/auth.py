"""ChatGPT 登录（OAuth 2.0 + PKCE），流程与 Codex CLI 相同。

⚠ 非官方用法：借用 Codex CLI 的公开 client_id 和固定回调 http://localhost:1455/auth/callback。
OpenAI 未提供面向第三方的订阅登录，接口与条款都可能变化。令牌只保存在本机。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import httpx

CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = f"{ISSUER}/oauth/authorize"
TOKEN_URL = f"{ISSUER}/oauth/token"
CALLBACK_PORT = 1455
REDIRECT_URI = f"http://localhost:{CALLBACK_PORT}/auth/callback"
SCOPE = "openid profile email offline_access"
LOGIN_TIMEOUT = 300


class AuthError(Exception):
    pass


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def decode_jwt(token: str) -> dict[str, Any]:
    """只读取声明，不验签（令牌来自 HTTPS 直连的 auth.openai.com）。"""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except (IndexError, ValueError):
        return {}


def account_id_from(tokens: dict[str, Any]) -> str:
    for name in ("id_token", "access_token"):
        claims = decode_jwt(tokens.get(name) or "")
        auth = claims.get("https://api.openai.com/auth") or {}
        acc = auth.get("chatgpt_account_id") or claims.get("chatgpt_account_id")
        if acc:
            return acc
    return ""


def build_authorize_url(challenge: str, state: str) -> str:
    params = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPE,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "id_token_add_organizations": "true",
        "codex_cli_simplified_flow": "true",
        "state": state,
        "originator": "codex_cli_rs",
    }
    return f"{AUTHORIZE_URL}?{urlencode(params, quote_via=quote)}"


_PAGE = """<!doctype html><meta charset="utf-8"><title>LiveTrans</title>
<body style="font:16px system-ui;padding:3em;text-align:center">
<h2>{title}</h2><p>{msg}</p></body>"""


class ChatGPTAuth:
    def __init__(self, home: Path, client: httpx.AsyncClient):
        self.path = home / "chatgpt_auth.json"
        self.client = client
        self._tokens: dict[str, Any] = {}
        self._refresh_lock = asyncio.Lock()
        self._server: asyncio.Server | None = None
        self._pending: dict[str, str] | None = None  # {verifier, state}
        self._timeout_task: asyncio.Task | None = None
        self.last_error = ""
        if self.path.exists():
            try:
                self._tokens = json.loads(self.path.read_text("utf-8"))
            except (OSError, ValueError):
                self._tokens = {}

    # ---------- 状态 ----------
    @property
    def logged_in(self) -> bool:
        return bool(self._tokens.get("refresh_token") and self._tokens.get("account_id"))

    def status(self) -> dict[str, Any]:
        claims = decode_jwt(self._tokens.get("id_token") or "")
        return {
            "logged_in": self.logged_in,
            "email": claims.get("email", ""),
            "plan": (claims.get("https://api.openai.com/auth") or {}).get("chatgpt_plan_type", ""),
            "expires_at": self._tokens.get("expires_at", 0),
            "login_pending": self._pending is not None,
            "last_error": self.last_error,
        }

    def logout(self) -> None:
        self._tokens = {}
        self.path.unlink(missing_ok=True)

    def _save(self, tokens: dict[str, Any]) -> None:
        self._tokens = tokens
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(tokens), "utf-8")

    # ---------- 登录 ----------
    async def start_login(self) -> str:
        await self.cancel_login()
        verifier = _b64url(secrets.token_bytes(64))
        challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
        state = secrets.token_urlsafe(24)
        try:
            try:
                self._server = await asyncio.start_server(self._handle, host=["127.0.0.1", "::1"], port=CALLBACK_PORT)
            except OSError:
                self._server = await asyncio.start_server(self._handle, host="127.0.0.1", port=CALLBACK_PORT)
        except OSError as e:
            raise AuthError(f"端口 {CALLBACK_PORT} 被占用（Codex CLI 是否正在登录？）: {e}") from e
        self._pending = {"verifier": verifier, "state": state}
        self.last_error = ""
        self._timeout_task = asyncio.create_task(self._expire())
        return build_authorize_url(challenge, state)

    async def _expire(self) -> None:
        await asyncio.sleep(LOGIN_TIMEOUT)
        self.last_error = "登录超时"
        await self._close_server()

    async def cancel_login(self) -> None:
        if self._timeout_task and self._timeout_task is not asyncio.current_task():
            self._timeout_task.cancel()
        self._timeout_task = None
        await self._close_server()

    async def _close_server(self) -> None:
        self._pending = None
        if self._server:
            self._server.close()
            self._server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        status, title, msg = 400, "登录失败", ""
        done = False
        try:
            async with asyncio.timeout(10):
                request_line = (await reader.readline()).decode("latin-1")
                while (await reader.readline()) not in (b"\r\n", b"\n", b""):
                    pass
            parts = request_line.split()
            url = urlsplit(parts[1] if len(parts) > 1 else "/")
            if url.path != "/auth/callback":
                status, title = 404, "Not found"
            else:
                q = {k: v[0] for k, v in parse_qs(url.query).items()}
                pending = self._pending
                if pending is None:
                    msg = "没有进行中的登录，请回到设置页重试。"
                elif q.get("state") != pending["state"]:
                    msg = "state 不匹配，已拒绝。"
                elif "error" in q:
                    msg = q.get("error_description") or q["error"]
                    done = True
                elif "code" in q:
                    await self._exchange(q["code"], pending["verifier"])
                    status, title, msg = 200, "登录成功", "LiveTrans 已连接 ChatGPT，可以关闭此页。"
                    done = True
                else:
                    msg = "回调缺少 code。"
                if status != 200:
                    self.last_error = msg
        except Exception as e:  # 交换失败等
            msg = f"{type(e).__name__}: {e}"
            self.last_error = msg
            done = True
        body = _PAGE.format(title=title, msg=msg).encode()
        reason = {200: "OK", 404: "Not Found"}.get(status, "Bad Request")
        writer.write(
            f"HTTP/1.1 {status} {reason}\r\nContent-Type: text/html; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
        )
        try:
            await writer.drain()
        finally:
            writer.close()
        if done:
            await self.cancel_login()

    async def _exchange(self, code: str, verifier: str) -> None:
        r = await self.client.post(
            TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": REDIRECT_URI,
                "client_id": CLIENT_ID,
                "code_verifier": verifier,
            },
            timeout=30,
        )
        if r.status_code != 200:
            raise AuthError(f"令牌交换失败 HTTP {r.status_code}: {r.text[:200]}")
        self._store(r.json(), previous={})

    def _store(self, data: dict[str, Any], previous: dict[str, Any]) -> None:
        tokens = {
            "access_token": data.get("access_token") or "",
            "refresh_token": data.get("refresh_token") or previous.get("refresh_token", ""),
            "id_token": data.get("id_token") or previous.get("id_token", ""),
        }
        expires_in = data.get("expires_in")
        if expires_in:
            tokens["expires_at"] = int(time.time()) + int(expires_in)
        else:
            tokens["expires_at"] = int(decode_jwt(tokens["access_token"]).get("exp") or time.time() + 3600)
        tokens["account_id"] = account_id_from(tokens) or previous.get("account_id", "")
        if not tokens["access_token"] or not tokens["account_id"]:
            raise AuthError("令牌缺少 access_token 或 chatgpt_account_id（账号是否开通了 ChatGPT 订阅？）")
        self._save(tokens)

    # ---------- 取令牌 ----------
    async def get_valid(self, force_refresh: bool = False) -> tuple[str, str]:
        if not self.logged_in:
            raise AuthError("未登录 ChatGPT")
        async with self._refresh_lock:
            if force_refresh or self._tokens.get("expires_at", 0) - 120 < time.time():
                await self._refresh()
        return self._tokens["access_token"], self._tokens["account_id"]

    async def _refresh(self) -> None:
        r = await self.client.post(
            TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": self._tokens["refresh_token"],
                "client_id": CLIENT_ID,
                "scope": "openid profile email",
            },
            timeout=30,
        )
        if r.status_code != 200:
            if r.status_code in (400, 401):
                self.last_error = "刷新令牌失效，请重新登录"
                self.logout()
            raise AuthError(f"刷新令牌失败 HTTP {r.status_code}: {r.text[:200]}")
        self._store(r.json(), previous=self._tokens)
