# -*- coding: utf-8 -*-
"""Статистика веток: сколько раз ответила каждая ветка мастера и художника, сколько
было сбоев (из них отказов), среднее время ответа, сколько раз срабатывала запасная.

Считается в app/usage.py (ключ stats в saves/usage.json — общий с расходом, но
без обнуления в полночь: статистика копится до сброса). Время — самой ветки,
а не всей цепочки: сбойная внешняя не должна приписывать локальной своё ожидание.
Запуск: python stack/test_stats.py (движок и сеть не нужны)."""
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

from app import config, images  # noqa: E402
from app import usage as usage_mod  # noqa: E402
from app.usage import usage  # noqa: E402
import app.engine as engine_mod  # noqa: E402
import app.main as m  # noqa: E402
import app.settings as settings_mod  # noqa: E402
from app.llm import LLMError, llm  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PASS = 0
FAIL = 0
CFG = config.config


def check(name: str, cond, extra: str = "") -> None:
    global PASS, FAIL
    ok = cond is True
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" · {extra}" if extra and not ok else ""))
    PASS, FAIL = PASS + ok, FAIL + (not ok)


TMP = Path(tempfile.mkdtemp(prefix="skazitel_stats_"))
CFG_KEYS = ("llm_provider", "hybrid_text_primary", "external_base_url", "external_model", "llm_model",
            "image_provider", "hybrid_image_primary", "image_ext_base_url", "image_ext_model",
            "external_refusal_fallback", "saves_dir", "auto_npc_portraits")
_SNAP = {k: getattr(CFG, k) for k in CFG_KEYS}
CFG.saves_dir = TMP
CFG.auto_npc_portraits = False
CFG.llm_model = "local-model"   # имя локальной модели не зависит от настоящего config.json

# Настоящий config.json не трогаем (см. test_usage.py): патчим save_config в обоих
# доменах и уводим CONFIG_PATH; общий прогон сторожит файл (stack/run_tests.py).
settings_mod.save_config = engine_mod.save_config = lambda _cfg: None
_REAL_CONFIG_PATH = config.CONFIG_PATH
config.CONFIG_PATH = TMP / "config.json"
REAL_CONFIG = ROOT / "config.json"
_CONFIG_BEFORE = REAL_CONFIG.read_bytes() if REAL_CONFIG.exists() else None


def set_chain(mode="hybrid", primary="external"):
    CFG.llm_provider, CFG.hybrid_text_primary = mode, primary
    CFG.external_base_url = "https://api.example.com/v1"
    CFG.external_model = "gpt-test"
    CFG.external_refusal_fallback = False


def set_images(mode="hybrid", primary="external"):
    CFG.image_provider, CFG.hybrid_image_primary = mode, primary
    CFG.image_ext_base_url = "https://img.example.com/v1"
    CFG.image_ext_model = "gpt-image-1"


# ---------- фейковый транспорт ----------
def _sse(*events: str) -> bytes:
    return "".join(f"data: {e}\n\n" for e in events).encode()


def _chunk(text: str) -> str:
    return json.dumps({"choices": [{"delta": {"content": text}}]})


def _fake(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://fake/v1")


async def ext_ok(request):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(_chunk("внешний"), "[DONE]"))


async def ext_dead(request):
    return httpx.Response(500, text="server down")


def ext_slow_dead(delay):
    """Сначала думает delay секунд, потом падает: время ожидания — её, не запасной."""
    async def handler(request):
        await asyncio.sleep(delay)
        return httpx.Response(500, text="server down")
    return handler


async def ext_refusal(request):
    text = "I'm sorry, but I can't help with that request."
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=_sse(_chunk(text[:9]), _chunk(text[9:]), "[DONE]"))


def ext_break_after(text):
    async def handler(request):
        async def gen():
            yield b"data: " + _chunk(text).encode() + b"\n\n"
            raise httpx.ReadError("peer closed")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=gen())
    return handler


async def local_ok(request):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(_chunk("локальный"), "[DONE]"))


async def local_dead(request):
    return httpx.Response(500, text="server down")


def json_handler(payload):
    async def handler(request):
        return httpx.Response(200, json=payload)
    return handler


GOOD_JSON = {"choices": [{"message": {"content": "{\"ok\": 1}"}}]}
BAD_JSON = {"choices": [{"message": {"content": "I can't help with that."}}]}

MSG = [{"role": "user", "content": "привет"}]


def stream(report=None, **kw):
    """Прогнать стрим; отчёт не передан — вызов без него (так зовёт половина кода)."""
    out: list[str] = []
    if report is not None:
        kw["report"] = report

    async def run():
        async for tok in llm.chat_stream(MSG, **kw):
            out.append(tok)
    asyncio.run(run())
    return "".join(out), report


def js():
    return asyncio.run(llm.chat_json(MSG))


@contextmanager
def legs(ext, loc=local_ok, ext_json=None, loc_json=None):
    saved = (llm._local_session, llm._external_session, llm._reasoning_off, llm._usage_opt_off)
    llm._external_session = lambda: _fake(ext)
    llm._local_session = lambda: _fake(loc)
    llm._reasoning_off, llm._usage_opt_off = None, False
    try:
        yield
    finally:
        (llm._local_session, llm._external_session, llm._reasoning_off, llm._usage_opt_off) = saved


@contextmanager
def json_legs(ext, loc):
    saved = (llm._local_session, llm._external_session, llm._reasoning_off)
    llm._external_session, llm._local_session, llm._reasoning_off = (
        lambda: _fake(json_handler(ext)), lambda: _fake(json_handler(loc)), None)
    try:
        yield
    finally:
        (llm._local_session, llm._external_session, llm._reasoning_off) = saved


def fresh() -> None:
    """Чистый лист: счётчик в памяти и файл (reset только перечитывает файл)."""
    usage.reset()
    Path(CFG.saves_dir, "usage.json").unlink(missing_ok=True)
    usage.reset()


def leg(kind: str, prov: str) -> dict:
    return usage.stats_view()[kind][prov]


def secs(kind: str = "text") -> dict[str, float]:
    """Суммарное время ответов каждой ветки — числами: _stats() отдаёт живую ссылку,
    снимок «до» из неё не сделаешь (изменится вместе с «после»)."""
    return {prov: info["sec"] for prov, info in usage._stats()[kind].items()}


# ---------- мастер: стрим ----------
def t_stream():
    fresh()
    set_chain()
    report: dict = {}
    with legs(ext_ok):
        stream(report)
    v = usage.stats_view()
    check("стрим: ответила внешняя — один ответ внешней, запасных нет, среднее время посчитано",
          leg("text", "external") == {"ok": 1, "fail": 0, "refused": 0, "avg": v["text"]["external"]["avg"]}
          and v["text"]["external"]["ok"] == 1 and v["text"]["local"]["ok"] == 0 and v["fallbacks"] == {"text": 0, "image": 0},
          str(v))
    check("стрим: время ветки в отчёте — не дольше всего вызова",
          isinstance(report.get("leg_seconds"), (int, float)) and 0 <= report["leg_seconds"] <= report["seconds"] + 1e-6, str(report))
    with legs(ext_dead):
        out, _ = stream()
    check("стрим: внешняя упала, ответила локальная — сбой внешней, ответ локальной, запасная сработала",
          out == "локальный" and leg("text", "external")["fail"] == 1 and leg("text", "local")["ok"] == 1
          and usage.stats_view()["fallbacks"]["text"] == 1, str(usage.stats_view()))
    with legs(ext_dead, local_dead):
        try:
            stream()
            failed = False
        except LLMError:
            failed = True
    v = usage.stats_view()
    check("стрим: упали обе — по сбою каждой, ни одного ответа, ещё одна запасная не считается",
          failed and (v["text"]["external"]["fail"], v["text"]["local"]["fail"]) == (2, 1) and v["text"]["local"]["ok"] == 1
          and v["fallbacks"]["text"] == 1, str(v))
    with legs(ext_break_after("начало ")):
        try:
            stream()
            broke = False
        except LLMError:
            broke = True
    check("стрим: обрыв посреди ответа — сбой той ветки, что начала отвечать (ответом не считается)",
          broke and leg("text", "external")["fail"] == 3 and leg("text", "external")["ok"] == 1, str(usage.stats_view()))
    set_chain("hybrid", "local")                # локальная первая
    with legs(ext_ok, local_dead):
        out, _ = stream()
    check("стрим: локальная первая и упала — ответила внешняя, запасная сработала в обратную сторону",
          out == "внешний" and leg("text", "local")["fail"] == 2 and leg("text", "external")["ok"] == 2
          and usage.stats_view()["fallbacks"]["text"] == 2, str(usage.stats_view()))


def t_stream_details():
    fresh()
    set_chain()
    report: dict = {}
    with legs(ext_ok):
        stream(report)          # отчёт не передан вызывающим кодом — всё равно считается
    check("стрим: вызывающий код не передал отчёт — статистика всё равно ведётся", leg("text", "external")["ok"] == 1, str(usage.stats_view()))
    set_chain()
    CFG.external_refusal_fallback = True
    with legs(ext_refusal):
        out, _ = stream()
    v = leg("text", "external")
    check("отказ: сбой внешней с пометкой отказа, ответила запасная",
          out == "локальный" and v["fail"] == 1 and v["refused"] == 1 and leg("text", "local")["ok"] == 1
          and usage.stats_view()["fallbacks"]["text"] == 1, str(v))
    # скорость машины не при делах: берём прирост времени за этот вызов, а не «ровно ноль»
    # (на раннере CI успешный ответ внешней занял миллисекунду — и проверка падала);
    # ожидание заведомо дольше собственного времени локальной ветки и на медленном раннере
    slow = 0.3
    was = secs()
    with legs(ext_slow_dead(slow)):
        stream()
    st, now = usage._stats()["text"], secs()
    check("время: ожидание сбойной внешней не приписывается локальной — у той только своё время; сбойной — тоже",
          st["external"]["fail"] == 2 and now["local"] - was["local"] < slow
          and now["external"] == was["external"], f"было {was}, стало {now}")
    fresh()
    set_chain("local")
    with legs(ext_dead):
        stream()
    check("локальный режим: ответ локальной считается, внешняя не при делах",
          leg("text", "local")["ok"] == 1 and leg("text", "external") == {"ok": 0, "fail": 0, "refused": 0, "avg": 0.0}, str(usage.stats_view()))


# ---------- мастер: JSON ----------
def t_json():
    fresh()
    set_chain()
    with json_legs(GOOD_JSON, GOOD_JSON):
        js()
    check("JSON: ответ внешней сосчитан", leg("text", "external")["ok"] == 1, str(usage.stats_view()))
    with json_legs(BAD_JSON, GOOD_JSON):
        res = js()
    check("JSON: внешняя вернула не JSON — её сбой, ответ локальной, запасная",
          res == {"ok": 1} and leg("text", "external")["fail"] == 1 and leg("text", "local")["ok"] == 1
          and usage.stats_view()["fallbacks"]["text"] == 1, str(usage.stats_view()))
    with json_legs(BAD_JSON, {"choices": [{"message": {"content": "тоже не json"}}]}):
        try:
            js()
            failed = False
        except LLMError:
            failed = True
    check("JSON: обе ветки вернули не JSON — по сбою, без ответа",
          failed and leg("text", "external")["fail"] == 2 and leg("text", "local")["fail"] == 1 and leg("text", "local")["ok"] == 1,
          str(usage.stats_view()))


# ---------- художник ----------
@contextmanager
def painters(ext=None, loc=None):
    calls = {"local": 0, "external": 0}

    async def fake_local(gid, prompt, mode):
        calls["local"] += 1
        if loc == "dead":
            raise RuntimeError("движок споткнулся")
        return {"file": "local.png", "origin": "local", "mode": mode}

    async def fake_external(gid, prompt, mode):
        calls["external"] += 1
        if ext == "dead":
            raise RuntimeError("цензура")
        return {"file": "ext.png", "origin": "external", "mode": mode}

    saved = (images._gen_local, images._gen_external)
    images._gen_local, images._gen_external = fake_local, fake_external
    try:
        yield calls
    finally:
        images._gen_local, images._gen_external = saved


def t_images():
    fresh()
    set_images()
    with painters():
        meta = asyncio.run(images._draw("abcdefabcdef", "a lantern", "scene"))
    check("картинки: нарисовала внешняя — её ответ", meta["origin"] == "external" and leg("image", "external")["ok"] == 1
          and usage.stats_view()["fallbacks"]["image"] == 0, str(usage.stats_view()))
    with painters(ext="dead"):
        meta = asyncio.run(images._draw("abcdefabcdef", "a lantern", "scene"))
    check("картинки: внешняя отклонила, нарисовала локальная — сбой, ответ, запасная",
          meta["origin"] == "local" and leg("image", "external")["fail"] == 1 and leg("image", "local")["ok"] == 1
          and usage.stats_view()["fallbacks"]["image"] == 1, str(usage.stats_view()))
    with painters(ext="dead", loc="dead"):
        try:
            asyncio.run(images._draw("abcdefabcdef", "a lantern", "scene"))
            failed = False
        except images.ImageGenError:
            failed = True
    v = usage.stats_view()["image"]
    check("картинки: не нарисовал никто — по сбою каждой",
          failed and (v["external"]["fail"], v["local"]["fail"], v["local"]["ok"]) == (2, 1, 1), str(v))


# ---------- хранение ----------
def t_storage():
    fresh()
    set_chain()
    with legs(ext_dead):
        stream()
    path = Path(CFG.saves_dir) / "usage.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    check("файл: статистика лежит в saves/usage.json рядом с расходом, с датой начала счёта",
          isinstance(data.get("stats"), dict) and data["stats"]["since"] == usage_mod._today()
          and data["stats"]["text"]["external"]["fail"] == 1, str(data.get("stats")))
    usage.reset()                              # «перезапуск сервера»
    check("файл: после перезапуска статистика читается с диска", leg("text", "local")["ok"] == 1, str(usage.stats_view()))
    data["stats"] = {"since": 5, "text": "мусор", "image": {"local": None, "external": {"ok": "много", "fail": -3}},
                     "fallbacks": None}
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    usage.reset()
    try:
        v = usage.stats_view()
        ok_shape = v["since"] == usage_mod._today() and v["text"]["local"]["ok"] == 0 and v["image"]["external"]["fail"] == 0 \
            and v["fallbacks"] == {"text": 0, "image": 0}
    except Exception as exc:  # noqa: BLE001
        v, ok_shape = repr(exc), False
    check("битый файл: чушь в stats не роняет игру — счётчики начинаются с нуля", ok_shape, str(v))
    real_today = usage_mod._today
    try:
        usage_mod._today = lambda: "2000-01-01"
        with legs(ext_ok):
            stream()
        usage_mod._today = lambda: "2000-01-02"       # новый день
        with legs(ext_ok):
            stream()
    finally:
        usage_mod._today = real_today
    check("новый день: расход обнуляется в полночь, статистика — нет (копится до сброса)",
          leg("text", "external")["ok"] == 2, str(usage.stats_view()))


def t_api():
    fresh()
    set_chain()
    with legs(ext_dead):
        stream()
    usage.add_text(5, 5)                       # расход за день и статистика живут в одном файле
    with TestClient(m.app) as tc:
        got = tc.get("/api/settings").json().get("stats")
        r = tc.post("/api/settings/stats/reset")
        after = tc.get("/api/settings").json().get("stats")
    check("настройки: GET отдаёт статистику — по веткам мастера и художника, запасные и дата начала счёта",
          isinstance(got, dict) and set(got) == {"since", "text", "image", "fallbacks"}
          and set(got["text"]) == {"local", "external"} and set(got["image"]) == {"local", "external"}
          and got["fallbacks"] == {"text": 1, "image": 0} and got["text"]["external"]["fail"] == 1, str(got))
    check("сброс: эндпоинт обнуляет счётчики и начинает счёт заново",
          r.status_code == 200 and r.json().get("ok") is True
          and after["fallbacks"] == {"text": 0, "image": 0} and after["text"] == after["image"]
          and after["text"]["local"] == {"ok": 0, "fail": 0, "refused": 0, "avg": 0.0}
          and after["since"] == usage_mod._today(), f"{r.status_code} {r.text[:200]} {after}")
    check("сброс: расход за день в том же файле не задет", usage.today()["text"] == {"in": 5, "out": 5}, str(usage.today()))


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        t_stream()
        t_stream_details()
        t_json()
        t_images()
        t_storage()
        t_api()
    finally:
        for k, v in _SNAP.items():
            setattr(CFG, k, v)
        config.CONFIG_PATH = _REAL_CONFIG_PATH
        usage.reset()
        shutil.rmtree(TMP, ignore_errors=True)
        now = REAL_CONFIG.read_bytes() if REAL_CONFIG.exists() else None
        check("изоляция: настоящий config.json после набора — каким был до него", now == _CONFIG_BEFORE)
    print(f"\nСтатистика веток: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
