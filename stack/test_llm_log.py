# -*- coding: utf-8 -*-
"""Журнал запросов к модели: последний промпт и ответ каждой роли — чтобы настраивать
промпты не вслепую. Выключен по умолчанию (config.llm_log) и живёт только в памяти
процесса: на диск не пишется, после перезапуска пуст; выключение галочки очищает
журнал — текст партии не остаётся в памяти. Роль подписывается на каждом вызове
chat_stream / chat_json (role=...).
Запуск: python stack/test_llm_log.py (движок и сеть не нужны)."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)  # StaticFiles в app.main монтирует "app/static" относительно CWD
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from app import config, gm, storage  # noqa: E402
from app import llmlog  # noqa: E402 — модуль (пределы длины)
from app.llmlog import llm_log  # noqa: E402
import app.engine as engine_mod  # noqa: E402
import app.main as m  # noqa: E402
import app.settings as settings_mod  # noqa: E402
import app.turn as t   # noqa: E402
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


TMP = Path(tempfile.mkdtemp(prefix="skazitel_llmlog_"))
CFG_KEYS = ("llm_provider", "hybrid_text_primary", "external_base_url", "external_model", "llm_model",
            "llm_log", "saves_dir", "auto_npc_portraits")
_SNAP = {k: getattr(CFG, k) for k in CFG_KEYS}
CFG.saves_dir = TMP
CFG.auto_npc_portraits = False
CFG.llm_model = "local-model"   # имя локальной модели не зависит от настоящего config.json

# Настоящий config.json не трогаем (см. test_usage.py): PUT /api/settings/flags зовёт
# save_config — патчим его в обоих доменах и уводим CONFIG_PATH; общий прогон
# сторожит файл (stack/run_tests.py).
settings_mod.save_config = engine_mod.save_config = lambda _cfg: None
_REAL_CONFIG_PATH = config.CONFIG_PATH
config.CONFIG_PATH = TMP / "config.json"
REAL_CONFIG = ROOT / "config.json"
_CONFIG_BEFORE = REAL_CONFIG.read_bytes() if REAL_CONFIG.exists() else None


def set_chain(mode="hybrid", primary="external", flag=True):
    CFG.llm_provider, CFG.hybrid_text_primary = mode, primary
    CFG.external_base_url = "https://api.example.com/v1"
    CFG.external_model = "gpt-test"
    CFG.llm_log = flag
    llm_log.clear()


# ---------- фейковый транспорт ----------
def _sse(*events: str) -> bytes:
    return "".join(f"data: {e}\n\n" for e in events).encode()


def _chunk(text: str) -> str:
    return json.dumps({"choices": [{"delta": {"content": text}}]})


def _fake(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://fake/v1")


def stream_handler(*parts):
    async def handler(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=_sse(*[_chunk(p) for p in parts], "[DONE]"))
    return handler


def json_handler(payload):
    async def handler(request):
        return httpx.Response(200, json=payload)
    return handler


async def dead(request):
    return httpx.Response(500, text="server down")


def break_after(text):
    async def handler(request):
        async def gen():
            yield b"data: " + _chunk(text).encode() + b"\n\n"
            raise httpx.ReadError("peer closed")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=gen())
    return handler


@contextmanager
def legs(ext, loc=None, ext_json=None, loc_json=None):
    saved = (llm._local_session, llm._external_session, llm._reasoning_off, llm._usage_opt_off)
    llm._external_session = lambda: _fake(ext)
    llm._local_session = lambda: _fake(loc if loc is not None else dead)
    llm._reasoning_off, llm._usage_opt_off = None, False
    try:
        yield
    finally:
        (llm._local_session, llm._external_session, llm._reasoning_off, llm._usage_opt_off) = saved


@contextmanager
def json_legs(ext, loc=None):
    saved = (llm._local_session, llm._external_session, llm._reasoning_off)
    llm._external_session = lambda: _fake(json_handler(ext))
    llm._local_session = lambda: _fake(json_handler(loc if loc is not None else ext))
    llm._reasoning_off = None
    try:
        yield
    finally:
        (llm._local_session, llm._external_session, llm._reasoning_off) = saved


MSG = [{"role": "system", "content": "Ты — рассказчик."}, {"role": "user", "content": "иду в таверну"}]
GOOD = {"choices": [{"message": {"content": "{\"ok\": 1}"}}]}
BAD = {"choices": [{"message": {"content": "не json"}}]}
GENERIC = {"choices": [{"message": {"content": json.dumps({
    "items": ["меч", "щит"], "needs_check": True, "stat": "dex", "dc": 10, "reason": "осторожно",
    "choices": ["Открыть дверь", "Спросить трактирщика"], "hp_change": 0, "gold_change": 0, "xp_award": 0,
    "inventory_add": [], "inventory_remove": [], "quest_updates": [], "npc_updates": [], "scene_en": "",
    "locations": []}, ensure_ascii=False)}}]}


def stream(role, messages=MSG, **kw):
    out: list[str] = []

    async def run():
        async for tok in llm.chat_stream(messages, role=role, **kw):
            out.append(tok)
    try:
        asyncio.run(run())
        return "".join(out), ""
    except LLMError as exc:
        return "".join(out), str(exc)


def js(role, messages=MSG):
    try:
        res = asyncio.run(llm.chat_json(messages, role=role))
        return res, ""
    except LLMError as exc:
        return None, str(exc)


def roles() -> list[str]:
    return [e["role"] for e in llm_log.entries()]


# ---------- запись ----------
def t_off_by_default():
    set_chain(flag=False)
    with legs(stream_handler("внешний текст")):
        stream("narrator")
    with json_legs(GOOD):
        js("judge")
    check("выключен (по умолчанию): вызовы проходят, журнал пуст", llm_log.entries() == [] and llm_log.get(1) is None)
    set_chain()
    CFG.llm_log = False
    with legs(stream_handler("внешний текст")):
        stream("narrator")
    check("галочку сняли — новые вызовы не записываются", llm_log.entries() == [])


def t_record():
    set_chain()
    with legs(stream_handler("Таверна ", "встречает тебя.")):
        text, _ = stream("narrator")
    entries = llm_log.entries()
    e = entries[0] if entries else {}
    full = llm_log.get(e.get("id"))
    check("стрим записан: роль, промпт, весь ответ, кто ответил и сколько думал",
          text == "Таверна встречает тебя." and len(entries) == 1 and e.get("role") == "narrator"
          and e.get("title") == "Мастер: рассказчик" and full["messages"] == MSG
          and full["answer"] == "Таверна встречает тебя." and e.get("provider") == "external"
          and e.get("model") == "gpt-test" and e.get("ok") is True and e.get("error") == ""
          and isinstance(e.get("seconds"), (int, float)) and e.get("calls") == 1 and e.get("fail") == 0
          and e.get("truncated") is False, f"{e} {full}")
    check("список лёгкий: без текста промпта и ответа — они забираются по id",
          "messages" not in e and "answer" not in e and isinstance(full, dict) and full.get("id") == e.get("id"), str(list(e)))
    with json_legs(GOOD):
        res, _ = js("judge", messages=[{"role": "user", "content": "судья"}])
    entries = llm_log.entries()
    e = entries[1] if len(entries) > 1 else {}
    check("JSON-вызов записан: роль судьи, ответ — тем JSON, что вернул вызов",
          res == {"ok": 1} and e.get("role") == "judge" and e.get("title") and llm_log.get(e.get("id"))["answer"] == '{"ok": 1}',
          f"{e}")
    check("JSON-вызов: кто ответил и какой моделью — как у стрима (в живом журнале модель была пуста)",
          e.get("provider") == "external" and e.get("model") == "gpt-test", f"{e}")
    with json_legs(BAD, GOOD):        # внешняя вернула не JSON — ответила локальная
        res, _ = js("judge", messages=[{"role": "user", "content": "судья"}])
    e = llm_log.entries()[1] if len(llm_log.entries()) > 1 else {}
    check("JSON-вызов: ответила запасная — в журнале локальная ветка и имя её модели",
          res == {"ok": 1} and e.get("provider") == "local"
          and isinstance(e.get("model"), str) and bool(e.get("model")), f"{e}")
    check("порядок — по каталогу ролей: рассказчик раньше судьи", roles() == ["narrator", "judge"], str(roles()))


def t_latest_and_counters():
    set_chain()
    with legs(stream_handler("первый")):
        stream("narrator")
    with legs(stream_handler("второй")):
        stream("narrator")
        stream("state", messages=[{"role": "system", "content": "состояние"}])
    entries = llm_log.entries()
    check("по роли хранится последний вызов: два рассказа — одна запись, ответ второго",
          [e["role"] for e in entries] == ["narrator", "state"] and llm_log.get(entries[0]["id"])["answer"] == "второй"
          and entries[0]["calls"] == 2, str([(e["role"], e["calls"]) for e in entries]))
    set_chain()
    for _ in range(60):                      # журнал не растёт: сколько ни зови — по записи на роль
        with legs(stream_handler("x")):
            stream("narrator")
    check("память ограничена: 60 вызовов — по-прежнему одна запись с счётчиком вызовов",
          len(llm_log.entries()) == 1 and llm_log.entries()[0]["calls"] == 60, str(llm_log.entries()))


def t_failures():
    set_chain()
    with legs(dead):
        text, err = stream("narrator")
    e = llm_log.entries()[0]
    check("все ветки упали: запись о сбое — с текстом ошибки, промпт на месте",
          e["ok"] is False and "ни один провайдер" in e["error"] and e["fail"] == 1
          and llm_log.get(e["id"])["messages"] == MSG, str(e))
    with legs(break_after("начало ")):
        stream("narrator")
    e = llm_log.entries()[0]
    full = llm_log.get(e["id"])
    check("обрыв посреди ответа: написанное до обрыва сохранено, вызов отмечен сбоем",
          e["ok"] is False and "обрыв" in e["error"] and full["answer"] == "начало " and e["fail"] == 2 and e["calls"] == 2, f"{e} {full['answer']!r}")
    with json_legs(BAD):
        _, err = js("judge", messages=[{"role": "user", "content": "судья"}])
    e = llm_log.entries()[1]
    check("JSON не разобрался: сбой записан по роли, ответ пустой",
          err != "" and e["role"] == "judge" and e["ok"] is False and llm_log.get(e["id"])["answer"] == "", str(e))


def t_truncation():
    set_chain()
    long_prompt = "а" * (llmlog.KEEP_PROMPT + 500)
    with legs(stream_handler("б" * (llmlog.KEEP_ANSWER + 300))):
        stream("narrator", messages=[{"role": "system", "content": long_prompt}])
    e = llm_log.entries()[0]
    full = llm_log.get(e["id"])
    check("длинный промпт и ответ обрезаны до предела, пометка truncation стоит",
          len(full["messages"][0]["content"]) == llmlog.KEEP_PROMPT and len(full["answer"]) == llmlog.KEEP_ANSWER
          and e["truncated"] is True, f"{len(full['messages'][0]['content'])} {len(full['answer'])} {e['truncated']}")


# ---------- роли на местах вызовов ----------
def t_roles_of_gm():
    set_chain()
    with json_legs(GENERIC):
        asyncio.run(gm.decide_check(MSG, "осмотреться"))
        asyncio.run(gm.extract_state("Ты входишь. HP не меняется."))
        asyncio.run(gm.generate_choices("Ты входишь."))
        asyncio.run(gm.companion_action("Ты входишь.", {"name": "Лис", "personality": "хитрый"}))
        asyncio.run(gm.generate_loot("dark_fantasy", "сундук"))
        asyncio.run(gm.chapter_title("Ты входишь в таверну."))
        asyncio.run(gm._russify(["iron sword", "leather cap"]))
    tokens = []

    def capturing_stream(*parts):
        async def handler(request):
            if "a lantern" in request.content.decode("utf-8"):   # вызов переводчика картинки
                tokens.append(json.loads(request.content).get("max_tokens"))
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=_sse(*[_chunk(p) for p in parts], "[DONE]"))
        return handler

    with legs(capturing_stream("текст")):
        asyncio.run(gm.summarize_chunk("", "долгий кусок истории", ""))
        asyncio.run(gm.translate_scene("a lantern on the table"))
    got = set(roles())
    want = {"judge", "state", "choices", "companion", "loot", "chapter_title", "russify", "chronicle", "translator"}
    check("роли gm.py: судья, состояние, выборы, спутник, находки, глава, русификация, летопись, переводчик — каждая на своём месте",
          got == want, f"нет {sorted(want - got)}, лишние {sorted(got - want)}")
    # запас переводчику картинки: модель с рассуждениями (<think>) на 80 токенах падала
    # в 7 случаях из 8 (живой замер 24.12.2026), на 400 — отвечала всегда
    check("переводчик картинки: запас токенов не меньше 400 — иначе думающая модель тратит его на рассуждения",
          tokens == [getattr(gm, "TRANSLATE_TOKENS", None)] and getattr(gm, "TRANSLATE_TOKENS", 0) >= 400, str(tokens))
    titles = {e["role"]: e["title"] for e in llm_log.entries()}
    check("подписи ролей — из каталога промптов; у служебных свои",
          bool(titles["judge"]) and titles["russify"] == "Русификация названий"
          and bool(titles["translator"]), str(titles))


EMPTY = {"hp_change": 0, "gold_change": 0, "xp_award": 0, "inventory_add": [], "inventory_remove": [],
         "quest_updates": [], "npc_updates": [], "scene_en": "", "locations": [], "items": []}


@contextmanager
def patched_json_calls():
    """Судья/итоги/спутник/выборы — фейки; стрим мастера настоящий (по фейковому транспорту)."""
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

    saved = (m.llm.chat_json, t.decide_check, t.extract_state, t.companion_action, t.generate_choices)
    m.llm.chat_json, t.decide_check, t.extract_state = leak, decide, extract
    t.companion_action, t.generate_choices = comp, choices
    try:
        yield
    finally:
        (m.llm.chat_json, t.decide_check, t.extract_state, t.companion_action, t.generate_choices) = saved


def _game() -> dict:
    g = storage.new_game("Журнал", "dark_fantasy", "", "classic", "normal")
    g["setting"] = {"name": "Мир", "description": ""}
    g["character"] = {"name": "Вея", "race": "чел", "class": "лучник", "appearance": "", "personality": "",
                      "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
                      "hp": 12, "max_hp": 15, "inventory": [], "abilities": [], "gold": 5,
                      "level": 1, "stat_points": 0}
    g["messages"] = [{"role": "assistant", "content": "Пролог: таверна на распутье.", "ts": "1"}]
    storage.save(g)
    return g


def t_turn_and_diag():
    set_chain()
    gid = _game()["id"]
    with patched_json_calls(), legs(stream_handler("Ты входишь. ")):
        with TestClient(m.app) as tc:
            tc.post(f"/api/games/{gid}/turn", json={"action": "войти в таверну"})
            r = tc.post("/api/diag/llm")
    got = roles()
    check("ход и диагностика: рассказ раунда и пробный запрос подписаны своими ролями",
          "narrator" in got and "diag" in got and r.json().get("ok") is True, str(got))
    e = next(x for x in llm_log.entries() if x["role"] == "narrator")
    check("рассказ: в записи — системный промпт рассказчика и действие игрока",
          llm_log.get(e["id"])["messages"][-1]["content"].find("войти в таверну") >= 0, "")


def t_every_call_has_role():
    missing = []
    for path in sorted((ROOT / "app").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"llm\.(chat_stream|chat_json)\(", text):
            # текст вызова — до парной закрывающей скобки (вызовы многострочные)
            end, depth = match.end(), 1
            while end < len(text) and depth:
                depth += {"(": 1, ")": -1}.get(text[end], 0)
                end += 1
            call = text[match.end():end - 1]
            if 'role="' not in call:
                line = text.count("\n", 0, match.start()) + 1
                missing.append(f"{path.name}:{line}")
    check("каждый вызов модели в приложении подписан ролью", missing == [], ", ".join(missing))


def t_api():
    set_chain()
    with legs(stream_handler("ответ")):
        stream("narrator")
    with TestClient(m.app) as tc:
        got = tc.get("/api/llm/log").json()
        eid = got["entries"][0]["id"]
        one = tc.get(f"/api/llm/log/{eid}")
        gone = tc.get("/api/llm/log/99999")
        off = tc.put("/api/settings/flags", json={"llm_log": False}).json()
        after_off = tc.get("/api/llm/log").json()
        tc.put("/api/settings/flags", json={"llm_log": True})
        cleared = tc.request("DELETE", "/api/llm/log")
        empty = tc.get("/api/llm/log").json()
    check("API: список — с флагом и записями без текста",
          got.get("on") is True and [e["role"] for e in got["entries"]] == ["narrator"] and "messages" not in got["entries"][0], str(got)[:300])
    check("API: запись целиком — с промптом и ответом; неизвестный id — 404",
          one.status_code == 200 and one.json()["messages"] == MSG and one.json()["answer"] == "ответ"
          and gone.status_code == 404, f"{one.status_code} {gone.status_code}")
    check("галочку сняли — журнал очищен, чтобы текст партии не оставался в памяти",
          off.get("llm_log") is False and after_off.get("on") is False and after_off["entries"] == [], str(after_off))
    check("API: очистка журнала", cleared.status_code == 200 and cleared.json().get("ok") is True and empty["entries"] == [],
          f"{cleared.status_code} {cleared.text[:120]}")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        t_off_by_default()
        t_record()
        t_latest_and_counters()
        t_failures()
        t_truncation()
        t_roles_of_gm()
        t_turn_and_diag()
        t_every_call_has_role()
        t_api()
    finally:
        for k, v in _SNAP.items():
            setattr(CFG, k, v)
        config.CONFIG_PATH = _REAL_CONFIG_PATH
        llm_log.clear()
        shutil.rmtree(TMP, ignore_errors=True)
        now = REAL_CONFIG.read_bytes() if REAL_CONFIG.exists() else None
        check("изоляция: настоящий config.json после набора — каким был до него", now == _CONFIG_BEFORE)
    print(f"\nЖурнал запросов: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
