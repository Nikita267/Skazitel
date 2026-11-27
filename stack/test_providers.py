# -*- coding: utf-8 -*-
"""Проверка цепочки провайдеров мастера (app/llm.py): порядок веток, фолбэк,
сеттеры режимов, разбор JSON. Сеть не нужна — httpx.MockTransport."""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from app.config import config  # noqa: E402
from app.llm import LLMError, llm, provider_chain  # noqa: E402

fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += 0 if ok else 1
    print(("  ok  " if ok else " FAIL ") + name + ("" if ok else f"\n        Got:  {got!r}\n        Want: {want!r}"))


def sse(*events):
    return "".join(f"data: {e}\n\n" for e in events).encode()


def fake_client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://fake/v1")


def sse_tokens(*texts):
    events = [json.dumps({"choices": [{"delta": {"content": t}}]}) for t in texts]
    return sse(*events, "[DONE]")


# --- счётчики вызовов и перехваченные тела запросов ---
calls = {"local": 0, "external": 0}
bodies: list[dict] = []


def ext_ok(request):
    calls["external"] += 1
    bodies.append(json.loads(request.content))
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=sse_tokens("внешний ", "токен"))


def local_ok(request):
    calls["local"] += 1
    bodies.append(json.loads(request.content))
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=sse_tokens("локальный ответ"))


def ext_500(request):
    calls["external"] += 1
    return httpx.Response(500, text="boom")


def ext_connect_error(request):
    calls["external"] += 1
    raise httpx.ConnectError("no route to host")


def ext_empty(request):
    """200 + SSE без единого токена контента (пустой ответ/фильтр)."""
    calls["external"] += 1
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=sse(json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
                                      "[DONE]"))


def ext_junk(request):
    """мусорные строки SSE вокруг нормальных чанков."""
    calls["external"] += 1
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=b": keep-alive\n\n" + b"event: ping\n\n" +
                                  sse_tokens("чистыйтекст") +
                                  b"data: {broken json\n\n" + b"data: [DONE]\n\n")


def ext_invalid_url_session():
    raise httpx.InvalidURL("malformed base url")


def ext_reasoning_only(request):
    """200 + SSE, где все токены ушли в reasoning_content (thinking-модель)."""
    calls["external"] += 1
    events = [json.dumps({"choices": [{"delta": {"reasoning_content": t}}]}) for t in ("дум", "дум")]
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=sse(*events, "[DONE]"))


def ext_instream_error(request):
    """200, но внутри SSE-потока объект error (баланс, лимит — часть шлюзов так сигналят)."""
    calls["external"] += 1
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=sse(json.dumps({"error": {"message": "Insufficient Balance",
                                                           "type": "billing"}}),
                                      "[DONE]"))


def ext_token_then_error(request):
    """Сначала токен контента, затем ошибка в потоке — повтор дал бы дубль."""
    calls["external"] += 1
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=sse(json.dumps({"choices": [{"delta": {"content": "нача"}}]}),
                                      json.dumps({"error": {"message": "server overloaded"}}),
                                      "[DONE]"))


async def ext_stream_break(request):
    calls["external"] += 1

    async def gen():
        yield b"data: " + json.dumps({"choices": [{"delta": {"content": "начало"}}]}).encode() + b"\n\n"
        await asyncio.sleep(0)
        raise httpx.ReadError("peer closed")

    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=gen())


def ext_json(payload):
    def handler(request):
        calls["external"] += 1
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=payload)
    return handler


def local_json(payload):
    def handler(request):
        calls["local"] += 1
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=payload)
    return handler


def set_chain(mode, primary="external", ext_ready=True):
    config.llm_provider = mode
    config.hybrid_text_primary = primary
    config.external_base_url = "https://api.example.com/v1" if ext_ready else ""
    config.external_model = "gpt-test" if ext_ready else ""


async def main():
    saved_cfg = dict(llm_provider=config.llm_provider, hybrid_text_primary=config.hybrid_text_primary,
                     external_base_url=config.external_base_url, external_model=config.external_model,
                     image_provider=config.image_provider, hybrid_image_primary=config.hybrid_image_primary,
                     image_ext_base_url=config.image_ext_base_url, image_ext_model=config.image_ext_model,
                     api_key_env=config.api_key_env)
    saved_env = os.environ.get("SKAZITEL_TEST_LLM_KEY")
    saved_local, saved_ext = llm._local_session, llm._external_session
    saved_last = llm.last_provider
    try:
        os.environ.pop("SKAZITEL_TEST_LLM_KEY", None)

        # ---------- 1. матрица provider_chain ----------
        set_chain("local")
        check("text: local -> [local]", provider_chain("text"), ["local"])
        set_chain("hybrid", ext_ready=False)
        check("text: hybrid без внешней ноги -> [local]", provider_chain("text"), ["local"])
        set_chain("external")
        check("text: external -> [external]", provider_chain("text"), ["external"])
        set_chain("hybrid", "external")
        check("text: hybrid ext-first -> [external, local]", provider_chain("text"), ["external", "local"])
        set_chain("hybrid", "local")
        check("text: hybrid local-first -> [local, external]", provider_chain("text"), ["local", "external"])
        config.llm_provider = "banana"
        check("text: мусорный режим -> [local]", provider_chain("text"), ["local"])
        set_chain("hybrid", "чушь")
        check("text: мусорный приоритет -> external", provider_chain("text"), ["external", "local"])

        config.image_provider = "hybrid"
        config.hybrid_image_primary = "local"
        config.image_ext_base_url = "https://img.example.com/v1"
        config.image_ext_model = "gpt-image-1"
        check("image: hybrid local-first -> [local, external]", provider_chain("image"), ["local", "external"])
        config.image_ext_model = ""
        check("image: hybrid без внешней ноги -> [local]", provider_chain("image"), ["local"])

        # ---------- 2. chat_stream ----------
        set_chain("hybrid", "external")
        llm._local_session = lambda: fake_client(local_ok)
        llm._external_session = lambda: fake_client(ext_ok)
        calls.update(local=0, external=0); bodies.clear()
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("стрим: отвечает внешняя", out, "внешний токен")
        check("стрим: локальная не дёргалась", calls["local"], 0)
        check("стрим: last_provider=external", llm.last_provider, "external")

        calls.update(local=0, external=0)
        llm._external_session = lambda: fake_client(ext_500)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("фолбэк: внешняя 500 -> локальная", out, "локальный ответ")
        check("фолбэк: last_provider=local", llm.last_provider, "local")

        calls.update(local=0, external=0)
        llm._external_session = lambda: fake_client(ext_connect_error)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("фолбэк: connect error -> локальная", out, "локальный ответ")

        calls.update(local=0, external=0)
        llm._external_session = lambda: fake_client(ext_empty)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("фолбэк: пустой ответ внешней -> локальная", out, "локальный ответ")
        check("фолбэк: пустой ответ — внешняя звалась 1 раз", calls["external"], 1)

        calls.update(local=0, external=0)
        llm._external_session = lambda: fake_client(ext_junk)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("стрим: мусорные SSE-строки пропускаются", out, "чистыйтекст")

        # обратное направление: локальная первичная и падает -> внешняя
        set_chain("hybrid", "local")
        calls.update(local=0, external=0)
        llm._local_session = lambda: fake_client(ext_500)
        llm._external_session = lambda: fake_client(ext_ok)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("фолбэк: локальная упала -> внешняя", out, "внешний токен")

        # обрыв посреди генерации: ошибка, БЕЗ повтора (нет двойного текста)
        set_chain("hybrid", "external")
        calls.update(local=0, external=0)
        llm._local_session = lambda: fake_client(local_ok)
        llm._external_session = lambda: fake_client(ext_stream_break)
        try:
            "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
            check("обрыв посреди генерации -> LLMError", "не было ошибки", "LLMError")
        except LLMError as exc:
            check("обрыв посреди генерации -> LLMError", "обрыв" in str(exc), True)
            check("обрыв: в тексте ошибки есть причина", str(exc).rstrip().endswith(("Error", "ошибка")) or
                  "обрыв ответа" in str(exc), True)
        check("обрыв: локальная НЕ вызывалась", calls["local"], 0)

        # битый base_url (InvalidURL) до запроса -> фолбэк на локальную
        calls.update(local=0, external=0)
        llm._external_session = ext_invalid_url_session
        try:
            out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
            check("фолбэк: InvalidURL внешней -> локальная", out, "локальный ответ")
        except Exception as exc:  # до фикса InvalidURL вылетает необработанным
            check("фолбэк: InvalidURL внешней -> локальная", f"необработанное {type(exc).__name__}", "локальный ответ")

        # обе ветки упали
        llm._local_session = lambda: fake_client(ext_500)
        llm._external_session = lambda: fake_client(ext_500)
        try:
            "".join([t async for t in llm.chat_stream([{"role": "user", "content": "x"}])])
            check("все ветки упали -> LLMError", False, True)
        except LLMError as exc:
            check("все ветки упали -> LLMError перечисляет обе", "external" in str(exc) and "local" in str(exc), True)

        # last_provider сбрасывается в начале запроса (не показывает прошлого)
        set_chain("external")
        llm._external_session = lambda: fake_client(ext_500)
        llm.last_provider = "local"  # устаревшее значение
        try:
            "".join([t async for t in llm.chat_stream([{"role": "user", "content": "x"}])])
        except LLMError:
            pass
        check("last_provider сброшен при неудачном запросе", llm.last_provider, None)

        # ---------- 2.5. thinking-модели и ошибки внутри потока ----------
        set_chain("hybrid", "external")
        calls.update(local=0, external=0)
        llm._local_session = lambda: fake_client(local_ok)
        llm._external_session = lambda: fake_client(ext_reasoning_only)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("фолбэк: только рассуждения -> локальная", out, "локальный ответ")

        llm._local_session = lambda: fake_client(ext_reasoning_only)
        try:
            "".join([t async for t in llm.chat_stream([{"role": "user", "content": "x"}])])
            check("все ветки в рассуждениях -> LLMError", False, True)
        except LLMError as exc:
            check("все ветки в рассуждениях -> LLMError про thinking", "рассуждения" in str(exc), True)

        calls.update(local=0, external=0)
        llm._local_session = lambda: fake_client(local_ok)
        llm._external_session = lambda: fake_client(ext_instream_error)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("фолбэк: ошибка в потоке до токена -> локальная", out, "локальный ответ")

        llm._local_session = lambda: fake_client(ext_instream_error)
        try:
            "".join([t async for t in llm.chat_stream([{"role": "user", "content": "x"}])])
            check("все ветки с ошибкой потока -> LLMError", False, True)
        except LLMError as exc:
            check("ошибка потока: причина сервера видна", "Insufficient Balance" in str(exc), True)

        calls.update(local=0, external=0)
        llm._local_session = lambda: fake_client(local_ok)
        llm._external_session = lambda: fake_client(ext_token_then_error)
        try:
            "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
            check("токен затем ошибка потока -> LLMError", False, True)
        except LLMError as exc:
            check("токен затем ошибка: LLMError с причиной", "server overloaded" in str(exc), True)
        check("токен затем ошибка: локальная НЕ вызывалась (нет дублей)", calls["local"], 0)

        # DeepSeek: thinking выключается в payload автоматически
        set_chain("external")
        config.external_base_url = "https://api.deepseek.com/v1"
        calls.update(external=0); bodies.clear()
        llm._external_session = lambda: fake_client(ext_ok)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("deepseek: стрим работает", out, "внешний токен")
        check("deepseek: в payload thinking отключён", bodies[-1].get("thinking"), {"type": "disabled"})

        config.external_base_url = "https://api.example.com/v1"
        calls.update(external=0); bodies.clear()
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("не-deepseek: thinking в payload не добавляется", "thinking" in bodies[-1], False)

        # ---------- 3. chat_json ----------
        set_chain("hybrid", "external")
        llm._local_session = lambda: fake_client(local_json({"choices": [{"message": {"content": "{\"ok\": 1}"}}]}))
        # отказ OpenAI-формы: 200, content=None + refusal -> должен быть фолбэк на локальную
        llm._external_session = lambda: fake_client(ext_json(
            {"choices": [{"message": {"role": "assistant", "content": None, "refusal": "I can't help"},
                          "finish_reason": "content_filter"}]}))
        calls.update(local=0, external=0)
        try:
            res = await llm.chat_json([{"role": "user", "content": "hi"}])
            check("chat_json: content=None (отказ) -> фолбэк на локальную", res, {"ok": 1})
        except Exception as exc:  # до фикса content=None роняет chat_json TypeError'ом
            check("chat_json: content=None (отказ) -> фолбэк на локальную",
                  f"необработанное {type(exc).__name__}", {"ok": 1})
        check("chat_json: локальная ответила", llm.last_provider, "local")

        # брак JSON -> повтор со строгим напоминанием -> фолбэк
        attempts = {"n": 0}

        def ext_bad_then_worse(request):
            attempts["n"] += 1
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": "не JSON вовсе"}}]})

        llm._external_session = lambda: fake_client(ext_bad_then_worse)
        calls.update(local=0, external=0); bodies.clear()
        res = await llm.chat_json([{"role": "user", "content": "hi"}])
        check("chat_json: брак -> фолбэк на локальную", res, {"ok": 1})
        check("chat_json: у внешней было 2 попытки", attempts["n"], 2)
        retry_bodies = [b for b in bodies if b.get("model") == "gpt-test"]
        check("chat_json: повтор со строгим system-напоминанием",
              any(b.get("temperature") == 0.1 and b["messages"][-1].get("role") == "system" for b in retry_bodies), True)

        # обе ветки не дали JSON
        llm._local_session = lambda: fake_client(local_json({"choices": [{"message": {"content": "мимо"}}]}))
        try:
            await llm.chat_json([{"role": "user", "content": "hi"}])
            check("chat_json: все ветки брак -> LLMError", False, True)
        except LLMError as exc:
            check("chat_json: все ветки брак -> LLMError со списком", "external" in str(exc), True)

        # chat_json: не-стримовый ответ только с рассуждениями -> фолбэк
        set_chain("hybrid", "external")
        llm._local_session = lambda: fake_client(local_json({"choices": [{"message": {"content": "{\"ok\": 1}"}}]}))
        llm._external_session = lambda: fake_client(ext_json(
            {"choices": [{"message": {"content": "", "reasoning_content": "думаю"}}]}))
        res = await llm.chat_json([{"role": "user", "content": "hi"}])
        check("chat_json: только рассуждения -> фолбэк на локальную", res, {"ok": 1})

        # chat_json: DeepSeek тоже получает thinking off в payload
        set_chain("external")
        config.external_base_url = "https://api.deepseek.com/v1"
        llm._external_session = lambda: fake_client(ext_json({"choices": [{"message": {"content": "{\"ok\": 1}"}}]}))
        bodies.clear()
        await llm.chat_json([{"role": "user", "content": "hi"}])
        check("deepseek: chat_json с thinking отключён", bodies[-1].get("thinking"), {"type": "disabled"})

        # ---------- 4. сеттеры режимов ----------
        from app.llm import set_text_provider
        config.api_key_env = "SKAZITEL_TEST_LLM_KEY"
        set_text_provider("hybrid", base_url="http://x.test/", model="m1", api_key="SECRET",
                          hybrid_primary="чушь")
        check("set_text_provider: base_url без хвостового /", config.external_base_url, "http://x.test")
        check("set_text_provider: режим применён", config.llm_provider, "hybrid")
        check("set_text_provider: приоритет нормализован", config.hybrid_text_primary, "external")
        check("set_text_provider: ключ в env", os.environ.get("SKAZITEL_TEST_LLM_KEY"), "SECRET")
        from dataclasses import asdict
        check("set_text_provider: ключ не попадает в поля Config",
              "SECRET" in json.dumps(asdict(config), default=str), False)
        set_text_provider("local")
        check("set_text_provider: возврат на local", (config.llm_provider, provider_chain("text")), ("local", ["local"]))

        # ---------- 5. свойство provider ----------
        set_chain("hybrid", "external")
        check("свойство provider: гибрид с порядком", llm.provider, "hybrid(external→local)")
        set_chain("local")
        check("свойство provider: local", llm.provider, "local")
    finally:
        for k, v in saved_cfg.items():
            setattr(config, k, v)
        if saved_env is None:
            os.environ.pop("SKAZITEL_TEST_LLM_KEY", None)
        else:
            os.environ["SKAZITEL_TEST_LLM_KEY"] = saved_env
        llm._local_session, llm._external_session = saved_local, saved_ext
        llm.last_provider = saved_last


asyncio.run(main())

print("\nПРОВАЛОВ: %d" % fails if fails else "\nВсе проверки пройдены")
sys.exit(1 if fails else 0)
