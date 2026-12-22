"""LLM 后端：OpenAI 兼容（Ollama / OpenAI / 其他）与 ChatGPT 订阅（Codex 后端，非官方）。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

import httpx

if TYPE_CHECKING:
    from .auth import ChatGPTAuth


class LLMError(Exception):
    pass


@dataclass
class LLMResult:
    text: str
    input_tokens: int
    output_tokens: int
    model: str


class LLMBackend(Protocol):
    label: str

    async def complete(self, system: str, user: str, max_tokens: int, timeout: float) -> LLMResult: ...


_THINK_RE = re.compile(r"<think>.*?</think>", re.S)


class OpenAICompat:
    def __init__(self, client: httpx.AsyncClient, base_url: str, model: str, api_key: str = ""):
        self.client = client
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.label = model

    async def complete(self, system: str, user: str, max_tokens: int, timeout: float) -> LLMResult:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0,
            "max_tokens": max_tokens,
            "stream": False,
        }
        try:
            r = await self.client.post(f"{self.base_url}/chat/completions", json=body, headers=headers, timeout=timeout)
        except httpx.ConnectError as e:
            hint = "（Ollama 没有运行？）" if ":11434" in self.base_url else ""
            raise LLMError(f"连不上 {self.base_url}{hint}") from e
        if r.status_code != 200:
            hint = "（Ollama 403 多半是没设 OLLAMA_ORIGINS）" if r.status_code == 403 else ""
            raise LLMError(f"HTTP {r.status_code}{hint}: {r.text[:200]}")
        data = r.json()
        text = data["choices"][0]["message"].get("content") or ""
        usage = data.get("usage") or {}
        return LLMResult(
            _THINK_RE.sub("", text).strip(),
            int(usage.get("prompt_tokens") or 0),
            int(usage.get("completion_tokens") or 0),
            data.get("model") or self.model,
        )


CODEX_BASE = "https://chatgpt.com/backend-api/codex"


class _Unauthorized(Exception):
    pass


def codex_headers(access: str, account_id: str, session_id: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access}",
        "chatgpt-account-id": account_id,
        "OpenAI-Beta": "responses=experimental",
        "originator": "codex_cli_rs",
        "session_id": session_id,
        "Accept": "text/event-stream",
    }


class ChatGPTCodex:
    """用 ChatGPT 订阅登录态调用 Codex 后端（Responses API，强制 stream + store:false）。

    非官方接口：由社区从 Codex CLI 逆向得到，可能随时变化。
    """

    def __init__(self, client: httpx.AsyncClient, auth: "ChatGPTAuth", model: str, effort: str, session_id: str):
        self.client = client
        self.auth = auth
        self.model = model
        self.effort = effort
        self.session_id = session_id
        self.label = f"chatgpt:{model}"

    async def complete(self, system: str, user: str, max_tokens: int, timeout: float) -> LLMResult:
        # Codex 后端不接受 max_output_tokens / temperature，这里不传
        body = {
            "model": self.model,
            "instructions": system,
            "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": user}]}],
            "store": False,
            "stream": True,
            "reasoning": {"effort": self.effort},
            "include": [],
        }
        for attempt in range(2):
            access, account = await self.auth.get_valid(force_refresh=attempt == 1)
            try:
                return await self._stream(body, codex_headers(access, account, self.session_id), timeout)
            except _Unauthorized:
                continue
        raise LLMError("ChatGPT 登录已失效，请在设置页重新登录")

    async def _stream(self, body: dict, headers: dict, timeout: float) -> LLMResult:
        async with self.client.stream("POST", f"{CODEX_BASE}/responses", json=body, headers=headers, timeout=timeout) as r:
            if r.status_code == 401:
                raise _Unauthorized()
            if r.status_code != 200:
                raw = (await r.aread()).decode("utf-8", "replace")
                try:
                    err = json.loads(raw).get("error") or {}
                except ValueError:
                    err = {}
                if err.get("code") == "model_not_found":
                    raise LLMError(f"模型 {self.model} 不能用于 ChatGPT 账号，请在设置页重新选择模型")
                raise LLMError(f"ChatGPT HTTP {r.status_code}: {err.get('message') or raw[:300]}")
            parts: list[str] = []
            usage: dict = {}
            model = self.model
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    ev = json.loads(payload)
                except ValueError:
                    continue
                t = ev.get("type")
                if t == "response.output_text.delta":
                    parts.append(ev.get("delta") or "")
                elif t == "response.completed":
                    resp = ev.get("response") or {}
                    usage = resp.get("usage") or {}
                    model = resp.get("model") or model
                    break
                elif t in ("response.failed", "response.incomplete", "error"):
                    err = ev.get("error") or (ev.get("response") or {}).get("error") or ev
                    msg = err.get("message") if isinstance(err, dict) else str(err)
                    raise LLMError(f"ChatGPT: {msg}")
            return LLMResult(
                "".join(parts).strip(),
                int(usage.get("input_tokens") or 0),
                int(usage.get("output_tokens") or 0),
                model,
            )


async def list_codex_models(client: httpx.AsyncClient, auth: "ChatGPTAuth", session_id: str) -> list[dict]:
    access, account = await auth.get_valid()
    headers = codex_headers(access, account, session_id)
    headers["Accept"] = "application/json"
    r = await client.get(f"{CODEX_BASE}/models", params={"client_version": "1.0.0"}, headers=headers, timeout=20)
    if r.status_code != 200:
        raise LLMError(f"获取模型列表失败 HTTP {r.status_code}: {r.text[:200]}")
    data = r.json()
    return [
        {"slug": m["slug"], "name": m.get("display_name") or m["slug"], "description": m.get("description") or ""}
        for m in data.get("models", [])
        if isinstance(m, dict) and m.get("slug")
    ]
