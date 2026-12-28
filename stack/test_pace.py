"""Замеры не вызывают модель, служебные роли могут работать на втором движке."""
from pathlib import Path
import sys
import asyncio
import httpx
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from stack import test_interrupted as t
from app import pace, storage, config
from app.llm import llm
from app.main import app
from fastapi.testclient import TestClient

tc = TestClient(app)
g = t._game()
url = "/api/games/"+g["id"]+"/pace"
assert tc.get(url).json()["turns"] == []
assert tc.put(url,json={"context":-1}).status_code==422
assert tc.put(url,json={"context":2048,"tokens":480,"temperature":0.55,"top_p":0.8}).status_code==200
with t.patched(tokens=["Скрытый текст."]):
    t._turn(tc,g["id"])
    assert t.CALLS["stream"]==1
with t.patched(tokens=["Обрыв"],exc=t.BREAK):
    t._turn(tc,g["id"])
rows=tc.get(url).json()["turns"]
assert len(rows)==2 and "Скрытый" not in str(rows) and "Обрыв" not in str(rows)
assert rows[0]["outcome"]=="interrupted" and rows[1]["first_ms"] is not None
assert {"memory","judge","narrate","settle"} <= rows[1]["phases"].keys()
g=storage.load(g["id"])
assert pace.settings(g)["tokens"]==480
with patch.object(type(llm),"local_model",new="другой мастер"):
    assert not pace.settings(g).get("tokens")
hist=[{"role":"system","content":"Заметка и обязательный факт"}]+[{"role":"user","content":str(i)*800} for i in range(20)]
short=pace.fit(g,hist)
assert short[0]==hist[0] and short[-2:]==hist[-2:] and len(short)<len(hist)
g=t._game()
with t.patched(tokens=["Текст."]):
    assert t._round(g)["ok"]
assert tc.get("/api/games/"+g["id"]+"/pace").json()["turns"][0]["kind"]=="mp"
async def helper():
    calls=[]
    def respond(r):
        calls.append(str(r.url))
        return httpx.Response(200,json={"choices":[{"message":{"content":'{"ok":1}'}}]})
    with patch.object(config.config,"service_port",5578), patch.object(httpx.AsyncHTTPTransport,"handle_async_request",side_effect=respond):
        assert (await llm.chat_json([{"role":"user","content":"Тест"}],role="judge",reasoning=False))["ok"]==1
        assert calls==["http://127.0.0.1:5578/v1/chat/completions"]
    # Отказ от параметра на втором сервере не должен менять основной.
    bodies = []
    def old_server(r):
        import json
        body = json.loads(r.content)
        bodies.append((r.url.port, body.get("reasoning_effort")))
        if r.url.port == 5578 and len(bodies) == 1:
            return httpx.Response(400, text="unknown reasoning_effort")
        if r.url.port == 5578:
            return httpx.Response(503)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok":1}'}}]})
    with patch.object(config.config, "service_port", 5578), patch.object(
            httpx.AsyncHTTPTransport, "handle_async_request", side_effect=old_server):
        assert (await llm.chat_json([{"role":"user","content":"Тест"}], role="judge", reasoning=False))["ok"] == 1
        assert bodies == [(5578,"none"), (5578,None), (config.config.engine_port,"none")], bodies
        assert not llm._effort_off
asyncio.run(helper())
print("Замеры, профили, бюджет и локальный помощник — ok")
