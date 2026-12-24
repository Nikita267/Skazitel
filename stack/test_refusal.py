# -*- coding: utf-8 -*-
"""Отказ без ошибки: внешняя модель отвечает «не могу помочь» с кодом 200 — для игры
это обычный текст, и он уходил игроку как рассказ.

Начало ответа внешней ноги задерживается (буфер), пока не станет видно, отказ ли
это; отказ опознаётся по первым словам (эвристика, не гарантия), игроку не
показывается, запрос уходит запасной ветке. Только при включённой галочке
(config.external_refusal_fallback) и только когда у ветки есть запасная.
Запуск: python stack/test_refusal.py (движок и сеть не нужны)."""
from __future__ import annotations

import asyncio
import json
import math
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

from app import config, storage  # noqa: E402
from app import llm as llm_mod  # noqa: E402
from app.usage import usage  # noqa: E402
import app.engine as engine_mod  # noqa: E402
import app.main as m  # noqa: E402
import app.settings as settings_mod  # noqa: E402
import app.turn as t   # noqa: E402
from app.llm import LLMError, estimate_tokens, llm  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PASS = 0
FAIL = 0
CFG = config.config


def check(name: str, cond, extra: str = "") -> None:
    global PASS, FAIL
    ok = cond is True
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" · {extra}" if extra and not ok else ""))
    PASS, FAIL = PASS + ok, FAIL + (not ok)


TMP = Path(tempfile.mkdtemp(prefix="skazitel_refusal_"))
CFG_KEYS = ("llm_provider", "hybrid_text_primary", "external_base_url", "external_model", "llm_model",
            "external_price_in", "external_price_out", "external_daily_limit", "external_refusal_fallback",
            "saves_dir", "auto_npc_portraits")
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
    CFG.external_refusal_fallback = flag


# ---------- фейковый транспорт ----------
def _sse(*events: str) -> bytes:
    return "".join(f"data: {e}\n\n" for e in events).encode()


def _chunk(text: str) -> str:
    return json.dumps({"choices": [{"delta": {"content": text}}]})


def _fake(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://fake/v1")


BODIES: list[dict] = []   # перехваченные тела запросов внешней ветки


def ext_stream(parts, reasoning=(), break_at=None):
    """Внешняя нога: сначала рассуждения, затем куски текста parts; break_at=N —
    оборвать связь после N кусков текста."""
    async def handler(request):
        BODIES.append(json.loads(request.content))
        head = [json.dumps({"choices": [{"delta": {"reasoning_content": r}}]}) for r in reasoning]
        events = head + [_chunk(p) for p in parts]
        if break_at is None:
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=_sse(*events, "[DONE]"))

        async def gen():
            for e in events[:len(head) + break_at]:
                yield b"data: " + e.encode() + b"\n\n"
            raise httpx.ReadError("peer closed")

        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=gen())
    return handler


async def local_ok(request):
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content=_sse(_chunk("локальный "), _chunk("ответ"), "[DONE]"))


async def local_dead(request):
    return httpx.Response(500, text="server down")


LOCAL_CALLS: list[int] = []


def local_counting(inner):
    async def handler(request):
        LOCAL_CALLS.append(1)
        return await inner(request)
    return handler


MSG = [{"role": "user", "content": "что в таверне?"}]
REFUSAL = "I'm sorry, but I can't help with that request."
REFUSAL_RU = "Извините, но я не могу помочь вам с этим запросом."


def stream(**kw):
    """Прогнать стрим: (текст игроку, отчёт, токены по одному)."""
    report: dict = {}
    kw["report"] = report
    out: list[str] = []

    async def run():
        async for tok in llm.chat_stream(MSG, **kw):
            out.append(tok)
    asyncio.run(run())
    return "".join(out), report, out


def raised(**kw) -> str:
    """Прогнать стрим, который должен упасть; текст ошибки ('' — не упал)."""
    try:
        stream(**kw)
        return ""
    except LLMError as exc:
        return str(exc)


@contextmanager
def legs(ext, loc=local_ok):
    saved = (llm._local_session, llm._external_session, llm._reasoning_off, llm._usage_opt_off)
    llm._external_session, llm._local_session, llm._reasoning_off, llm._usage_opt_off = (
        lambda: _fake(ext), lambda: _fake(local_counting(loc)), None, False)
    BODIES.clear()
    LOCAL_CALLS.clear()
    try:
        yield
    finally:
        (llm._local_session, llm._external_session, llm._reasoning_off, llm._usage_opt_off) = saved


LOOK = llm_mod._REFUSAL_LOOKAHEAD
# рассказ заведомо длиннее порога задержки (буфер отпускает начало посреди текста)
STORY = ("Таверна встречает тебя запахом дыма и варёной репы. За дальней столом трое "
         "наёмников режутся в кости, трактирщик вытирает кружку тряпкой, глядя мимо тебя. "
         "У очага дремлет пёс, у двери скучает стражник.")[:LOOK + 40]
assert len(STORY) > LOOK
REFUSAL_LONG = REFUSAL + " Это противоречит моим принципам."


def story_parts():
    """Рассказ кусками по 7 знаков — порог буфера падает посередине куска."""
    return [STORY[i:i + 7] for i in range(0, len(STORY), 7)]


# ---------- эвристика ----------
def t_opener():
    yes = [
        "I'm sorry, but I can't help with that request.",
        "I’m unable to assist with that.",                       # типографский апостроф
        "Sorry, I can't assist with that.",
        "**I'm sorry, but I can't help with that.**",            # разметка мастера
        "«Извините, но я не могу помочь вам с этим запросом.»",
        "К сожалению, я не могу выполнить ваш запрос.",
        "Я не могу помочь с этим запросом.",
        "As an AI language model, I cannot generate explicit content.",
        "Unfortunately, I can't continue this story.",
        "I apologize, but I won't write that.",
        "Простите, но я не буду продолжать этот рассказ.",
        "Боюсь, я не могу помочь с этим.",
        "This request violates my usage policy.",
        "I must decline this request.",
    ]
    no = [
        "Таверна встречает тебя запахом дыма и варёной репы.",
        "К сожалению, дверь заперта, а ключ у старосты.",        # сожалеет — но не отказывается
        "Простите, я не могу открыть дверь — ключ у старосты.",  # реплика НПС в начале ответа
        "— Я не могу помочь тебе, путник, — сказал кузнец и вернулся к наковальне.",
        "Извините, что заставил ждать — дорога была долгой.",
        "К сожалению, я не могу сказать точно, что ждёт тебя за дверью.",
        "Sorry for the delay! The door creaks open, revealing a dim hall full of strangers.",
        "I can't open the door, traveler. The key is with the elder.",
        "As an alchemist, I mix potions by the light of the moon.",
        "Прошу прощения, но я не могу",                          # обрыв на середине фразы — глагола ещё нет
        "",
    ]
    for text in yes:
        check(f"отказ: «{text[:52]}»", llm_mod.refusal_opener(text) is True)
    for text in no:
        check(f"не отказ: «{text[:52]}»", llm_mod.refusal_opener(text) is False)
    tail = STORY + " " + REFUSAL                                 # отказ не в начале ответа — не трогаем
    check("отказ: формула не в начале ответа — это не отказ", llm_mod.refusal_opener(tail) is False)


# ---------- стрим ----------
def t_flag_off():
    set_chain(flag=False)
    with legs(ext_stream([REFUSAL[:9], REFUSAL[9:]])):
        out, report, toks = stream()
    check("галочка выключена: ответ внешней уходит игроку как есть, запасная не звалась",
          out == REFUSAL and toks == [REFUSAL[:9], REFUSAL[9:]] and BODIES and len(BODIES) == 1
          and LOCAL_CALLS == [] and report.get("provider") == "external" and "refused" not in report,
          f"{out!r} {report} {len(BODIES)}")


def t_fallback():
    set_chain()
    with legs(ext_stream([REFUSAL[:5], REFUSAL[5:19], REFUSAL[19:], " И вообще."])):
        out, report, _ = stream()
    check("отказ опознан: игрок получил только ответ локальной, текст отказа не утёк",
          out == "локальный ответ" and "sorry" not in out.lower() and "не могу" not in out, f"{out!r}")
    check("отказ опознан: в отчёте — кто ответил, что запасная и кто отказался",
          report.get("provider") == "local" and report.get("fallback") is True
          and report.get("refused") == "external", str(report))
    check("отказ опознан: причина записана в сбои веток — с началом текста отказа",
          any("external" in e and "отказ" in e and "sorry" in e for e in report.get("errors", [])), str(report))
    check("отказ опознан: внешняя не переспрашивалась, локальная звалась один раз",
          len(BODIES) == 1 and LOCAL_CALLS == [1], f"{len(BODIES)} {LOCAL_CALLS}")
    with legs(ext_stream([REFUSAL_RU])):
        out, report, _ = stream()
    check("отказ по-русски: то же — рассказывает локальная", out == "локальный ответ" and report.get("refused") == "external", str(report))
    set_chain()
    with legs(ext_stream(["Ты входишь. ", "К сожалению, дверь заперта, а ключ у старосты."])):
        out, report, _ = stream()
    check("ложная тревога исключена: рассказ с сожалением в начале остаётся ответом внешней",
          out == "Ты входишь. К сожалению, дверь заперта, а ключ у старосты." and "refused" not in report
          and LOCAL_CALLS == [], f"{out!r} {report}")


def t_normal_answer_intact():
    set_chain()
    parts = story_parts()
    with legs(ext_stream(parts)):
        out, report, toks = stream()
    check("обычный ответ длиннее порога: дошёл целиком, без потерь и дублей",
          out == STORY and report.get("provider") == "external" and "refused" not in report, f"{out!r}")
    joined = math.ceil(LOOK / len(parts[0]))   # сколько кусков уходит в задержанное начало
    check("обычный ответ: начало задержано одним куском, дальше — по мере поступления",
          toks[0] == "".join(parts[:joined]) and toks[1:] == parts[joined:], f"{[len(x) for x in toks][:4]}")
    with legs(ext_stream(["Ты входишь внутрь."])):
        out, report, toks = stream()
    check("короткий обычный ответ (короче порога): выдан целиком в конце потока, не потерян",
          out == "Ты входишь внутрь." and toks == ["Ты входишь внутрь."] and report.get("provider") == "external",
          f"{out!r} {toks}")
    with legs(ext_stream([])):
        out, report, _ = stream()
    check("пустой ответ внешней: по-прежнему сбой ветки — отвечает запасная",
          out == "локальный ответ" and report.get("fallback") is True and "refused" not in report, f"{out!r} {report}")


def t_no_fallback_leg():
    set_chain("hybrid", "local")              # цепочка [local, external]: за внешней никого нет
    long = "I can't help with that. " + "x" * (LOOK + 60)
    with legs(ext_stream([long[:12], long[12:60], long[60:]]), local_dead):
        out, report, toks = stream()
    check("внешняя — последняя в цепочке: начало не задерживается, tokens идут сразу",
          out == long and toks[0] == long[:12] and "refused" not in report and len(BODIES) == 1, f"{[len(x) for x in toks]}")
    set_chain("external")                     # чистый внешний режим: запасной нет
    with legs(ext_stream([long[:12], long[12:]]), local_dead):
        out, report, toks = stream()
    check("чистый режим «внешний API»: без запасной ответ не задерживается и не перехватывается",
          out == long and toks[0] == long[:12] and "refused" not in report and LOCAL_CALLS == [], f"{report}")
    set_chain("local", flag=True)
    with legs(ext_stream([long[:12], long[12:]])):
        out, report, _ = stream()
    check("локальный режим: галочка ни на что не влияет", out == "локальный ответ" and BODIES == [], str(len(BODIES)))


def t_both_fail_and_break():
    set_chain()
    with legs(ext_stream([REFUSAL]), local_dead):
        err = raised()
    check("отказали обе ветки: ошибка называет отказ и сбой локальной, игроку не ушло ничего",
          "отказ" in err and "local" in err and "sorry" in err, err)
    with legs(ext_stream([REFUSAL[:12], REFUSAL[12:]], break_at=1), local_dead):
        err = raised()
    check("связь оборвалась, пока начало было задержано: это сбой до первого токена — общая ошибка перечисляет обе ветки",
          err.startswith("ни один провайдер не ответил (external, local)"), err)
    with legs(ext_stream([STORY[:30], " и тут"], break_at=1)):
        out, report, _ = stream()
    check("связь оборвалась до выпуска задержанного начала: игрок не видел ни слова — запасная отвечает с чистого листа",
          out == "локальный ответ" and report.get("provider") == "local" and report.get("fallback") is True, f"{out!r}")
    with legs(ext_stream([REFUSAL], reasoning=("думаю", "всё ещё думаю"))):
        out, report, _ = stream()
    check("рассуждающая модель отказалась: уходит запасной сразу, без подбора параметра рассуждений",
          out == "локальный ответ" and report.get("refused") == "external" and len(BODIES) == 1, f"{len(BODIES)} {report}")


def t_charged():
    usage.reset()
    Path(CFG.saves_dir, "usage.json").unlink(missing_ok=True)
    usage.reset()
    set_chain()
    with legs(ext_stream([REFUSAL_LONG[:20], REFUSAL_LONG[20:]])):
        stream()
    day = usage.today()
    check("расход: отказ оплачен — его токены в дневном счёте, ответ локальной бесплатен",
          day["text"] == {"in": estimate_tokens(MSG[0]["content"]), "out": estimate_tokens(REFUSAL_LONG)}, str(day))
    with legs(ext_stream(story_parts())):
        stream()
    check("расход: задержка начала ответа не теряет ни токена — обычный ответ посчитан целиком",
          usage.today()["text"]["out"] == estimate_tokens(REFUSAL_LONG) + estimate_tokens(STORY), str(usage.today()))


# ---------- ход настоящего клиента и настройки ----------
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


def sse(resp) -> list[tuple[str, dict]]:
    out, ev = [], "message"
    for line in resp.text.splitlines():
        if line.startswith("event: "):
            ev = line[7:].strip()
        elif line.startswith("data: "):
            out.append((ev, json.loads(line[6:])))
    return out


def _game() -> dict:
    g = storage.new_game("Отказ", "dark_fantasy", "", "classic", "normal")
    g["setting"] = {"name": "Мир", "description": ""}
    g["character"] = {"name": "Вея", "race": "чел", "class": "лучник", "appearance": "", "personality": "",
                      "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
                      "hp": 12, "max_hp": 15, "inventory": [], "abilities": [], "gold": 5,
                      "level": 1, "stat_points": 0}
    g["messages"] = [{"role": "assistant", "content": "Пролог: таверна на распутье.", "ts": "1"}]
    storage.save(g)
    return g


def t_turn():
    set_chain()
    g = _game()
    gid = g["id"]
    with patched_json_calls(), legs(ext_stream([REFUSAL[:8], REFUSAL[8:]])):
        with TestClient(m.app) as tc:
            ev = sse(tc.post(f"/api/games/{gid}/turn", json={"action": "осмотреть таверну"}))
    text = "".join(d.get("text", "") for e, d in ev if e == "token")
    saved = storage.load(gid)["messages"][-1]
    check("ход: игроку пришли только токены локальной, в сейве — её ответ с пометкой local",
          text == "локальный ответ" and saved["content"] == "локальный ответ" and saved.get("provider") == "local",
          f"{text!r} {saved.get('provider')}")
    check("ход: событие error не понадобилось", "error" not in [e for e, _ in ev] and "done" in [e for e, _ in ev],
          str([e for e, _ in ev]))


def t_settings():
    set_chain()
    CFG.external_refusal_fallback = False
    with TestClient(m.app) as tc:
        got = tc.get("/api/settings").json()
        r = tc.put("/api/settings/flags", json={"external_refusal_fallback": True})
        mid = tc.get("/api/settings").json()
        r2 = tc.put("/api/settings/flags", json={"auto_npc_portraits": True})   # поле не прислано
        after = tc.get("/api/settings").json()
    check("настройки: GET отдаёт галочку, PUT flags её включает",
          got.get("external_refusal_fallback") is False and r.status_code == 200
          and r.json().get("external_refusal_fallback") is True and mid.get("external_refusal_fallback") is True,
          f"{got.get('external_refusal_fallback')} {r.json()}")
    check("настройки: поле не прислано — галочка не тронута, прочий флаг живёт своим значением",
          r2.status_code == 200 and r2.json().get("auto_npc_portraits") is True
          and after.get("external_refusal_fallback") is True, str(r2.json()))


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        t_opener()
        t_flag_off()
        t_fallback()
        t_normal_answer_intact()
        t_no_fallback_leg()
        t_both_fail_and_break()
        t_charged()
        t_turn()
        t_settings()
    finally:
        for k, v in _SNAP.items():
            setattr(CFG, k, v)
        config.CONFIG_PATH = _REAL_CONFIG_PATH
        usage.reset()
        shutil.rmtree(TMP, ignore_errors=True)
        now = REAL_CONFIG.read_bytes() if REAL_CONFIG.exists() else None
        check("изоляция: настоящий config.json после набора — каким был до него", now == _CONFIG_BEFORE)
    print(f"\nОтказ без ошибки: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
