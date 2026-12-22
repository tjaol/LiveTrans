import asyncio
import base64
import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx

from livetrans.auth import CLIENT_ID, REDIRECT_URI, ChatGPTAuth, account_id_from, build_authorize_url, decode_jwt
from livetrans.llm import ChatGPTCodex


def jwt(claims):
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{enc({'alg': 'none'})}.{enc(claims)}.sig"


ID_TOKEN = jwt({"email": "u@example.com", "https://api.openai.com/auth": {"chatgpt_account_id": "acc-1", "chatgpt_plan_type": "plus"}})


def test_decode_and_account():
    assert decode_jwt(ID_TOKEN)["email"] == "u@example.com"
    assert account_id_from({"id_token": ID_TOKEN}) == "acc-1"
    assert account_id_from({"id_token": "garbage"}) == ""


def test_authorize_url():
    q = parse_qs(urlsplit(build_authorize_url("chal", "st")).query)
    assert q["client_id"] == [CLIENT_ID]
    assert q["redirect_uri"] == [REDIRECT_URI]
    assert q["code_challenge_method"] == ["S256"]
    assert q["scope"] == ["openid profile email offline_access"]
    assert q["state"] == ["st"]


def test_refresh_and_codex_stream(tmp_path):
    seen = {}

    def handler(request: httpx.Request):
        if request.url.path == "/oauth/token":
            form = parse_qs(request.content.decode())
            seen["grant"] = form["grant_type"][0]
            return httpx.Response(200, json={"access_token": "new-access", "id_token": ID_TOKEN, "expires_in": 3600})
        if request.url.path.endswith("/codex/responses"):
            seen["headers"] = dict(request.headers)
            seen["body"] = json.loads(request.content)
            sse = (
                'data: {"type":"response.output_text.delta","delta":"1|河"}\n\n'
                'data: {"type":"response.output_text.delta","delta":"岸"}\n\n'
                'data: {"type":"response.completed","response":{"model":"m","usage":{"input_tokens":50,"output_tokens":3}}}\n\n'
            )
            return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
        return httpx.Response(404)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            auth = ChatGPTAuth(tmp_path, client)
            auth._save({"access_token": "old", "refresh_token": "rt", "id_token": ID_TOKEN, "expires_at": int(time.time()) - 10, "account_id": "acc-1"})
            llm = ChatGPTCodex(client, auth, "gpt-x", "low", "sess")
            res = await llm.complete("SYS", "USER", 100, 10)
            assert res.text == "1|河岸" and res.input_tokens == 50 and res.output_tokens == 3
            assert seen["grant"] == "refresh_token"
            assert seen["headers"]["authorization"] == "Bearer new-access"
            assert seen["headers"]["chatgpt-account-id"] == "acc-1"
            assert seen["body"]["instructions"] == "SYS" and seen["body"]["store"] is False and seen["body"]["stream"] is True
            assert "max_output_tokens" not in seen["body"] and "temperature" not in seen["body"]
            # 刷新响应没带 refresh_token → 保留旧的
            assert json.loads((tmp_path / "chatgpt_auth.json").read_text())["refresh_token"] == "rt"

    asyncio.run(go())


def test_login_callback_flow(tmp_path):
    """真实监听 1455，模拟浏览器回调。"""

    def handler(request: httpx.Request):
        form = parse_qs(request.content.decode())
        assert form["grant_type"] == ["authorization_code"] and form["code"] == ["the-code"]
        assert form["code_verifier"][0]
        return httpx.Response(200, json={"access_token": "a", "refresh_token": "r", "id_token": ID_TOKEN, "expires_in": 3600})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock:
            auth = ChatGPTAuth(tmp_path, mock)
            url = await auth.start_login()
            state = parse_qs(urlsplit(url).query)["state"][0]
            async with httpx.AsyncClient() as browser:
                bad = await browser.get(f"http://127.0.0.1:1455/auth/callback?code=x&state=wrong")
                assert bad.status_code == 400
                ok = await browser.get(f"http://127.0.0.1:1455/auth/callback?code=the-code&state={state}")
                assert ok.status_code == 200 and "登录成功" in ok.text
            st = auth.status()
            assert st["logged_in"] and st["email"] == "u@example.com" and st["plan"] == "plus"
            assert not st["login_pending"]

    asyncio.run(go())
