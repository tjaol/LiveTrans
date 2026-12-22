"""端到端：用假机翻 / 假 LLM 驱动真实 FastAPI 应用。"""
import asyncio

import httpx
import pytest

from livetrans.app import create_app
from livetrans.llm import LLMError, LLMResult
from livetrans.mt import FallbackMT, GoogleDictChrome, GoogleGtx, MTError

HEADERS = {"X-LiveTrans": "1", "Origin": "chrome-extension://abcdefghijklmnop"}


class FakeMT:
    name = "fake"

    def __init__(self):
        self.calls = 0
        self.fail = False

    async def translate(self, texts, target):
        self.calls += 1
        if self.fail:
            raise MTError("down")
        await asyncio.sleep(0.01)
        return [f"[{target}]{t}" for t in texts]


class FakeLLM:
    label = "fake-llm"

    def __init__(self, script):
        self.script = script  # callable(user) -> str，或抛异常
        self.calls = 0

    async def complete(self, system, user, max_tokens, timeout):
        self.calls += 1
        return LLMResult(self.script(user), input_tokens=len(user), output_tokens=1, model="fake-llm")


def make(tmp_path, script=lambda u: "0"):
    mt = FakeMT()
    llm = FakeLLM(script)
    app = create_app(tmp_path, mt_provider=mt, llm_factory=lambda: llm)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765")
    return app, client, mt, llm


def run(coro):
    return asyncio.run(coro)


SENT = "This is a reasonably long English sentence."


def test_guard(tmp_path):
    async def go():
        app, c, *_ = make(tmp_path)
        assert (await c.post("/api/ping")).status_code == 403  # 缺头
        r = await c.post("/api/ping", headers={"X-LiveTrans": "1", "Origin": "https://evil.example"})
        assert r.status_code == 403
        r = await c.post("/api/ping", headers={"X-LiveTrans": "1", "Host": "evil.example"})
        assert r.status_code == 403
        assert (await c.post("/api/ping", headers=HEADERS)).status_code == 200  # 首次绑定
        other = {"X-LiveTrans": "1", "Origin": "chrome-extension://zzzzzzzzzzzzzzzz"}
        assert (await c.post("/api/ping", headers=other)).status_code == 403
        assert (await c.post("/api/ping", headers=HEADERS)).status_code == 200

    run(go())


def test_mt_cache_and_verify_flow(tmp_path):
    async def go():
        app, c, mt, llm = make(tmp_path, script=lambda u: "1|这是一句相当长的英文句子的修正后译文")
        items = [{"text": SENT, "verify": True}, {"text": "Sign in", "verify": True}, {"text": "Long footer text here ok", "verify": False}]
        r = (await c.post("/api/mt", json={"items": items}, headers=HEADERS)).json()["results"]
        assert r[0]["mt"] == f"[zh-CN]{SENT}" and r[0]["verify"] is True
        assert r[1]["verify"] is False  # 太短
        assert r[2]["verify"] is False  # 导航区等，由扩展标记
        assert mt.calls == 1

        v = (await c.post("/api/verify", json={"items": [{"text": SENT, "mt": r[0]["mt"], "block": 1}]}, headers=HEADERS)).json()
        assert v == {"fixes": [{"i": 0, "fixed": "这是一句相当长的英文句子的修正后译文"}], "failed": 0}
        assert llm.calls == 1

        # “刷新页面”：全部命中缓存，机翻和 LLM 都不再调用
        r2 = (await c.post("/api/mt", json={"items": items}, headers=HEADERS)).json()["results"]
        assert r2[0]["fixed"] == "这是一句相当长的英文句子的修正后译文" and r2[0]["verify"] is False
        assert mt.calls == 1 and llm.calls == 1

        s = (await c.post("/api/stats", headers=HEADERS)).json()
        assert s["mt_texts"] == 3 and s["mt_cache_hits"] == 3
        assert s["llm_lines"] == 1 and s["llm_fixed"] == 1 and s["fix_rate"] == 1.0

    run(go())


def test_all_correct_batch_marks_verified(tmp_path):
    async def go():
        app, c, mt, llm = make(tmp_path, script=lambda u: "0")
        r = (await c.post("/api/mt", json={"items": [{"text": SENT}]}, headers=HEADERS)).json()["results"]
        v = (await c.post("/api/verify", json={"items": [{"text": SENT, "mt": r[0]["mt"]}]}, headers=HEADERS)).json()
        assert v["fixes"] == []
        r2 = (await c.post("/api/mt", json={"items": [{"text": SENT}]}, headers=HEADERS)).json()["results"]
        assert r2[0]["verify"] is False and r2[0]["fixed"] is None

    run(go())


def test_concurrent_duplicates_dedup(tmp_path):
    async def go():
        app, c, mt, llm = make(tmp_path)
        body = {"items": [{"text": SENT}]}
        rs = await asyncio.gather(*(c.post("/api/mt", json=body, headers=HEADERS) for _ in range(5)))
        assert all(r.json()["results"][0]["mt"] for r in rs)
        assert mt.calls == 1

    run(go())


def test_mt_failure_keeps_page_working(tmp_path):
    async def go():
        app, c, mt, llm = make(tmp_path)
        mt.fail = True
        r = (await c.post("/api/mt", json={"items": [{"text": SENT}]}, headers=HEADERS)).json()["results"]
        assert r[0]["mt"] is None
        assert (await c.post("/api/stats", headers=HEADERS)).json()["mt_failures"] == 1
        mt.fail = False
        r = (await c.post("/api/mt", json={"items": [{"text": SENT}]}, headers=HEADERS)).json()["results"]
        assert r[0]["mt"]

    run(go())


def test_llm_failure_retries_once_then_gives_up(tmp_path):
    def boom(u):
        raise LLMError("ollama down")

    async def go():
        app, c, mt, llm = make(tmp_path, script=boom)
        v = (await c.post("/api/verify", json={"items": [{"text": SENT, "mt": "译文译文译文"}]}, headers=HEADERS)).json()
        assert v["fixes"] == [] and v["failed"] == 1
        assert llm.calls == 2  # 原始 + 1 次重试
        s = (await c.post("/api/stats", headers=HEADERS)).json()
        assert s["llm_failures"] == 1
        # 未标记为已校验，下次仍会送校验
        r = (await c.post("/api/mt", json={"items": [{"text": SENT}]}, headers=HEADERS)).json()["results"]
        assert r[0]["verify"] is True

    run(go())


def test_settings_roundtrip_and_secret_masking(tmp_path):
    async def go():
        app, c, *_ = make(tmp_path)
        r = (await c.post("/api/settings/set", json={"api_key": "sk-test", "batch_lines": 999, "model": "m"}, headers=HEADERS)).json()
        assert r["rejected"] == ["batch_lines"]
        s = r["settings"]
        assert "api_key" not in s and s["api_key_set"] is True and s["model"] == "m"

    run(go())


def test_gtx_uses_html_mode_per_text():
    calls = []

    def handler(request: httpx.Request):
        calls.append(dict(request.url.params))
        q = request.url.params.get("q")
        return httpx.Response(200, json=[[[f"译:{q}", q]], None, "en"])

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            out = await GoogleGtx(client).translate(["a", "b <a i=0>c</a>"], "zh-CN")
            assert out == ["译:a", "译:b <a i=0>c</a>"]
            assert len(calls) == 2 and all(c["format"] == "html" for c in calls)

    run(go())


def test_429_fails_fast_and_5xx_retries():
    n = {"i": 0}

    def handler(request):
        n["i"] += 1
        if request.url.params.get("q") == "rl":
            return httpx.Response(429)
        if n["i"] < 3:
            return httpx.Response(503)
        return httpx.Response(200, json=[[["好", "ok"]], None, "en"])

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gtx = GoogleGtx(client, backoff=0.01)
            assert await gtx.translate(["ok"], "zh-CN") == ["好"]
            assert n["i"] == 3  # 两次 503 后成功
            n["i"] = 0
            with pytest.raises(MTError) as ei:
                await gtx.translate(["rl"], "zh-CN")
            assert ei.value.rate_limited and n["i"] == 1  # 429 不重试

    run(go())


def test_dict_chrome_batch():
    seen = []

    def handler(request: httpx.Request):
        from urllib.parse import parse_qs

        qs = parse_qs(request.content.decode())["q"]
        seen.append(len(qs))
        return httpx.Response(200, json=[[f"译:{q}", "en"] for q in qs])

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            texts = [f"sentence {i}" for i in range(120)]
            out = await GoogleDictChrome(client, group_items=50).translate(texts, "zh-CN")
            assert out == [f"译:{t}" for t in texts]
            assert sorted(seen) == [20, 50, 50]  # 120 句只发 3 个请求

    run(go())


def test_fallback_cooldown():
    class P:
        def __init__(self, name, fail=None):
            self.name, self.fail, self.calls = name, fail, 0

        async def translate(self, texts, target):
            self.calls += 1
            if self.fail:
                raise self.fail
            return [f"{self.name}:{t}" for t in texts]

    now = {"t": 0.0}
    a = P("a", MTError("429", rate_limited=True))
    b = P("b")
    fb = FallbackMT([a, b], cooldown=600, clock=lambda: now["t"])

    async def go():
        assert await fb.translate(["x"], "zh") == ["b:x"]
        assert await fb.translate(["y"], "zh") == ["b:y"]
        assert a.calls == 1  # 冷却期内不再打被限流的来源
        now["t"] = 601
        a.fail = None
        assert await fb.translate(["z"], "zh") == ["a:z"]  # 冷却结束恢复首选
        # 全部失败
        a.fail = MTError("down")
        b.fail = MTError("down too")
        with pytest.raises(MTError):
            await fb.translate(["w"], "zh")

    run(go())


@pytest.mark.parametrize("status", [400, 403])
def test_gtx_client_error_no_retry(status):
    n = {"i": 0}

    def handler(request):
        n["i"] += 1
        return httpx.Response(status)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(MTError):
                await GoogleGtx(client, backoff=0.01).translate(["ok"], "zh-CN")
            assert n["i"] == 1

    run(go())


def test_empty_translation_falls_back_and_is_not_cached(tmp_path):
    class P:
        def __init__(self, name, empty_for):
            self.name, self.empty_for, self.seen = name, empty_for, []

        async def translate(self, texts, target):
            self.seen.append(list(texts))
            return ["" if t in self.empty_for else f"{self.name}:{t}" for t in texts]

    a = P("a", {"hard one here", "always empty text"})
    b = P("b", {"always empty text"})
    fb = FallbackMT([a, b])

    async def go():
        out = await fb.translate(["easy text here", "hard one here", "always empty text"], "zh")
        assert out == ["a:easy text here", "b:hard one here", ""]
        assert b.seen == [["hard one here", "always empty text"]]  # 只把空的交给下一个来源

        app = create_app(tmp_path, mt_provider=fb, llm_factory=lambda: FakeLLM(lambda u: "0"))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765") as c:
            r = (await c.post("/api/mt", json={"items": [{"text": "always empty text"}]}, headers=HEADERS)).json()["results"]
            assert r[0]["mt"] is None  # 空译文按失败返回
            assert app.state.cache.count() == 0  # 不缓存
            s = (await c.post("/api/stats", headers=HEADERS)).json()
            assert "空译文" in s["mt_last_error"]

    run(go())


def test_cache_purges_empty_rows(tmp_path):
    from livetrans.cache import Cache

    c = Cache(tmp_path / "c.db")
    c.db.execute("INSERT INTO cache VALUES ('k1', '', NULL, 1, 'm', 0)")
    c.db.execute("INSERT INTO cache VALUES ('k2', '好', NULL, 1, 'm', 0)")
    c.db.commit()
    c.close()
    c = Cache(tmp_path / "c.db")
    assert set(c.get_many(["k1", "k2"])) == {"k2"}


def test_tag_loss_falls_back_to_next_source_and_terms_protected(tmp_path):
    seen = {}

    class DropsTags:
        name = "drops"

        async def translate(self, texts, target):
            seen.setdefault("drops", []).extend(texts)
            return ["丢了标签的译文" for _ in texts]

    class KeepsTags:
        name = "keeps"

        async def translate(self, texts, target):
            seen.setdefault("keeps", []).extend(texts)
            return [t.replace("Click", "点击").replace("upgrade", "升级") for t in texts]

    fb = FallbackMT([DropsTags(), KeepsTags()])

    async def go():
        app = create_app(tmp_path, mt_provider=fb, llm_factory=lambda: FakeLLM(lambda u: "0"))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765") as c:
            src = "Click <a i=0>upgrade</a> on Hugging Face now"
            r = (await c.post("/api/mt", json={"items": [{"text": src}]}, headers=HEADERS)).json()["results"]
            assert r[0]["mt"] == "点击 <a i=0>升级</a> on Hugging Face now"
            # 默认不翻译词被包上 translate=no 送去机翻，结果里已去掉
            assert seen["drops"][0] == 'Click <a i=0>upgrade</a> on <span translate="no">Hugging Face</span> now'
            assert "span" not in r[0]["mt"]

    run(go())


def test_usage_persisted_and_reverify_opt_in(tmp_path):
    async def go():
        app, c, mt, llm = make(tmp_path, script=lambda u: "0")
        body = {"items": [{"text": SENT}]}
        r = (await c.post("/api/mt", json=body, headers=HEADERS)).json()["results"]
        await c.post("/api/verify", json={"items": [{"text": SENT, "mt": r[0]["mt"]}]}, headers=HEADERS)
        days = (await c.post("/api/usage", headers=HEADERS)).json()["days"]
        assert days[0]["mt_texts"] == 1 and days[0]["llm_lines"] == 1 and days[0]["input_tokens"] > 0

        # 换模型：默认不重新校对
        await c.post("/api/settings/set", json={"model": "another-model"}, headers=HEADERS)
        r = (await c.post("/api/mt", json=body, headers=HEADERS)).json()["results"]
        assert r[0]["verify"] is False
        # 打开“换模型后重新校对”
        await c.post("/api/settings/set", json={"reverify_on_model_change": True}, headers=HEADERS)
        r = (await c.post("/api/mt", json=body, headers=HEADERS)).json()["results"]
        assert r[0]["verify"] is True

    run(go())


def test_cache_lru_touch(tmp_path):
    from livetrans.cache import Cache

    c = Cache(tmp_path / "c.db", max_entries=10**6)
    c.put_mt([(f"k{i}", "x") for i in range(1100)])
    c.max_entries = 1000
    c.db.execute("UPDATE cache SET ts = 1")  # 全部变“很旧”
    c.db.commit()
    c.get_many(["k0"])  # 用到 k0
    c.evict_now()
    assert "k0" in c.get_many(["k0"])  # 最近用过的没被淘汰
    assert c.count() == 900


def test_parallel_batches_count_one_rate_limit_once():
    """一屏分几批同时翻译，同一次限流只记一次，冷却时间不能翻几倍。"""
    class Limited:
        name = "a"

        async def translate(self, texts, target):
            await asyncio.sleep(0.01)
            raise MTError("429", rate_limited=True)

    class Fine:
        name = "b"

        async def translate(self, texts, target):
            return ["好"] * len(texts)

    async def main():
        mt = FallbackMT([Limited(), Fine()], cooldown=600)
        outs = await asyncio.gather(*(mt.translate(["x"], "zh-CN") for _ in range(6)))
        assert outs == [["好"]] * 6
        assert 590 < mt.status()[0]["cooldown_left"] <= 600
    asyncio.run(main())


def test_retry_uses_fresh_connection():
    """空闲连接可能已经断了：第一次失败后马上换新连接。"""
    def dead(request):
        raise httpx.ReadTimeout("dead", request=request)

    async def main():
        async with httpx.AsyncClient(transport=httpx.MockTransport(dead)) as old, httpx.AsyncClient(
                transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[["好", "en"]]))) as new:
            out = await GoogleDictChrome(old, retry_client=new, backoff=30).translate(["ok"], "zh-CN")
        assert out == ["好"]
    asyncio.run(main())
