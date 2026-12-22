"""本地 HTTP 服务。只监听 127.0.0.1，只接受本扩展的请求。"""
from __future__ import annotations

import asyncio
import html
import time
import uuid
from concurrent.futures import as_completed
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from . import __version__
from .auth import AuthError, ChatGPTAuth
from .cache import Cache
from .config import Settings, default_home, parse_glossary
from .engine import Engine
from .markup import plain
from .llm import ChatGPTCodex, LLMBackend, LLMError, OpenAICompat, list_codex_models
from .mt import FallbackMT, GoogleDictChrome, GoogleGtx, MTProvider, gtx_client, prewarm
from .verify import Line, VerifyFailed, verify_batch

DESKTOP_TIMEOUT = 30  # 一屏最多等多少秒
DESKTOP_BATCH = 25  # 桌面翻译每批句数：一屏分几批同时请求，先回来的先显示
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
EXT_PREFIX = "chrome-extension://"


class MTItem(BaseModel):
    text: str = Field(max_length=5000)
    verify: bool = True


class MTRequest(BaseModel):
    items: list[MTItem] = Field(max_length=300)
    target: str | None = None


class VerifyItem(BaseModel):
    text: str = Field(max_length=5000)
    mt: str = Field(max_length=10000)
    block: str | int = 0


class VerifyRequest(BaseModel):
    items: list[VerifyItem] = Field(max_length=300)
    target: str | None = None


def create_app(
    home: Path | None = None,
    mt_provider: MTProvider | None = None,
    llm_factory: Callable[[], LLMBackend] | None = None,
    desktop: bool = False,
) -> FastAPI:
    home = home or default_home()
    home.mkdir(parents=True, exist_ok=True)
    settings = Settings(home)
    cache = Cache(home / "cache.sqlite3", settings.get("cache_max"))
    client = httpx.AsyncClient(
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) LiveTrans/" + __version__},
        follow_redirects=True,
    )
    auth = ChatGPTAuth(home, client)
    session_id = str(uuid.uuid4())

    def default_llm() -> LLMBackend:
        if settings.get("llm_backend") == "chatgpt":
            if not auth.logged_in:
                raise LLMError("未登录 ChatGPT")
            return ChatGPTCodex(client, auth, settings.get("chatgpt_model"), settings.get("chatgpt_effort"), session_id)
        return OpenAICompat(client, settings.get("base_url"), settings.get("model"), settings.get("api_key"))

    mt_client = gtx_client() if mt_provider is None else None
    mt_retry = gtx_client(reuse=False) if mt_provider is None else None
    if mt_provider is None:
        mt_provider = FallbackMT([GoogleDictChrome(mt_client, retry_client=mt_retry), GoogleGtx(mt_client, retry_client=mt_retry)])
    def model_label() -> str:
        if settings.get("llm_backend") == "chatgpt":
            return f"chatgpt:{settings.get('chatgpt_model')}"
        return settings.get("model")

    engine = Engine(settings, cache, mt_provider, llm_factory or default_llm, model_label)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        overlay = None
        if desktop:
            loop = asyncio.get_running_loop()

            def desktop_translate(texts: list[str], on_part) -> str:
                """桌面遮罩用：只机翻（不送 LLM），已校对过的句子直接用缓存里的修正结果。

                分批翻译，哪批好了就调 on_part(下标, 译文)：译文 None = 失败，"" = 和原文相同。返回失败原因。
                """
                target = settings.get("target_lang")
                items = [(html.escape(t, quote=False), False) for t in texts]

                async def known() -> list[bool]:
                    return engine.cached_mt([t for t, _ in items], target)

                hit = asyncio.run_coroutine_threadsafe(known(), loop).result(timeout=10)
                batches = [[i for i, h in enumerate(hit) if h]]
                rest = [i for i, h in enumerate(hit) if not h]
                batches += [rest[k : k + DESKTOP_BATCH] for k in range(0, len(rest), DESKTOP_BATCH)]
                futs = {
                    asyncio.run_coroutine_threadsafe(engine.translate([items[i] for i in b], target), loop): b
                    for b in batches if b
                }
                # 中途松开也不取消请求：结果照样进缓存，而且浏览器可能正在等同一句
                err = ""
                left = set(futs)
                try:
                    for f in as_completed(futs, timeout=DESKTOP_TIMEOUT):
                        left.discard(f)
                        res = f.result()
                        err = err or next((r["error"] for r in res if r["mt"] is None), "")
                        on_part(futs[f], [None if r["mt"] is None else "" if r["same"] else plain(r["fixed"] or r["mt"])
                                          for r in res])
                except TimeoutError:  # 个别批次卡住：其余的照常显示
                    err = "机翻超时"
                    for f in left:
                        on_part(futs[f], [None] * len(futs[f]))
                return err

            def desktop_warm() -> None:
                if mt_client:
                    asyncio.run_coroutine_threadsafe(prewarm(mt_client, mt_provider.warm_url), loop)

            from .desktop import start as start_desktop

            overlay = await asyncio.to_thread(start_desktop, lambda: settings.get("desktop_overlay"),
                                              desktop_translate, desktop_warm)
        yield
        if overlay:
            overlay.stop()
        await auth.cancel_login()
        await client.aclose()
        if mt_client:
            await mt_client.aclose()
            await mt_retry.aclose()
        cache.close()

    app = FastAPI(title="LiveTrans", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.settings, app.state.cache, app.state.engine, app.state.auth = settings, cache, engine, auth

    def guard(request: Request) -> None:
        """防 DNS 重绑定、防网页 CSRF、防其他扩展冒用。"""
        host = request.headers.get("host", "").rsplit(":", 1)[0]
        if host not in ALLOWED_HOSTS:
            raise HTTPException(403, "bad host")
        if request.headers.get("x-livetrans") != "1":
            raise HTTPException(403, "missing X-LiveTrans header")
        origin = request.headers.get("origin")
        if origin:
            if not origin.startswith(EXT_PREFIX):
                raise HTTPException(403, "origin not allowed")
            ext_id = origin[len(EXT_PREFIX) :].rstrip("/")
            pinned = settings.get("extension_id")
            if not pinned:
                settings.set_internal("extension_id", ext_id)
            elif pinned != ext_id:
                raise HTTPException(403, "扩展 ID 与已配对的不一致；如重装了扩展，用 --reset-pairing 启动服务")

    api = Depends(guard)

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return f"<meta charset=utf-8><p>LiveTrans 服务 v{__version__} 正在运行。请在扩展的设置页里配置。</p>"

    @app.post("/api/ping", dependencies=[api])
    def ping() -> dict:
        return {"ok": True, "version": __version__}

    @app.post("/api/config", dependencies=[api])
    def content_config() -> dict:
        return settings.content_view()

    @app.post("/api/settings/get", dependencies=[api])
    def get_settings() -> dict:
        return settings.public()

    @app.post("/api/settings/set", dependencies=[api])
    def set_settings(patch: dict[str, Any]) -> dict:
        rejected = settings.update(patch)
        cache.max_entries = settings.get("cache_max")
        return {"settings": settings.public(), "rejected": rejected}

    @app.post("/api/mt", dependencies=[api])
    async def mt(req: MTRequest) -> dict:
        target = req.target or settings.get("target_lang")
        results = await engine.translate([(it.text, it.verify) for it in req.items], target)
        return {"results": results}

    @app.post("/api/verify", dependencies=[api])
    async def verify(req: VerifyRequest) -> dict:
        target = req.target or settings.get("target_lang")
        lines = [Line(it.text, it.mt, str(it.block)) for it in req.items]
        try:
            return await engine.verify(lines, target)
        except (LLMError, AuthError) as e:
            engine.stats.llm_failures += 1
            return {"fixes": [], "failed": 1, "error": str(e)}

    @app.post("/api/stats", dependencies=[api])
    def stats() -> dict:
        d = {**engine.stats.to_dict(), "cache_entries": cache.count()}
        if isinstance(mt_provider, FallbackMT):
            d["mt_sources"] = mt_provider.status()
            d["mt_last_source"] = mt_provider.last_used
        return d

    @app.post("/api/usage", dependencies=[api])
    def usage() -> dict:
        return {"days": cache.usage(30)}

    @app.post("/api/stats/reset", dependencies=[api])
    def stats_reset() -> dict:
        engine.stats.__init__()
        return {"ok": True}

    @app.post("/api/cache/clear", dependencies=[api])
    def cache_clear() -> dict:
        cache.clear()
        return {"ok": True}

    @app.post("/api/llm/test", dependencies=[api])
    async def llm_test() -> dict:
        """用一句故意译错的样例跑一次真实校验，便于检查后端是否可用、模型是否听话。"""
        srcs = ["The bank of the river was covered with wild flowers.", "Click the button below to continue."]
        mts = ["这家河流银行覆盖着野花。", "点击下面的按钮继续。"]
        t0 = time.perf_counter()
        try:
            llm = (llm_factory or default_llm)()
            fixes, res = await verify_batch(
                llm, srcs, mts, settings.get("target_lang"), parse_glossary(settings.get("glossary")), settings.get("timeout")
            )
        except (LLMError, AuthError, VerifyFailed) as e:
            return {"ok": False, "error": str(e), "backend": settings.get("llm_backend")}
        return {
            "ok": True,
            "backend": settings.get("llm_backend"),
            "model": res.model,
            "raw": res.text,
            "fixes": {str(i + 1): f for i, f in fixes.items()},
            "input_tokens": res.input_tokens,
            "output_tokens": res.output_tokens,
            "ms": int((time.perf_counter() - t0) * 1000),
        }

    @app.post("/api/chatgpt/status", dependencies=[api])
    def chatgpt_status() -> dict:
        return auth.status()

    @app.post("/api/chatgpt/login", dependencies=[api])
    async def chatgpt_login() -> dict:
        try:
            return {"url": await auth.start_login()}
        except AuthError as e:
            raise HTTPException(409, str(e)) from e

    @app.post("/api/chatgpt/logout", dependencies=[api])
    async def chatgpt_logout() -> dict:
        await auth.cancel_login()
        auth.logout()
        return auth.status()

    @app.post("/api/chatgpt/models", dependencies=[api])
    async def chatgpt_models() -> dict:
        try:
            return {"models": await list_codex_models(client, auth, session_id)}
        except (LLMError, AuthError, httpx.HTTPError) as e:
            raise HTTPException(502, str(e)) from e

    return app
