# -*- coding: utf-8 -*-
"""Расходы внешней ветки и дневной потолок. Поле usage ответа API раньше не
читалось: токены и картинки внешней модели нигде не считались, остановить
расход было нельзя.

Расход ведётся за день (saves/usage.json — перезапуск сервера счёт не сбрасывает);
у стрима usage приходит финальным чанком (stream_options.include_usage), у JSON —
в теле ответа; нет usage — оценка по знакам. Когда потрачен дневной лимит,
provider_chain убирает внешнюю ногу: запросы идут локальной ветке, а ход один раз
за день сообщает об этом событием notice.
Запуск: python stack/test_usage.py (движок и сеть не нужны)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)  # StaticFiles в app.main монтирует "app/static" относительно CWD
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from app import config, images, storage  # noqa: E402
from app import usage as usage_mod  # noqa: E402 — модуль (подменяем _today)
from app.usage import usage  # noqa: E402 — экземпляр-счётчик
import app.engine as engine_mod  # noqa: E402
import app.main as m  # noqa: E402
import app.mp as mp_mod  # noqa: E402
import app.settings as settings_mod  # noqa: E402
import app.turn as t   # noqa: E402
from app.llm import LLMError, estimate_tokens, llm, provider_chain  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PASS = 0
FAIL = 0
CFG = config.config


def check(name: str, cond, extra: str = "") -> None:
    global PASS, FAIL
    ok = cond is True
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" · {extra}" if extra and not ok else ""))
    PASS, FAIL = PASS + ok, FAIL + (not ok)


TMP = Path(tempfile.mkdtemp(prefix="sf_usage_"))
CFG_KEYS = ("llm_provider", "hybrid_text_primary", "external_base_url", "external_model", "llm_model",
            "external_price_in", "external_price_out", "external_daily_limit",
            "image_provider", "hybrid_image_primary", "image_ext_base_url", "image_ext_model",
            "image_ext_price")
_SNAP = {k: getattr(CFG, k) for k in CFG_KEYS}
_SNAP.update(saves_dir=CFG.saves_dir, auto_npc_portraits=CFG.auto_npc_portraits)
CFG.saves_dir = TMP
CFG.auto_npc_portraits = False
CFG.llm_model = "local-model"   # имя локальной модели не зависит от настоящего config.json

# Настоящий config.json не трогаем: PUT /api/settings зовёт save_config. Патчим
# его во всех доменах, которые его зовут, — иначе в РЕАЛЬНЫЙ файл уезжают значения
# стенда (временный saves_dir, фейковый адрес внешней ветки; 24.12.2026 так и
# случилось, файла-резервной копии не было) — и вдобавок уводим сам CONFIG_PATH:
# неперехваченная запись должна попасть мимо. Вдогонку общий прогон сторожит файл
# (stack/run_tests.py, stack/test_config_guard.py).
settings_mod.save_config = engine_mod.save_config = lambda _cfg: None
_REAL_CONFIG_PATH = config.CONFIG_PATH
config.CONFIG_PATH = TMP / "config.json"
REAL_CONFIG = ROOT / "config.json"
_CONFIG_BEFORE = REAL_CONFIG.read_bytes() if REAL_CONFIG.exists() else None


def set_chain(mode="hybrid", primary="external", ext_ready=True, prices=(1.0, 1.0), limit=0.0):
    CFG.llm_provider, CFG.hybrid_text_primary = mode, primary
    CFG.external_base_url = "https://api.example.com/v1" if ext_ready else ""
    CFG.external_model = "gpt-test" if ext_ready else ""
    CFG.external_price_in, CFG.external_price_out = prices
    CFG.external_daily_limit = limit


# ---------- фейковый транспорт ----------
def _sse(*events: str) -> bytes:
    return "".join(f"data: {e}\n\n" for e in events).encode()


def _fake(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://fake/v1")


def _chunk(text: str) -> str:
    return json.dumps({"choices": [{"delta": {"content": text}}]})


BODIES: list[dict] = []   # перехваченные тела запросов внешней ветки


async def ext_stream_usage(request):
    """Как OpenAI: токены, затем финальный чанк с usage (choices пустой)."""
    BODIES.append(json.loads(request.content))
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(
        _chunk("ответ"), json.dumps({"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 7}}),
        "[DONE]"))


async def ext_stream_no_usage(request):
    """Сервер без usage в стриме (не все шлюзы присылают) — расход оценим по знакам."""
    BODIES.append(json.loads(request.content))
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=_sse(_chunk("ответ"), "[DONE]"))


async def ext_stream_picky(request):
    """Отвергает stream_options (400), остальное принимает; usage не присылает."""
    body = json.loads(request.content)
    BODIES.append(body)
    if "stream_options" in body:
        return httpx.Response(400, text='{"error": {"message": "Unrecognized request argument: stream_options"}}')
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(_chunk("ответ"), "[DONE]"))


async def ext_stream_400_other(request):
    """Любой запрос отвергает 400, называя другое поле (так ругаются на thinking)."""
    BODIES.append(json.loads(request.content))
    return httpx.Response(400, text='{"error": {"message": "Unrecognized request argument: thinking"}}')


def _sse_reasoning() -> bytes:
    return _sse(json.dumps({"choices": [{"delta": {"reasoning_content": "дум"}}]}), "[DONE]")


async def ext_stream_double_picky(request):
    """Ни stream_options, ни thinking не понимает — каждую неизвестность называет в 400."""
    body = json.loads(request.content)
    BODIES.append(body)
    if "stream_options" in body:
        return httpx.Response(400, text='{"error": {"message": "Unrecognized request argument: stream_options"}}')
    if "thinking" in body:
        return httpx.Response(400, text='{"error": {"message": "Unrecognized request argument: thinking"}}')
    if body.get("reasoning"):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(_chunk("ответ"), "[DONE]"))
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse_reasoning())


async def ext_stream_break(request):
    """Токен, затем обрыв связи: промпт обработан, начало ответа оплачено — считаем оценкой."""
    BODIES.append(json.loads(request.content))

    async def gen():
        yield b"data: " + _chunk("начало ответа").encode() + b"\n\n"
        raise httpx.ReadError("peer closed")

    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=gen())


async def local_stream(request):
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=_sse(_chunk("локальный ответ"), "[DONE]"))


async def failing(request):
    return httpx.Response(500, text="server down")


def ext_json(payload):
    async def handler(request):
        BODIES.append(json.loads(request.content))
        return httpx.Response(200, json=payload)
    return handler


def local_json(payload):
    async def handler(request):
        return httpx.Response(200, json=payload)
    return handler


PROMPT = "привет, как дела?"
MSG = [{"role": "user", "content": PROMPT}]


def stream(**kw):
    async def run():
        out = []
        async for tok in llm.chat_stream(MSG, **kw):
            out.append(tok)
        return "".join(out)
    return asyncio.run(run())


def js():
    return asyncio.run(llm.chat_json([{"role": "user", "content": "hi"}]))


@contextmanager
def legs(ext, loc):
    saved = (llm._local_session, llm._external_session, llm._reasoning_off, llm._usage_opt_off)
    llm._external_session, llm._local_session, llm._reasoning_off = (lambda: _fake(ext)), (lambda: _fake(loc)), None
    BODIES.clear()
    try:
        yield
    finally:
        (llm._local_session, llm._external_session, llm._reasoning_off, llm._usage_opt_off) = saved


def fresh() -> None:
    """Чистый лист: счётчик в памяти и файл расхода (reset только перечитывает файл)."""
    usage.reset()
    Path(CFG.saves_dir, "usage.json").unlink(missing_ok=True)
    usage.reset()


def _streamed(fails: bool = False):
    """Прогнать стрим, который должен упасть; вернуть текст ошибки."""
    try:
        stream()
        return ""
    except LLMError as exc:
        return str(exc) if fails else f"не упал: {exc!r}"


# ---------- расход из ответов ----------
def t_text_usage_exact():
    fresh()
    set_chain()
    with legs(ext_stream_usage, local_stream):
        out = stream()
    day = usage.today()
    check("стрим: usage из финального чанка записан точно",
          out == "ответ" and day["text"] == {"in": 120, "out": 7} and day["image"] == {"n": 0}, str(day))
    check("стрим: стоимость по ценам из настроек (за 1 млн токенов)",
          abs(usage.cost() - (120 + 7) / 1e6) < 1e-12, str(usage.cost()))
    check("стрим: у внешней ветки запрошен stream_options.include_usage",
          BODIES[0].get("stream_options") == {"include_usage": True}, str(BODIES[0].get("stream_options")))


def t_text_usage_estimated():
    fresh()
    set_chain()
    with legs(ext_stream_no_usage, local_stream):
        stream()
    day = usage.today()
    check("стрим без usage: расход оценён по знакам (промпт + ответ)",
          day["text"] == {"in": estimate_tokens(PROMPT), "out": estimate_tokens("ответ")}, str(day))
    with legs(ext_stream_break, local_stream):
        raised = _streamed(fails=True)
    day = usage.today()
    check("обрыв посреди ответа: промпт и написанное до обрыва тоже стоят денег — посчитаны оценкой",
          "посреди генерации" in raised
          and day["text"]["out"] == estimate_tokens("ответ") + estimate_tokens("начало ответа")
          and day["text"]["in"] == 2 * estimate_tokens(PROMPT), f"{raised} {day}")


def t_local_not_counted():
    fresh()
    set_chain("local")
    with legs(ext_stream_no_usage, local_stream):
        out = stream()
    with legs(ext_json({"choices": [{"message": {"content": "{\"ok\": 9}"}}]}),
              local_json({"choices": [{"message": {"content": "{\"ok\": 1}"}}]})):
        res = js()
    check("локальная ветка бесплатна: расход не растёт, внешнюю не дёргают, stream_options не нужен",
          out == "локальный ответ" and res == {"ok": 1} and usage.today()["text"] == {"in": 0, "out": 0}
          and BODIES == [], str(usage.today()))


def t_json_usage():
    fresh()
    set_chain()
    with legs(ext_json({"choices": [{"message": {"content": "{\"ok\": 1}"}}],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 10}}), local_stream):
        res = js()
    check("JSON: usage из тела ответа записан точно",
          res == {"ok": 1} and usage.today()["text"] == {"in": 50, "out": 10}, str(usage.today()))
    fresh()
    with legs(ext_json({"choices": [{"message": {"content": "{\"ok\": 2}"}}]}), local_stream):
        js()
    check("JSON без usage: расход оценён по знакам",
          usage.today()["text"] == {"in": estimate_tokens("hi"), "out": estimate_tokens("{\"ok\": 2}")},
          str(usage.today()))


def t_picky_server():
    """Сервер, отвергающий stream_options, не должен терять внешнюю ветку: повтор без поля."""
    fresh()
    set_chain()
    llm._external = None
    llm._external_session()                      # настоящая сессия со старым адресом
    with legs(ext_stream_picky, local_stream):
        out = stream()
        first_round = list(BODIES)
        BODIES.clear()
        out2 = stream()
        second_round = list(BODIES)
    check("строгий сервер: 400 на stream_options — повтор без него, ответ получен",
          out == "ответ" and out2 == "ответ", f"{out!r} {out2!r}")
    check("строгий сервер: первый вызов — два запроса, сначала с полем, затем без",
          len(first_round) == 2 and "stream_options" in first_round[0] and "stream_options" not in first_round[1],
          str([sorted(b) for b in first_round]))
    check("строгий сервер: поле больше не шлём (запомнено до смены адреса)",
          len(second_round) == 1 and "stream_options" not in second_round[0], str(second_round))
    # смена адреса сбрасывает память — как подобранный параметр рассуждений
    CFG.external_base_url = "https://other.example.com/v1"
    try:
        llm._external_session()                  # адрес сменился: сессия пересоздана, память чиста
    finally:
        CFG.external_base_url = "https://api.example.com/v1"
        llm._external = None
    with legs(ext_stream_picky, local_stream):
        out = stream()
    check("строгий сервер: после смены адреса поле пробуется заново — и снова без потери ответа",
          out == "ответ" and len(BODIES) == 2 and "stream_options" in BODIES[0], str(len(BODIES)))
    # 400 приходит и на параметр рассуждений: убирать stream_options можно только когда
    # сервер назвал именно его, иначе повтор без поля сбивает лестницу рассуждений
    # (её счётчик попыток проверяет test_providers)
    with legs(ext_stream_400_other, local_stream):
        out = stream()
        check("чужой 400: без повтора — сразу запасная ветка, поле осталось в запросе",
              out == "локальный ответ" and len(BODIES) == 1
              and BODIES[0].get("stream_options") == {"include_usage": True}, str(len(BODIES)))
        out = stream()
        check("чужой 400: память о поле не тронута — следующий запрос снова с stream_options",
              out == "локальный ответ" and len(BODIES) == 2
              and BODIES[1].get("stream_options") == {"include_usage": True}, str(BODIES[1].get("stream_options")))
    with legs(ext_stream_double_picky, local_stream):
        out = stream()
        first_round = [( "stream_options" in b, "thinking" in b, bool(b.get("reasoning"))) for b in BODIES]
        BODIES.clear()
        out2 = stream()
    check("две неизвестности сразу: поле убрано, рассуждения выключены — ответ получен за четыре попытки",
          out == "ответ" and first_round == [(True, False, False), (False, False, False),
                                             (False, True, False), (False, False, True)], str(first_round))
    check("две неизвестности сразу: следующий запрос — один, сразу с подобранным параметром и без поля",
          out2 == "ответ" and len(BODIES) == 1 and "stream_options" not in BODIES[0]
          and BODIES[0].get("reasoning") == {"enabled": False}, str(BODIES))


# ---------- потолок ----------
def t_cap():
    fresh()
    set_chain(limit=0.0002)
    check("потолок: лимит не исчерпан — внешняя ветка в цепочке", provider_chain("text") == ["external", "local"])
    with legs(ext_stream_usage, local_stream):
        stream()                                   # 0.000127 из 0.0002
        check("потолок: после первого запроса лимит ещё не исчерпан", usage.capped() is False)
        report: dict = {}
        out = stream(report=report)                # 0.000254 >= 0.0002 — теперь исчерпан
        check("потолок: исчерпан внутри вызова — этот вызов ещё ответила внешняя",
              out == "ответ" and report.get("provider") == "external", f"{out!r} {report}")
        check("потолок: исчерпан — расход не ниже лимита", usage.capped() is True and usage.cost() >= 0.0002,
              str(usage.cost()))
        report = {}
        out = stream(report=report)
        check("потолок: следующий вызов идёт локальной ветке, в отчёте флаг capped",
              out == "локальный ответ" and report.get("provider") == "local" and report.get("capped") is True
              and len(BODIES) == 2, str(report))
    with legs(ext_stream_usage, failing):
        raised = _streamed(fails=True)
    check("потолок: локальная не ответила (в чистом режиме «внешний API» она выгружена) — ошибка объясняет про лимит",
          "дневной лимит внешнего API исчерпан" in raised and "до завтра" in raised and BODIES == [], raised[:200])
    for mode in ("external", "hybrid"):
        set_chain(mode, limit=0.0002)
        check(f"потолок: режим {mode} — цепочка без внешней ноги, у текста и у картинок",
              provider_chain("text") == ["local"] and provider_chain("image") == ["local"], str(provider_chain("text")))
    with legs(ext_json({"choices": [{"message": {"content": "{\"ok\": 9}"}}]}),
              local_json({"choices": [{"message": {"content": "{\"ok\": 1}"}}]})):
        res = js()
    check("потолок: JSON-вызов тоже уходит локальной ветке", res == {"ok": 1} and BODIES == [], str(res))
    notice = usage.cap_notice()
    check("потолок: уведомление объясняет, что произошло и что дальше",
          "лимит" in notice and "локальн" in notice and "завтра" in notice, notice)
    check("потолок: уведомление один раз за день", usage.cap_notice() == "")
    set_chain(limit=0.0)
    check("потолок: лимит 0 — его нет, внешняя ветка возвращается",
          usage.capped() is False and provider_chain("text") == ["external", "local"])
    set_chain(prices=(0.0, 0.0), limit=0.0002)
    check("потолок: без цен расход не считается в деньгах — лимит по деньгам не срабатывает",
          usage.capped() is False, "цены не заданы: стоимость 0")


def t_cap_flag_only_when_relevant():
    """Флаг capped — только когда внешняя нога вырезана именно потолком."""
    fresh()
    set_chain(limit=0.0002)
    usage.add_text(10_000, 0)
    set_chain("local", limit=0.0002)
    with legs(ext_stream_usage, local_stream):
        report: dict = {}
        stream(report=report)
    check("потолок: в локальном режиме флага нет — внешняя ветка и не нужна", "capped" not in report, str(report))
    set_chain("external", ext_ready=False, limit=0.0002)
    with legs(ext_stream_usage, local_stream):
        report = {}
        stream(report=report)
    check("потолок: внешняя нога не настроена — флага нет", "capped" not in report, str(report))


def t_new_day_and_file():
    fresh()
    set_chain(limit=0.0002)
    real_today = usage_mod._today
    yesterday = "2000-01-01"
    try:
        usage_mod._today = lambda: yesterday
        usage.add_text(5000, 5000)                 # 0.01 — далеко за лимитом
        check("новый день: вчера потратили много — в тот день лимит был исчерпан", usage.capped() is True)
        usage.cap_notice()
        usage_mod._today = real_today
        check("новый день: счёт начинается заново — вчерашний расход не мешает",
              usage.capped() is False and usage.today()["text"] == {"in": 0, "out": 0}, str(usage.today()))
        path = Path(CFG.saves_dir) / "usage.json"
        check("файл: расход лежит в saves/usage.json рядом с партиями", path.is_file())
        usage.add_text(11, 3)                       # 0.000014
        CFG.external_daily_limit = 0.00001
        check("новый день: исчерпав лимит снова, игрок получает уведомление ещё раз (за вчера оно уже было)",
              usage.capped() is True and usage.cap_notice() != "", str(usage.cost()))
        CFG.external_daily_limit = 0.0002
        saved = usage.today()["text"]
        usage.reset()                              # «перезапуск сервера»: память пустая, файл на месте
        check("файл: после перезапуска счёт читается с диска", usage.today()["text"] == saved, str(usage.today()))
        data = json.loads(path.read_text(encoding="utf-8"))
        check("файл: дни разложены по датам, вчерашний остаётся в истории",
            yesterday in data.get("days", {}) and real_today() in data.get("days", {}), str(sorted(data.get("days", {}))))
    finally:
        usage_mod._today = real_today


def t_snapshot_and_settings():
    fresh()
    set_chain(prices=(2.0, 8.0), limit=10.0)
    CFG.image_ext_price = 0.0
    usage.add_text(1_000_000, 250_000)
    usage.add_image(2)
    snap = usage.snapshot()
    cost = 2.0 * 1 + 8.0 * 0.25
    check("снимок: расход за день, цена и лимит в одном ответе",
          snap.get("text") == {"in": 1_000_000, "out": 250_000} and snap.get("image") == {"n": 2}
          and abs(snap.get("cost", 0) - cost) < 1e-9 and snap.get("limit") == 10.0
          and snap.get("capped") is False and snap.get("date") == usage_mod._today(), str(snap))
    with TestClient(m.app) as tc:
        got = tc.get("/api/settings").json()
        r = tc.put("/api/settings", json={"external_price_in": 0.5, "external_price_out": 1.5,
                                          "image_ext_price": 0.04, "external_daily_limit": 3})
        after = tc.get("/api/settings").json()
        r2 = tc.put("/api/settings", json={"external_daily_limit": -5})
        after2 = tc.get("/api/settings").json()
    check("настройки: GET отдаёт цены, лимит и расход за день",
          got.get("external_price_in") == 2.0 and got.get("external_price_out") == 8.0
          and got.get("image_ext_price") == 0.0 and got.get("external_daily_limit") == 10.0
          and (got.get("usage") or {}).get("text") == snap["text"]
          and abs((got.get("usage") or {}).get("cost", -1) - cost) < 1e-9, str(got.get("usage")))
    check("настройки: PUT сохраняет цены и лимит",
          r.status_code == 200 and after.get("external_price_in") == 0.5 and after.get("external_price_out") == 1.5
          and after.get("image_ext_price") == 0.04 and after.get("external_daily_limit") == 3,
          f"{r.status_code} {after.get('external_price_in')}")
    check("настройки: отрицательный лимит обнуляется, прочие цены не трогаются",
          r2.status_code == 200 and after2.get("external_daily_limit") == 0 and after2.get("external_price_in") == 0.5,
          f"{r2.status_code} {after2.get('external_daily_limit')}")


async def ext_models_ok(request):
    """GET /models внешнего API — так проверяется ветка при применении режима."""
    return httpx.Response(200, json={"data": [{"id": "gpt-test"}]})


def t_apply_report():
    """Режим применён при исчерпанном лимите: цепочка без внешней ноги — отчёт
    говорит об этом прямо, иначе «смешанный» с одной локальной выглядит сбоем."""
    fresh()
    set_chain("local", limit=0.0001)
    usage.add_text(1000, 0)                       # 0.001 >= 0.0001 — лимит исчерпан
    key_env, had_key = CFG.api_key_env, os.environ.pop(CFG.api_key_env, None)   # ключ машины — не дело теста

    async def no_engine_sync():
        return None                               # движок пользовательский: тест его не перезагружает

    saved_sync = settings_mod._sync_engine_load
    settings_mod._sync_engine_load = no_engine_sync
    try:
        with legs(ext_models_ok, local_stream), TestClient(m.app) as tc:
            r = tc.put("/api/settings/llm", json={"provider": "hybrid", "hybrid_primary": "external",
                                                   "base_url": "https://api.example.com/v1",
                                                   "model": "gpt-test"}).json()
            r2 = tc.put("/api/settings/llm", json={"provider": "local"}).json()
    finally:
        settings_mod._sync_engine_load = saved_sync
        if had_key is not None:
            os.environ[key_env] = had_key
    check("применение режима: при исчерпанном лимите режим принят, флаг capped объясняет цепочку без внешней",
          r.get("applied") is True and r.get("provider") == "hybrid" and r.get("chain") == ["local"]
          and r.get("capped") is True, str(r))
    check("применение режима: внешняя ветка проверена, хоть в цепочку и не попала",
          (r.get("external") or {}).get("ok") is True, str(r.get("external")))
    check("применение режима: локальный режим — флага нет, внешняя ветка и не нужна",
          r2.get("applied") is True and r2.get("provider") == "local" and "capped" not in r2, str(r2))


EMPTY = {"hp_change": 0, "gold_change": 0, "xp_award": 0, "inventory_add": [], "inventory_remove": [],
         "quest_updates": [], "npc_updates": [], "scene_en": "", "locations": [], "items": []}


@contextmanager
def patched_json_calls():
    """Судья/итоги/спутник/выборы — фейки; стрим мастера остаётся настоящим
    (по фейковому транспорту) — так ход идёт через настоящий отчёт о вызове."""
    async def extract(narrative):
        return {**EMPTY}

    async def decide(history, action):
        return {"needs_check": False, "stat": "dex", "dc": 10, "reason": ""}

    async def comp(recent, companion_dict):
        return ""

    async def choices(*a, **kw):
        return []

    async def leak(*a, **kw):
        raise LLMError("настоящий вызов модели в тесте")

    saved = (m.llm.chat_json, t.decide_check, t.extract_state, t.companion_action, t.generate_choices,
             mp_mod.decide_check, mp_mod.extract_state)
    m.llm.chat_json, t.decide_check, t.extract_state = leak, decide, extract
    t.companion_action, t.generate_choices = comp, choices
    mp_mod.decide_check, mp_mod.extract_state = decide, extract
    try:
        yield
    finally:
        (m.llm.chat_json, t.decide_check, t.extract_state, t.companion_action, t.generate_choices,
         mp_mod.decide_check, mp_mod.extract_state) = saved


def sse(resp) -> list[tuple[str, dict]]:
    out, ev = [], "message"
    for line in resp.text.splitlines():
        if line.startswith("event: "):
            ev = line[7:].strip()
        elif line.startswith("data: "):
            out.append((ev, json.loads(line[6:])))
    return out


def _game() -> dict:
    g = storage.new_game("Потолок", "dark_fantasy", "", "classic", "normal")
    g["setting"] = {"name": "Мир", "description": ""}
    g["character"] = {"name": "Вея", "race": "чел", "class": "лучник", "appearance": "", "personality": "",
                      "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
                      "hp": 12, "max_hp": 15, "inventory": [], "abilities": [], "gold": 5,
                      "level": 1, "stat_points": 0}
    g["messages"] = [{"role": "assistant", "content": "Пролог: таверна на распутье.", "ts": "1"}]
    storage.save(g)
    return g


def t_turn_notice():
    fresh()
    set_chain(limit=0.0001)
    usage.add_text(1000, 0)                       # 0.001 >= 0.0001 — лимит исчерпан
    g = _game()
    gid = g["id"]
    with patched_json_calls(), legs(ext_stream_usage, local_stream):
        with TestClient(m.app) as tc:
            ev = sse(tc.post(f"/api/games/{gid}/turn", json={"action": "войти в таверну"}))
            ev2 = sse(tc.post(f"/api/games/{gid}/turn", json={"action": "осмотреться"}))
    notices = [d["text"] for e, d in ev if e == "notice"]
    notices2 = [d["text"] for e, d in ev2 if e == "notice"]
    check("ход: при исчерпанном лимите игрок один раз получает уведомление событием notice",
          len(notices) == 1 and "лимит" in notices[0] and "done" in [e for e, _ in ev], str([e for e, _ in ev]))
    check("ход: следующий ход — без повторного уведомления, ответила локальная ветка",
          notices2 == [] and storage.load(gid)["messages"][-1].get("provider") == "local", str(notices2))
    check("ход: внешняя ветка за оба хода не дёргалась", BODIES == [], str(len(BODIES)))


def t_images():
    fresh()
    set_chain()
    CFG.image_provider, CFG.hybrid_image_primary = "hybrid", "external"
    CFG.image_ext_base_url, CFG.image_ext_model, CFG.image_ext_price = "https://img.example.com/v1", "gpt-image-1", 0.04
    calls = {"local": 0, "external": 0}

    async def fake_local(gid, prompt, mode):
        calls["local"] += 1
        return {"file": "local.png", "origin": "local", "mode": mode}

    async def fake_external(gid, prompt, mode):
        calls["external"] += 1
        return {"file": "ext.png", "origin": "external", "mode": mode}

    saved = (images._gen_local, images._gen_external)
    images._gen_local, images._gen_external = fake_local, fake_external
    try:
        meta = asyncio.run(images._draw("abcdefabcdef", "a lantern", "scene"))
        check("картинки: внешняя картинка посчитана и оплачена по цене за штуку",
              meta["origin"] == "external" and usage.today()["image"] == {"n": 1}
              and abs(usage.cost() - 0.04) < 1e-12, str(usage.today()))
        CFG.external_daily_limit = 0.05
        check("картинки: одна картинка в лимит укладывается", usage.capped() is False)
        asyncio.run(images._draw("abcdefabcdef", "a lantern", "scene"))
        meta = asyncio.run(images._draw("abcdefabcdef", "a lantern", "scene"))
        check("картинки: потолок общий у текста и картинок — после двух картинок третья рисуется локально",
              usage.capped() is True and meta["origin"] == "local"
              and (calls["local"], calls["external"]) == (1, 2), str(calls))
    finally:
        images._gen_local, images._gen_external = saved


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        t_text_usage_exact()
        t_text_usage_estimated()
        t_local_not_counted()
        t_json_usage()
        t_picky_server()
        t_cap()
        t_cap_flag_only_when_relevant()
        t_new_day_and_file()
        t_snapshot_and_settings()
        t_apply_report()
        t_turn_notice()
        t_images()
    finally:
        for k, v in _SNAP.items():
            setattr(CFG, k, v)
        config.CONFIG_PATH = _REAL_CONFIG_PATH
        usage.reset()
        shutil.rmtree(TMP, ignore_errors=True)
        now = REAL_CONFIG.read_bytes() if REAL_CONFIG.exists() else None
        check("изоляция: настоящий config.json после набора — каким был до него", now == _CONFIG_BEFORE)
    print(f"\nРасходы и потолок: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
