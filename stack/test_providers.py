# -*- coding: utf-8 -*-
"""Проверка цепочки провайдеров мастера (app/llm.py): порядок веток, фолбэк,
сеттеры режимов, разбор JSON. Сеть не нужна — httpx.MockTransport.
Каталог сейвов уведён во временный: каждый вызов модели записывает статистику
веток и расход в saves_dir/usage.json — настоящий saves/usage.json не трогается."""
import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from app.config import config  # noqa: E402
from app.llm import LLMError, llm, provider_chain  # noqa: E402

fails = 0

TMP = Path(tempfile.mkdtemp(prefix="sf_providers_"))
REAL_USAGE = Path(config.saves_dir) / "usage.json"   # каким был до набора — таким и останется
USAGE_BEFORE = REAL_USAGE.read_bytes() if REAL_USAGE.exists() else None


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


def ext_reasoning_switchable(request):
    """Думает в reasoning_content, пока в запросе нет параметра отключения."""
    calls["external"] += 1
    body = json.loads(request.content)
    bodies.append(body)
    if body.get("thinking") or body.get("reasoning"):
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=sse_tokens("чистый ответ"))
    events = [json.dumps({"choices": [{"delta": {"reasoning_content": t}}]}) for t in ("дум", "дум")]
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=sse(*events, "[DONE]"))


def ext_reasoning_picky(request):
    """Понимает только reasoning:{enabled:false}; thinking отвергает с 400."""
    calls["external"] += 1
    body = json.loads(request.content)
    bodies.append(body)
    if "thinking" in body:
        return httpx.Response(400, text='{"error": {"message": "Unrecognized request argument: thinking"}}')
    if body.get("reasoning"):
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=sse_tokens("второй вариант"))
    events = [json.dumps({"choices": [{"delta": {"reasoning_content": t}}]}) for t in ("дум", "дум")]
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=sse(*events, "[DONE]"))


def ext_json_reasoning_switchable(request):
    """JSON-вариант: думает, пока в запросе нет параметра отключения."""
    calls["external"] += 1
    body = json.loads(request.content)
    bodies.append(body)
    if body.get("thinking"):
        return httpx.Response(200, json={"choices": [{"message": {"content": "{\"ok\": 1}"}}]})
    return httpx.Response(200, json={"choices": [{"message": {"content": "",
                                                              "reasoning_content": "думаю"}}]})


def ext_json_reasoning_picky(request):
    """JSON-вариант привереды: thinking отвергает (400), reasoning принимает."""
    calls["external"] += 1
    body = json.loads(request.content)
    if "thinking" in body:
        return httpx.Response(400, text='{"error": {"message": "Unrecognized request argument: thinking"}}')
    if body.get("reasoning"):
        return httpx.Response(200, json={"choices": [{"message": {"content": "{\"ok\": 2}"}}]})
    return httpx.Response(200, json={"choices": [{"message": {"content": "", "reasoning_content": "дум"}}]})


def ext_param_blind(request):
    """Отвергает оба параметра отключения рассуждений (4xx); чистый запрос работает."""
    calls["external"] += 1
    body = json.loads(request.content)
    if "thinking" in body or "reasoning" in body:
        return httpx.Response(400, text='{"error": {"message": "Unrecognized request argument"}}')
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=sse_tokens("теперь чистый"))


def local_json_reasoning_only(request):
    """Локальная ветка отдала только рассуждения (thinking-GGUF в KoboldCpp)."""
    calls["local"] += 1
    return httpx.Response(200, json={"choices": [{"message": {"content": "", "reasoning_content": "дум"}}]})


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
    saved_reasoning = llm._reasoning_off
    try:
        # каждый вызов модели пишет статистику и расход в saves_dir/usage.json — сейвы
        # уводим во временный каталог. До конца процесса, без возврата в finally:
        # потребитель, вышедший из стрима раньше конца, закрывается с задержкой, и
        # stat_call из finally генератора берёт путь в момент записи — уже после main
        config.saves_dir = TMP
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
        check("изоляция: статистика вызовов пишется во временный saves_dir, настоящий usage.json не тронут",
              (TMP / "usage.json").is_file()
              and (REAL_USAGE.read_bytes() if REAL_USAGE.exists() else None) == USAGE_BEFORE, True)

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
        # адаптивное выключение рассуждений: та же ветка повторяется с параметром
        set_chain("hybrid", "external")
        llm._reasoning_off = None
        calls.update(local=0, external=0); bodies.clear()
        llm._local_session = lambda: fake_client(local_ok)
        llm._external_session = lambda: fake_client(ext_reasoning_switchable)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("рассуждения: ответ пришёл после повтора ветки", out, "чистый ответ")
        check("рассуждения: у внешней было 2 попытки", calls["external"], 2)
        check("рассуждения: вторая попытка с thinking off", bodies[-1].get("thinking"), {"type": "disabled"})
        check("рассуждения: локальная не дёргалась", calls["local"], 0)
        calls.update(external=0); bodies.clear()
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("рассуждения: сработавший параметр запомнен", bodies[0].get("thinking"), {"type": "disabled"})
        check("рассуждения: повтор больше не нужен", calls["external"], 1)

        # строгий сервер: thinking отвергает (400), reasoning принимает
        llm._reasoning_off = None
        calls.update(local=0, external=0); bodies.clear()
        llm._external_session = lambda: fake_client(ext_reasoning_picky)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("лестница: ответ через второй параметр", out, "второй вариант")
        check("лестница: три попытки (чистый, 400, другой параметр)", calls["external"], 3)
        check("лестница: запомнен работающий параметр", llm._reasoning_off, {"reasoning": {"enabled": False}})
        calls.update(external=0)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("лестница: следующий запрос сразу с ним", calls["external"], 1)

        # рассуждения не выключаются ничем — фолбэк; память не отравляется
        llm._reasoning_off = None
        calls.update(local=0, external=0)
        llm._local_session = lambda: fake_client(local_ok)
        llm._external_session = lambda: fake_client(ext_reasoning_only)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("не выключается: фолбэк на локальную", out, "локальный ответ")
        check("не выключается: перебраны оба параметра", calls["external"], 3)
        calls.update(external=0)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("не выключается: без пожизненной блокировки", calls["external"], 3)
        check("не выключается: память чиста", llm._reasoning_off, None)

        # транспортный сбой с запомненным параметром — сразу фолбэк, без лестницы
        llm._reasoning_off = {"thinking": {"type": "disabled"}}
        calls.update(local=0, external=0)
        llm._local_session = lambda: fake_client(local_ok)
        llm._external_session = lambda: fake_client(ext_500)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("транспорт 500 с параметром: одна попытка", calls["external"], 1)
        check("транспорт 500 с параметром: фолбэк на локальную", out, "локальный ответ")

        llm._external_session = lambda: fake_client(ext_instream_error)
        calls.update(external=0)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("ошибка в потоке с параметром: одна попытка", calls["external"], 1)

        # сервер стал отвергать оба параметра (4xx), чистый запрос работает:
        # параметр забывается, следующая попытка — с чистого запроса
        llm._reasoning_off = {"thinking": {"type": "disabled"}}
        calls.update(local=0, external=0)
        llm._local_session = lambda: fake_client(local_ok)
        llm._external_session = lambda: fake_client(ext_param_blind)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("отвергает параметры: фолбэк на локальную", out, "локальный ответ")
        check("отвергает параметры: память очищена", llm._reasoning_off, None)
        calls.update(local=0, external=0)
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "привет"}])])
        check("отвергает параметры: чистый запрос прошёл", out, "теперь чистый")

        # обе ветки reasoning-only -> понятная ошибка
        llm._reasoning_off = None
        llm._local_session = lambda: fake_client(ext_reasoning_only)
        llm._external_session = lambda: fake_client(ext_reasoning_only)
        try:
            "".join([t async for t in llm.chat_stream([{"role": "user", "content": "x"}])])
            check("все ветки в рассуждениях -> LLMError", False, True)
        except LLMError as exc:
            check("все ветки в рассуждениях -> LLMError про thinking", "рассуждения" in str(exc), True)

        # ошибки внутри SSE-потока
        llm._reasoning_off = None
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

        # chat_json: рассуждения выключаются повтором, параметр запомнен
        llm._reasoning_off = None
        set_chain("external")
        calls.update(external=0); bodies.clear()
        llm._external_session = lambda: fake_client(ext_json_reasoning_switchable)
        res = await llm.chat_json([{"role": "user", "content": "hi"}])
        check("chat_json: рассуждения выключены повтором", res, {"ok": 1})
        check("chat_json: параметр запомнен", llm._reasoning_off, {"thinking": {"type": "disabled"}})

        # chat_json: рассуждения не выключаются -> фолбэк на локальную
        llm._reasoning_off = None
        set_chain("hybrid", "external")
        llm._local_session = lambda: fake_client(local_json({"choices": [{"message": {"content": "{\"ok\": 1}"}}]}))
        llm._external_session = lambda: fake_client(ext_json(
            {"choices": [{"message": {"content": "", "reasoning_content": "думаю"}}]}))
        calls.update(local=0, external=0)
        res = await llm.chat_json([{"role": "user", "content": "hi"}])
        check("chat_json: только рассуждения -> фолбэк на локальную", res, {"ok": 1})
        check("chat_json: у внешней было 3 попытки", calls["external"], 3)
        llm._reasoning_off = None

        # chat_json: строгий сервер (4xx на thinking) — лестница работает и здесь
        set_chain("external")
        calls.update(external=0)
        llm._external_session = lambda: fake_client(ext_json_reasoning_picky)
        res = await llm.chat_json([{"role": "user", "content": "hi"}])
        check("chat_json: 4xx на параметр -> следующий параметр", res, {"ok": 2})
        check("chat_json: три запроса (чистый, thinking, reasoning)", calls["external"], 3)
        check("chat_json: запомнен reasoning", llm._reasoning_off, {"reasoning": {"enabled": False}})

        # chat_json: локальная reasoning-only не отравляет память внешней ветки
        llm._reasoning_off = None
        set_chain("hybrid", "local")
        calls.update(local=0, external=0)
        llm._local_session = lambda: fake_client(local_json_reasoning_only)
        llm._external_session = lambda: fake_client(ext_json_reasoning_switchable)
        res = await llm.chat_json([{"role": "user", "content": "hi"}])
        check("chat_json: локальные рассуждения -> внешняя с параметром", res, {"ok": 1})
        check("chat_json: память выучена, не отравлена", llm._reasoning_off, {"thinking": {"type": "disabled"}})

        # chat_json: ремонт JSON и лестница делят бюджет — максимум 3 запроса на ветку
        seq = {"n": 0}

        def ext_json_mixed(request):
            seq["n"] += 1
            calls["external"] += 1
            if seq["n"] == 2:
                return httpx.Response(200, json={"choices": [{"message": {"content": "",
                                                                          "reasoning_content": "дум"}}]})
            return httpx.Response(200, json={"choices": [{"message": {"content": "не JSON"}}]})

        llm._reasoning_off = None
        set_chain("hybrid", "external")
        llm._local_session = lambda: fake_client(local_json({"choices": [{"message": {"content": "{\"ok\": 1}"}}]}))
        llm._external_session = lambda: fake_client(ext_json_mixed)
        calls.update(local=0, external=0)
        res = await llm.chat_json([{"role": "user", "content": "hi"}])
        check("chat_json: смешанный сбой -> фолбэк на локальную", res, {"ok": 1})
        check("chat_json: бюджет ветки — 3 запроса", calls["external"], 3)
        llm._reasoning_off = None

        # ---------- 3b. короткий ответ без рассуждений (reasoning_effort локальной ноге) ----------
        # Живой замер 24.12.2026 (KoboldCpp 1.125.1, думающая модель): на карточке НПС тот же
        # запрос то отвечал за 45 с, то сжигал все 400 токенов на <think> и не выдавал ни слова.
        # reasoning_effort=none обрывает рассуждения на стороне движка: ответ за 15 с и всегда
        # в пределах лимита. Ни chat_template_kwargs, ни /no_think у этой модели не работают.
        effort_bodies: list[dict] = []

        def local_effort(request):
            calls["local"] += 1
            effort_bodies.append(json.loads(request.content))
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_tokens("якорь"))

        def local_effort_blind(request):
            """Старый движок: поля reasoning_effort не знает — 400 называет его."""
            calls["local"] += 1
            effort_bodies.append(json.loads(request.content))
            if "reasoning_effort" in effort_bodies[-1]:
                return httpx.Response(400, json={"error": {"message": "Unrecognized request argument: reasoning_effort"}})
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_tokens("якорь"))

        def local_bad_request(request):
            calls["local"] += 1
            return httpx.Response(400, text="context length exceeded")

        llm._effort_off = False
        set_chain("local")
        llm._local_session = lambda: fake_client(local_effort)
        effort_bodies.clear()
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "х"}], reasoning=False)])
        check("без рассуждений: локальной ноге уходит reasoning_effort=none",
              (out, effort_bodies[-1].get("reasoning_effort")), ("якорь", "none"))
        "".join([t async for t in llm.chat_stream([{"role": "user", "content": "х"}])])
        check("обычный вызов: поля нет — рассуждения мастера не трогаем", "reasoning_effort" in effort_bodies[-1], False)

        # внешней ноге поле не шлём: у разных API свои допустимые значения, «none» там может быть ошибкой
        set_chain("external")
        llm._external_session = lambda: fake_client(ext_ok)
        bodies.clear()
        "".join([t async for t in llm.chat_stream([{"role": "user", "content": "х"}], reasoning=False)])
        check("без рассуждений: внешней ноге поле не уходит", "reasoning_effort" in bodies[-1], False)

        # старый движок без поля: 400 называет поле -> тот же запрос без него, дальше поле не шлём
        set_chain("local")
        llm._effort_off = False
        llm._local_session = lambda: fake_client(local_effort_blind)
        calls.update(local=0)
        effort_bodies.clear()
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "х"}], reasoning=False)])
        check("старый движок не знает поля: повтор без него, ответ получен",
              (out, calls["local"], ["reasoning_effort" in b for b in effort_bodies]), ("якорь", 2, [True, False]))
        calls.update(local=0)
        effort_bodies.clear()
        out = "".join([t async for t in llm.chat_stream([{"role": "user", "content": "х"}], reasoning=False)])
        check("…и до перезапуска поле больше не шлём",
              (out, calls["local"], ["reasoning_effort" in b for b in effort_bodies]), ("якорь", 1, [False]))

        # 400 по другой причине — не повод считать поле виноватым: одна попытка, ошибка как раньше
        llm._effort_off = False
        llm._local_session = lambda: fake_client(local_bad_request)
        calls.update(local=0)
        try:
            "".join([t async for t in llm.chat_stream([{"role": "user", "content": "х"}], reasoning=False)])
            check("400 по другой причине: одна попытка и ошибка, поле не виновато", "не было ошибки", "LLMError")
        except LLMError:
            check("400 по другой причине: одна попытка и ошибка, поле не виновато", (calls["local"], llm._effort_off), (1, False))
        llm._effort_off = False

        # ---------- 3c. JSON-вызов без рассуждений (пункт 8 сцены 4) ----------
        # Живой замер 25.12.2026 (та же модель): судья думал 42–63 с, состояние 127 с и однажды
        # сожгло ровно 300 из 300 токенов на рассуждения — ветка молча считалась не ответившей.
        # Судья, состояние, спутник, ИИ-игрок и название главы — короткие ответы; флаг тот же, что у стрима.
        json_ok = {"choices": [{"message": {"content": '{"needs_check": false, "stat": "dex", "dc": 12, "reason": "", "mode": ""}'}}]}

        def local_json_effort(request):
            calls["local"] += 1
            effort_bodies.append(json.loads(request.content))
            return httpx.Response(200, json=json_ok)

        def local_json_effort_blind(request):
            """Старый движок: поля reasoning_effort не знает — 400 называет его."""
            calls["local"] += 1
            effort_bodies.append(json.loads(request.content))
            if "reasoning_effort" in effort_bodies[-1]:
                return httpx.Response(400, json={"error": {"message": "Unrecognized request argument: reasoning_effort"}})
            return httpx.Response(200, json=json_ok)

        async def json_try(**kw):
            """JSON-вызов, который не роняет набор: сбой ветки возвращается строкой —
            провал проверки будет явной строкой FAIL, а не трассировкой."""
            try:
                return await llm.chat_json([{"role": "user", "content": "х"}], **kw)
            except LLMError as exc:
                return f"LLMError: {exc}"

        llm._effort_off = False
        set_chain("local")
        llm._local_session = lambda: fake_client(local_json_effort)
        effort_bodies.clear()
        res = await json_try(reasoning=False, role="judge")
        check("JSON без рассуждений: локальной ноге уходит reasoning_effort=none",
              (isinstance(res, dict) and res.get("needs_check"), effort_bodies[-1].get("reasoning_effort") if effort_bodies else None),
              (False, "none"))
        await json_try()
        check("JSON-вызов обычный: поля нет — рассуждения не трогаем", "reasoning_effort" in effort_bodies[-1], False)

        # внешней ноге поле не шлём — как у стрима: допустимые значения у API разные
        set_chain("external")
        llm._external_session = lambda: fake_client(ext_json(json_ok))
        bodies.clear()
        res = await json_try(reasoning=False)
        check("JSON без рассуждений: внешней ноге поле не уходит",
              (isinstance(res, dict), "reasoning_effort" in bodies[-1] if bodies else None), (True, False))

        # старый движок без поля: 400 называет поле -> тот же запрос без него, дальше поле не шлём
        set_chain("local")
        llm._effort_off = False
        llm._local_session = lambda: fake_client(local_json_effort_blind)
        calls.update(local=0)
        effort_bodies.clear()
        res = await json_try(reasoning=False)
        check("старый движок не знает поля: JSON-повтор без него, ответ получен",
              (isinstance(res, dict) and res.get("needs_check"), calls["local"],
               ["reasoning_effort" in b for b in effort_bodies]), (False, 2, [True, False]))
        calls.update(local=0)
        effort_bodies.clear()
        res = await json_try(reasoning=False)
        check("…и до перезапуска поле больше не шлём (JSON)",
              (isinstance(res, dict), calls["local"], ["reasoning_effort" in b for b in effort_bodies]), (True, 1, [False]))
        llm._effort_off = False

        # пустой блок размышлений и конец: модель получила «не рассуждать», но выдала только
        # пустой <think> (живой замер 25.12.2026 на Qwen: спутник — 17 токенов, реплика пропущена).
        # Один строгий повтор на той же ветке — лишь когда флаг уходил: без него «только
        # рассуждения» значат, что лимит сгорел на думанье, и повтор сожгл бы его ещё раз
        def local_json_empty_think(request):
            body = json.loads(request.content)
            calls["local"] += 1
            effort_bodies.append(body)
            strict = any(m.get("role") == "system" and "ОТВЕТ" in str(m.get("content", "")) for m in body["messages"])
            if strict:
                return httpx.Response(200, json=json_ok)
            return httpx.Response(200, json={"choices": [{"message": {"content": "", "reasoning_content": "<think>\n\n</think>"}}]})

        llm._local_session = lambda: fake_client(local_json_empty_think)
        calls.update(local=0)
        effort_bodies.clear()
        res = await json_try(reasoning=False, role="companion")
        check("пустой блок размышлений после флага: один строгий повтор — ответ получен",
              (isinstance(res, dict) and res.get("needs_check"), calls["local"],
               ["reasoning_effort" in b for b in effort_bodies]), (False, 2, [True, True]))
        calls.update(local=0)
        res = await json_try()
        check("только рассуждения без флага (лимит сгорел на думанье): повтора нет — ошибка сразу",
              (isinstance(res, str) and res.startswith("LLMError"), calls["local"]), (True, 1))

        # ---------- 3d. короткие роли просят ответ без рассуждений ----------
        from app import gm, settings as settings_mod
        seen: list[tuple] = []
        streams: list[tuple] = []
        diag_prompts: list[str] = []

        async def fake_json(messages, **kw):
            seen.append((kw.get("role"), kw.get("reasoning")))
            return {"needs_check": False, "title": "Тихая гавань", "action": "Берта хмурится.", "choices": ["идти к маяку"],
                    "hp_change": 0, "gold_change": 0, "xp_award": 0, "inventory_add": [], "inventory_remove": [],
                    "quest_updates": [], "npc_updates": [], "scene_en": "", "locations": [], "items": []}

        async def fake_stream(messages, **kw):
            streams.append((kw.get("role"), kw.get("reasoning")))
            if kw.get("role") == "diag":
                diag_prompts.append(str(messages[-1].get("content", "")))
            yield "связь есть"

        saved_json, saved_stream = llm.chat_json, llm.chat_stream
        llm.chat_json, llm.chat_stream = fake_json, fake_stream
        try:
            await gm.chapter_title("Ты входишь в таверну и видишь пустой зал.")
            await gm.decide_check([{"role": "user", "content": "Ты стоишь на пирсе."}], "отпереть замок отмычкой")
            await gm.extract_state("Ты теряешь 4 здоровья и находишь 15 золотых.")
            await gm.companion_action("Мастер рассказывает сцену.", {"name": "Берта", "personality": "ворчливая"})
            await gm.ai_player_action("Мастер рассказывает сцену.", {"name": "Тим", "race": "человек"})
            # сверх списка пункта — по живому замеру 25.12.2026: те же симптомы
            await gm.generate_choices("Ты входишь в таверну и видишь пустой зал.", "novel", "Порт")
            await gm.summarize_chunk("Прежняя хроника.", "Новые события.")
            diag = await settings_mod.diag_llm()
        finally:
            llm.chat_json, llm.chat_stream = saved_json, saved_stream
        check("короткие роли зовут модель без рассуждений: название главы, судья, состояние, спутник, ИИ-игрок, выборы новеллы",
              seen, [("chapter_title", False), ("judge", False), ("state", False), ("companion", False),
                     ("ai_player", False), ("choices", False)])
        check("летописец сжатия и пробный запрос диагностики — тоже без рассуждений (и диагностика при этом отвечает)",
              (streams, diag.get("ok"), diag.get("reply")), ([("chronicle", False), ("diag", False)], True, "связь есть"))
        # пробник просит конкретное слово, а не спрашивает у модели: на вопрос «связь есть?»
        # Nemotron-3.5-Bolt отвечал «Нет» 3 из 3 — и интерфейс показывал галочку рядом с «Нет»
        check("пробник диагностики велит ответить «Да», а не спрашивает, есть ли связь",
              diag_prompts[-1:] or [""], ["Это проверка связи. Ответь одним словом: Да"])

        # страж по исходникам: вызов модели без флага обязан принадлежать роли из списка рассуждающих —
        # новый вызов без флага краснеет, пока его не снабдят флагом или осознанно не внесут в список.
        # Рассуждения оставлены творческим ролям: рассказчик (три вызова), генератор героя, реплика ИИ-героя,
        # находки и русификация названий
        thinking = {"narrator", "hero_gen", "pc_reply", "loot", "russify"}
        unlabeled, pondering = [], set()
        for path in sorted((Path(__file__).resolve().parent.parent / "app").glob("*.py")):
            text = path.read_text(encoding="utf-8")
            for match in re.finditer(r"llm\.(chat_stream|chat_json)\(", text):
                # текст вызова — до парной закрывающей скобки (вызовы многострочные)
                end, depth = match.end(), 1
                while end < len(text) and depth:
                    depth += {"(": 1, ")": -1}.get(text[end], 0)
                    end += 1
                call = text[match.end():end - 1]
                found = re.search(r'role="([a-z_]+)"', call)
                role = found.group(1) if found else ""
                if "reasoning=False" in call:
                    continue
                pondering.add(role)
                if role not in thinking:
                    unlabeled.append(f"{path.name}:{text.count(chr(10), 0, match.start()) + 1}:{role or '?'}")
        check("каждый вызов модели либо без рассуждений, либо принадлежит роли из списка рассуждающих",
              unlabeled, [])
        check("список рассуждающих ролей не устарел: каждая роль списка ещё зовётся без флага",
              sorted(pondering), sorted(thinking))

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
        llm._reasoning_off = saved_reasoning
        llm._effort_off = False


asyncio.run(main())
shutil.rmtree(TMP, ignore_errors=True)   # после asyncio.run: дожатые им генераторы уже отписались

print("\nПРОВАЛОВ: %d" % fails if fails else "\nВсе проверки пройдены")
sys.exit(1 if fails else 0)
