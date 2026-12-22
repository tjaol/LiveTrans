"""机翻层。MTProvider 是接口；FallbackMT 按顺序尝试多个来源，被限流的来源冷却一段时间。

默认来源（都是 Google 的非官方端点，限流计数互相独立）：
  1. GoogleDictChrome  clients5.google.com/translate_a/t  —— 一个 POST 可批量翻几十句，请求数最少
  2. GoogleGtx         translate.googleapis.com/translate_a/single —— 备用

预留：Chrome 内置 Translator API 是浏览器端（设备端）能力，若接入应在扩展里实现，本期不实现。
"""
from __future__ import annotations

import asyncio
import random
import ssl
import time
from typing import Protocol
from urllib.parse import urlencode

import certifi
import httpx

GTX_URL = "https://translate.googleapis.com/translate_a/single"
DICT_URL = "https://clients5.google.com/translate_a/t"
KEEPALIVE = 30.0  # 空闲连接保留多久（秒）。太长会碰到已经断掉却没通知的连接，白等到超时
FIRST_READ_TIMEOUT = 6.0  # 第一次请求等回复的时限：超过多半是连接已断，换条新连接重试


class MTError(Exception):
    def __init__(self, msg: str, rate_limited: bool = False):
        super().__init__(msg)
        self.rate_limited = rate_limited


class _NoALPNContext(ssl.SSLContext):
    """实测（2026-11）：Python TLS 握手若带 ALPN，gtx 端点更容易直接返回 429 "Sorry..."。
    httpcore 总会调用 set_alpn_protocols，这里让它失效。"""

    def set_alpn_protocols(self, protocols):  # noqa: D401
        return None


def gtx_client(reuse: bool = True) -> httpx.AsyncClient:
    """reuse=False：每次都新建连接，重试时用（旧连接可能已经断了）。"""
    ctx = _NoALPNContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(certifi.where())
    # 连接多留一会儿：默认空闲 5 秒就断，每次翻译都要重新握手（约 0.3～1 秒）
    limits = httpx.Limits(max_connections=20, max_keepalive_connections=8 if reuse else 0, keepalive_expiry=KEEPALIVE)
    return httpx.AsyncClient(verify=ctx, headers={"User-Agent": "Mozilla/5.0"}, limits=limits)


async def prewarm(client: httpx.AsyncClient, url: str, n: int = 4) -> None:
    """先把 n 条连接建好（访问空页面，不带任何内容），等文字识别完就能直接发请求。"""
    if url:
        await asyncio.gather(*(client.get(url, timeout=5) for _ in range(n)), return_exceptions=True)


class MTProvider(Protocol):
    name: str

    async def translate(self, texts: list[str], target: str) -> list[str]:
        """返回与 texts 等长的译文列表；失败抛 MTError。"""
        ...


def _group(texts: list[str], max_chars: int, max_items: int) -> list[list[int]]:
    groups: list[list[int]] = []
    cur: list[int] = []
    size = 0
    for i, t in enumerate(texts):
        if cur and (size + len(t) > max_chars or len(cur) >= max_items):
            groups.append(cur)
            cur, size = [], 0
        cur.append(i)
        size += len(t) + 1
    if cur:
        groups.append(cur)
    return groups


class _Base:
    """公共部分：并发上限；429 立即失败（交给 FallbackMT 切换来源，不在这里死磕）；5xx / 网络错误退避重试。"""

    name = "base"
    warm_url = ""  # 建连接用的空页面

    def __init__(self, client: httpx.AsyncClient, concurrency: int = 4, max_retries: int = 2, backoff: float = 0.5,
                 retry_client: httpx.AsyncClient | None = None):
        self.client = client
        self.retry_client = retry_client or client
        self._limited_at = float("-inf")  # 最近一次被限流的时刻
        self._sem = asyncio.Semaphore(concurrency)
        self.max_retries = max_retries
        self.backoff = backoff

    async def _send(self, build, timeout: float) -> httpx.Response:
        """build(client, timeout) 发一次请求。"""
        started = time.monotonic()
        last, wait = "", 0.0
        for attempt in range(self.max_retries + 1):
            if wait:
                await asyncio.sleep(wait + random.random() * 0.2)
            wait = self.backoff * 2**attempt
            try:
                async with self._sem:
                    if self._limited_at > started:  # 排队时同一拨的别的请求已经被限流：不必再撞一次
                        raise MTError(f"{self.name} 被限流 (HTTP 429)", rate_limited=True)
                    if attempt:
                        r = await build(self.retry_client, httpx.Timeout(timeout))
                    else:
                        r = await build(self.client, httpx.Timeout(timeout, read=min(timeout, FIRST_READ_TIMEOUT)))
            except httpx.HTTPError as e:
                last = f"{type(e).__name__}: {e}"
                if attempt == 0:
                    wait = 0.0  # 多半是空闲连接断了：马上用新连接重试
                continue
            if r.status_code == 200:
                return r
            if r.status_code == 429:
                self._limited_at = time.monotonic()
                raise MTError(f"{self.name} 被限流 (HTTP 429)", rate_limited=True)
            last = f"HTTP {r.status_code}"
            if r.status_code < 500:
                break
        raise MTError(f"{self.name} 失败: {last}")


class GoogleDictChrome(_Base):
    name = "google-dict"
    warm_url = "https://clients5.google.com/generate_204"

    def __init__(self, client: httpx.AsyncClient, group_chars: int = 4000, group_items: int = 50, **kw):
        super().__init__(client, **kw)
        self.group_chars = group_chars
        self.group_items = group_items

    async def translate(self, texts: list[str], target: str) -> list[str]:
        results: list[str] = [""] * len(texts)

        async def run(idxs: list[int]) -> None:
            for i, out in zip(idxs, await self._request([texts[i] for i in idxs], target)):
                results[i] = out

        await asyncio.gather(*(run(g) for g in _group(texts, self.group_chars, self.group_items)))
        return results

    async def _request(self, texts: list[str], target: str) -> list[str]:
        # format=html：输入是已转义的 HTML 片段，行内占位标签原样保留在译文里
        params = {"client": "dict-chrome-ex", "sl": "auto", "tl": target, "format": "html"}
        body = urlencode([("q", t) for t in texts])
        r = await self._send(
            lambda client, timeout: client.post(
                DICT_URL,
                params=params,
                content=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=timeout,
            ),
            20,
        )
        try:
            out = self.parse(r.json())
        except (ValueError, TypeError, IndexError) as e:
            raise MTError(f"{self.name} 响应无法解析: {e}") from e
        if len(out) != len(texts):
            raise MTError(f"{self.name} 返回 {len(out)} 条，期望 {len(texts)} 条")
        return out

    @staticmethod
    def parse(data: object) -> list[str]:
        # [[译文, 源语言], ...]；个别情况元素直接是字符串
        return [item if isinstance(item, str) else item[0] for item in data]  # type: ignore[union-attr]


class GoogleGtx(_Base):
    """备用来源。HTML 模式下换行是空白、不能用来拼句，所以逐句请求（并发上限内）。"""

    name = "google-gtx"
    warm_url = "https://translate.googleapis.com/generate_204"

    async def translate(self, texts: list[str], target: str) -> list[str]:
        return list(await asyncio.gather(*(self._request(t, target) for t in texts)))

    async def _request(self, q: str, target: str) -> str:
        params = {"client": "gtx", "sl": "auto", "tl": target, "dt": "t", "format": "html"}
        if len(q) < 1000:
            r = await self._send(lambda c, t: c.get(GTX_URL, params={**params, "q": q}, timeout=t), 15)
        else:
            r = await self._send(lambda c, t: c.post(GTX_URL, params=params, data={"q": q}, timeout=t), 15)
        try:
            return self.parse(r.json())
        except (ValueError, TypeError, IndexError) as e:
            raise MTError(f"{self.name} 响应无法解析: {e}") from e

    @staticmethod
    def parse(data: object) -> str:
        segs = data[0] or []  # type: ignore[index]
        return "".join(s[0] for s in segs if s and isinstance(s[0], str))


class FallbackMT:
    """按顺序尝试；被限流的来源冷却 cooldown 秒（连续限流时翻倍，最长 1 小时）。全部在冷却时仍按到期先后各试一次。"""

    name = "fallback"

    def __init__(self, providers: list[MTProvider], cooldown: float = 600, clock=time.monotonic):
        self.providers = providers
        self.cooldown = cooldown
        self.clock = clock
        self._until = {p.name: 0.0 for p in providers}
        self._strikes = {p.name: 0 for p in providers}
        self._struck = {p.name: float("-inf") for p in providers}  # 最近一次记限流的时刻
        self.last_used = ""

    def status(self) -> list[dict]:
        now = self.clock()
        return [{"name": p.name, "cooldown_left": max(0, int(self._until[p.name] - now))} for p in self.providers]

    @property
    def warm_url(self) -> str:
        """下一次会先用到的来源的空页面。"""
        now = self.clock()
        ready = [p for p in self.providers if self._until[p.name] <= now]
        return getattr(ready[0] if ready else min(self.providers, key=lambda p: self._until[p.name]), "warm_url", "")

    async def translate(self, texts: list[str], target: str, valid=None) -> list[str]:
        """返回等长列表；某些句子所有来源都给不出有效译文时，对应位置为 ""（调用方按失败处理）。

        valid(原文, 译文) -> bool：额外校验（如占位标签是否齐全）；不通过的句子交给下一个来源。
        """
        def ok(i: int) -> bool:
            out = result[i]
            return bool(out.strip()) and (valid is None or valid(texts[i], out))

        now = self.clock()
        ready = [p for p in self.providers if self._until[p.name] <= now]
        if not ready:
            ready = sorted(self.providers, key=lambda p: self._until[p.name])
        errors = []
        result: list[str] | None = None
        todo = list(range(len(texts)))  # 还没拿到有效译文的下标
        for p in ready:
            try:
                out = await p.translate([texts[i] for i in todo], target)
            except MTError as e:
                errors.append(str(e))
                # 一屏文字分几批同时翻译：同一次限流几批都会碰到，只记一次，否则冷却时间会翻几倍
                if e.rate_limited and self._struck[p.name] <= now:
                    self._struck[p.name] = self.clock()
                    self._strikes[p.name] += 1
                    wait = min(self.cooldown * 2 ** (self._strikes[p.name] - 1), 3600)
                    self._until[p.name] = self.clock() + wait
                continue
            self._strikes[p.name] = 0
            self.last_used = p.name
            if result is None:
                result = [""] * len(texts)
            for i, o in zip(todo, out):
                result[i] = o
            # 来源偶尔对个别句子返回 200 但译文为空 / 弄丢标签：这几句交给下一个来源
            todo = [i for i in todo if texts[i].strip() and not ok(i)]
            if not todo:
                return result
        if result is not None:
            for i in todo:
                result[i] = ""  # 所有来源都无效
            return result
        raise MTError("；".join(errors), rate_limited=all("429" in e for e in errors))
