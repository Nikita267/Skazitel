# -*- coding: utf-8 -*-
"""Кто ответил: ответ мастера помечается веткой (local | external) — как картинки
меткой origin. Пометка хранится в сейве и живёт на варианте ответа: перегенерация
уносит прежние варианты в новое сообщение вместе с пометками, «Продолжить» другой
веткой пометку снимает (текст получился смешанный — честной пометки у него нет).

Отчёт о вызове (report в chat_stream) заполняет сам клиент по ходу стрима.
Глобального llm.last_provider для пометки мало: его сбрасывает любой параллельный
вызов — переводчик картинки, портрет НПС, ход в другой вкладке.
Запуск: python stack/test_who_answered.py (движок и сеть не нужны)."""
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

from app import config, storage  # noqa: E402
import app.main as m  # noqa: E402
import app.mp as mp_mod  # noqa: E402
import app.turn as t   # noqa: E402
from app.llm import LLMError, llm  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond, extra: str = "") -> None:
    global PASS, FAIL
    ok = cond is True
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" · {extra}" if extra and not ok else ""))
    PASS, FAIL = PASS + ok, FAIL + (not ok)


TMP = Path(tempfile.mkdtemp(prefix="sf_who_answered_"))
_SNAP = {"saves_dir": config.config.saves_dir,
         "auto_npc_portraits": config.config.auto_npc_portraits}
config.config.saves_dir = TMP
config.config.auto_npc_portraits = False   # фоновые портреты в тесте не нужны

EMPTY = {"hp_change": 0, "gold_change": 0, "xp_award": 0, "inventory_add": [], "inventory_remove": [],
         "quest_updates": [], "npc_updates": [], "scene_en": "", "locations": [], "items": []}
CALLS = {"stream": 0}        # сентинель: фейк стрима обязан прорезаться в конвейер
LEAK = {"n": 0}              # настоящие вызовы модели (chat_json мимо фейков)


@contextmanager
def patched(*, tokens=("Ты входишь в таверну.",), exc=None, state=None, provider="external", fills=True):
    """Подменить вызовы модели. Стрим отдаёт tokens и пишет в отчёт о вызове
    ветку provider — как настоящий клиент (с первым токеном); fills=False —
    фейк отчёт не заполняет (старый фейк без знания о report). Судья и
    экстрактор подменяются в обоих доменах конвейера (turn и mp)."""
    CALLS["stream"] = 0

    async def stream(history, **kw):
        CALLS["stream"] += 1
        report = kw.get("report")
        for tok in tokens:
            if fills and report is not None:
                report["provider"] = provider   # как настоящий клиент: с первым токеном
            yield tok
        if exc is not None:
            raise exc

    async def extract(narrative):
        return {**EMPTY, **(state or {})}

    async def decide(history, action):
        return {"needs_check": False, "stat": "dex", "dc": 10, "reason": ""}

    async def comp(recent, companion_dict):
        return ""

    async def choices(*a, **kw):
        return []

    async def leak(*a, **kw):
        LEAK["n"] += 1               # судья/итоги/выборы мимо фейков — в тесте им не место
        raise LLMError("настоящий вызов модели в тесте")

    saved = (m.llm.chat_stream, m.llm.chat_json, t.decide_check, t.extract_state,
             t.companion_action, t.generate_choices, mp_mod.decide_check, mp_mod.extract_state)
    m.llm.chat_stream, m.llm.chat_json, t.decide_check, t.extract_state = stream, leak, decide, extract
    t.companion_action, t.generate_choices = comp, choices
    mp_mod.decide_check, mp_mod.extract_state = decide, extract
    try:
        yield
    finally:
        (m.llm.chat_stream, m.llm.chat_json, t.decide_check, t.extract_state,
         t.companion_action, t.generate_choices, mp_mod.decide_check, mp_mod.extract_state) = saved


def sse(resp) -> list[tuple[str, dict]]:
    out, ev = [], "message"
    for line in resp.text.splitlines():
        if line.startswith("event: "):
            ev = line[7:].strip()
        elif line.startswith("data: "):
            out.append((ev, json.loads(line[6:])))
    return out


def _hero() -> dict:
    return {"name": "Вея", "race": "чел", "class": "лучник", "appearance": "", "personality": "",
            "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
            "hp": 12, "max_hp": 15, "inventory": [], "abilities": [], "gold": 5,
            "level": 1, "stat_points": 0}


def _game() -> dict:
    g = storage.new_game("Кто ответил", "dark_fantasy", "", "classic", "normal")
    g["setting"] = {"name": "Мир", "description": ""}
    g["character"] = _hero()
    g["messages"] = [{"role": "assistant", "content": "Пролог: таверна на распутье.", "ts": "1"}]
    storage.save(g)
    return g


def _last(gid: str) -> dict:
    return storage.load(gid)["messages"][-1]


# ---------- отчёт о вызове: настоящий клиент, фейковый транспорт ----------
def _sse(*events: str) -> bytes:
    return "".join(f"data: {e}\n\n" for e in events).encode()


def _fake(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://fake/v1")


def _tokens(*texts: str) -> bytes:
    return _sse(*(json.dumps({"choices": [{"delta": {"content": x}}]}) for x in texts), "[DONE]")


async def ext_ok(request):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_tokens("внешний ", "токен"))


async def local_ok(request):
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_tokens("локальный ответ"))


async def ext_500(request):
    return httpx.Response(500, text="boom")


async def local_500(request):
    return httpx.Response(500, text="boom")


async def ext_token_then_error(request):
    """Токен, затем ошибка внутри потока — повтор дал бы дубль, клиент поднимает LLMError."""
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(
        json.dumps({"choices": [{"delta": {"content": "нача"}}]}),
        json.dumps({"error": {"message": "server overloaded"}}), "[DONE]"))


def _collect(report, **kw):
    async def run():
        out = []
        async for tok in llm.chat_stream([{"role": "user", "content": "привет"}], report=report, **kw):
            out.append(tok)
        return "".join(out)
    return asyncio.run(run())


def t_llm_report():
    from app import models_detect as md
    snap = (config.config.llm_provider, config.config.hybrid_text_primary,
            config.config.external_base_url, config.config.external_model, config.config.llm_model,
            llm._local_session, llm._external_session, llm._reasoning_off, llm.last_provider)
    real_pick = md.PICK_PATH
    md.PICK_PATH = TMP / "models_pick.json"   # без pick — имя локальной модели из конфига, как в CI
    try:
        config.config.llm_provider, config.config.hybrid_text_primary = "hybrid", "external"
        config.config.external_base_url, config.config.external_model = "https://api.example.com/v1", "gpt-test"
        config.config.llm_model = "local-model"   # имя локальной модели не зависит от настоящего config.json
        llm._reasoning_off = None
        ext, loc = (lambda: _fake(ext_ok)), (lambda: _fake(local_ok))
        llm._external_session, llm._local_session = ext, loc

        rep: dict = {}
        out = _collect(rep)
        check("отчёт: ответившая ветка и её модель",
              (out, rep.get("provider"), rep.get("model")) == ("внешний токен", "external", "gpt-test"), str(rep))
        check("отчёт: не запасная, без сбоев, время замерено",
              rep.get("fallback") is False and rep.get("errors") == [] and rep.get("error", "") == ""
              and isinstance(rep.get("seconds"), (int, float)) and rep.get("seconds", -1) >= 0, str(rep))

        seen: list = []

        async def first_token():
            r: dict = {}
            async for _ in llm.chat_stream([{"role": "user", "content": "привет"}], report=r):
                seen.append(r.get("provider"))

        asyncio.run(first_token())
        check("отчёт: ветка известна уже с первым токеном (до конца стрима)", seen == ["external"] * 2, str(seen))

        llm._external_session = lambda: _fake(ext_500)
        rep = {}
        out = _collect(rep)
        check("отчёт: внешняя упала до первого токена — ответила запасная, это помечено",
              (out, rep.get("provider"), rep.get("model")) == ("локальный ответ", "local", "local-model")
              and rep.get("fallback") is True, str(rep))
        check("отчёт: сбой первой ветки записан", len(rep.get("errors") or []) == 1
              and rep["errors"][0].startswith("external:"), str(rep.get("errors")))

        # имя локальной модели — та, что загрузил лаунчер или горячая смена (pick),
        # а не устаревшее поле config.llm_model: его при смене модели никто не обновляет
        md.PICK_PATH.write_text(json.dumps({"text": "loaded-by-launcher.gguf"}), encoding="utf-8")
        rep = {}
        out = _collect(rep)
        check("отчёт: локальная модель — загруженная движком (pick лаунчера), а не поле конфига",
              (out, rep.get("provider"), rep.get("model")) == ("локальный ответ", "local", "loaded-by-launcher.gguf"),
              str(rep))
        md.PICK_PATH.unlink()
        rep = {}
        _collect(rep)
        check("отчёт: pick нет — имя локальной модели из config.llm_model", rep.get("model") == "local-model", str(rep))

        llm._local_session = lambda: _fake(local_500)
        rep = {}
        raised = ""
        try:
            _collect(rep)
        except LLMError as exc:
            raised = str(exc)
        check("отчёт: никто не ответил — провайдера нет, оба сбоя записаны",
              "external" in raised and "local" in raised and rep.get("provider") is None
              and [e.split(":")[0] for e in rep.get("errors") or []] == ["external", "local"], str(rep))

        llm._external_session, llm._local_session = lambda: _fake(ext_token_then_error), loc
        rep = {}
        raised = ""
        try:
            _collect(rep)
        except LLMError as exc:
            raised = str(exc)
        check("отчёт: обрыв посреди генерации — ветка и причина записаны",
              "посреди генерации" in raised and rep.get("provider") == "external"
              and "server overloaded" in str(rep.get("error")), str(rep))

        llm._external_session = ext
        check("без отчёта: стрим работает как раньше",
              _collect(None) == "внешний токен" and llm.last_provider == "external")
        rep = {"provider": "local", "errors": ["устаревшее"], "junk": 1}
        _collect(rep)
        check("отчёт: перед вызовом очищается", rep.get("provider") == "external"
              and rep.get("errors") == [] and "junk" not in rep, str(rep))
    finally:
        (config.config.llm_provider, config.config.hybrid_text_primary,
         config.config.external_base_url, config.config.external_model, config.config.llm_model,
         llm._local_session, llm._external_session, llm._reasoning_off, llm.last_provider) = snap
        md.PICK_PATH = real_pick


# ---------- ход: пометка в сейве ----------
def t_turn_mark():
    g = _game()
    gid = g["id"]
    with patched(provider="external", state={"xp_award": 3}):
        with TestClient(m.app) as tc:
            ev = sse(tc.post(f"/api/games/{gid}/turn", json={"action": "войти в таверну"}))
            public = tc.get(f"/api/games/{gid}").json()
    last = _last(gid)
    check("ход: сработал фейк стрима (сентинель)", CALLS["stream"] == 1, str(CALLS["stream"]))
    check("ход: ответ мастера помечен ответившей веткой",
          "done" in [e for e, _ in ev] and last.get("provider") == "external" and "provider_swipes" not in last, str(last))
    check("ход: GET отдаёт пометку клиенту", public["messages"][-1].get("provider") == "external")

    g = _game()
    with patched(provider="local"):
        with TestClient(m.app) as tc:
            sse(tc.post(f"/api/games/{g['id']}/turn", json={"action": "осмотреться"}))
    check("ход: локальная ветка тоже помечается (в сейве — обе)", _last(g["id"]).get("provider") == "local")

    g = _game()
    with patched(provider="banana"):     # неизвестное значение не пишем в сейв
        with TestClient(m.app) as tc:
            sse(tc.post(f"/api/games/{g['id']}/turn", json={"action": "осмотреться"}))
    check("ход: неизвестная ветка — пометки нет", "provider" not in _last(g["id"]), str(_last(g["id"]).get("provider")))

    g = _game()
    with patched(fills=False):           # фейк, который отчёт не заполняет
        with TestClient(m.app) as tc:
            r = tc.post(f"/api/games/{g['id']}/turn", json={"action": "осмотреться"})
    check("ход: без отчёта ход работает, пометки нет",
          r.status_code == 200 and "provider" not in _last(g["id"]))


def t_variants_mark():
    """Пометка живёт на варианте: перегенерация другим ответом и возврат стрелками."""
    g = _game()
    gid = g["id"]
    with TestClient(m.app) as tc:
        with patched(provider="external", tokens=["Ответ внешней."]):
            sse(tc.post(f"/api/games/{gid}/turn", json={"action": "войти"}))
        with patched(provider="local", tokens=["Ответ локальной."]):
            sse(tc.post(f"/api/games/{gid}/regenerate"))
        last = _last(gid)
        check("перегенерация: новый вариант помечен своей веткой, прежний — своей",
              last.get("provider") == "local" and last.get("provider_swipes") == ["external", "local"]
              and last.get("swipe_id") == 1, str(last.get("provider_swipes")))
        with patched(provider="external", tokens=["Третий вариант."]):
            sse(tc.post(f"/api/games/{gid}/regenerate"))
        check("перегенерация: третий вариант — список пометок растёт с вариантами",
              _last(gid).get("provider_swipes") == ["external", "local", "external"]
              and _last(gid).get("provider") == "external", str(_last(gid).get("provider_swipes")))
        r = tc.post(f"/api/games/{gid}/swipe/1")
        check("стрелки: у локального варианта — пометка локальной",
              r.status_code == 200 and _last(gid)["content"] == "Ответ локальной." and _last(gid).get("provider") == "local")
        tc.post(f"/api/games/{gid}/swipe/0")
        check("стрелки: у внешнего — внешней", _last(gid).get("provider") == "external")
        public = tc.get(f"/api/games/{gid}").json()
        check("стрелки: клиенту отдаётся пометка показанного варианта",
              public["messages"][-1].get("provider") == "external")


def t_continue_other_leg():
    """«Продолжить» той же веткой пометку не трогает, другой — снимает: текст смешанный."""
    g = _game()
    gid = g["id"]
    with TestClient(m.app) as tc:
        with patched(provider="external", tokens=["Ты входишь в таверну"]):
            sse(tc.post(f"/api/games/{gid}/turn", json={"action": "войти"}))
        with patched(provider="external", tokens=[" и видишь пустой зал."]):
            sse(tc.post(f"/api/games/{gid}/continue"))
        check("продолжить той же веткой: пометка на месте",
              _last(gid).get("provider") == "external" and _last(gid)["content"].endswith("пустой зал."))
        with patched(provider="local", tokens=[" Хозяйка молчит."]):
            sse(tc.post(f"/api/games/{gid}/continue"))
        check("продолжить другой веткой: пометка снята (ответ смешанный)", "provider" not in _last(gid))
        with patched(provider="local", tokens=["Ещё абзац."]):
            sse(tc.post(f"/api/games/{gid}/continue"))
        check("после снятой пометки новая ветка себя не приписывает", "provider" not in _last(gid))

    # вариант с пометкой: «Продолжить» другой веткой чистит и его запись в списке
    g = _game()
    gid = g["id"]
    with TestClient(m.app) as tc:
        with patched(provider="external", tokens=["Первый ответ"]):
            sse(tc.post(f"/api/games/{gid}/turn", json={"action": "войти"}))
        with patched(provider="external", tokens=["Второй ответ"]):
            sse(tc.post(f"/api/games/{gid}/regenerate"))
        tc.post(f"/api/games/{gid}/swipe/0")
        with patched(provider="local", tokens=[" и ещё."]):
            sse(tc.post(f"/api/games/{gid}/continue"))
        last = _last(gid)
        check("продолжить вариант другой веткой: в списке вариантов его пометка очищена",
              last.get("swipe_id") == 0 and "provider" not in last
              and last.get("provider_swipes") == ["", "external"], str(last.get("provider_swipes")))


def t_cut_mark():
    """Обрывок тоже помечается: видно, кто его начал; дописан другой веткой — снимается."""
    g = _game()
    gid = g["id"]
    with TestClient(m.app) as tc:
        with patched(provider="external", tokens=["Ты входишь и вид"], exc=LLMError("external: обрыв")):
            ev = sse(tc.post(f"/api/games/{gid}/turn", json={"action": "войти"}))
        last = _last(gid)
        check("обрыв: обрывок помечен веткой, которая его начала",
              last.get("interrupted") is True and last.get("provider") == "external", str(last.get("provider")))
        check("обрыв: игрок получил ошибку с флагом interrupted",
              [d.get("interrupted") for e, d in ev if e == "error"] == [True])
        with patched(provider="external", tokens=["ишь старика."], state={"xp_award": 2}):
            sse(tc.post(f"/api/games/{gid}/continue"))
        check("обрыв: дописан той же веткой — пометка на месте, «оборван» снят",
              _last(gid).get("provider") == "external" and "interrupted" not in _last(gid))

    g = _game()
    gid = g["id"]
    with TestClient(m.app) as tc:
        with patched(provider="external", tokens=["Ты входишь и вид"], exc=LLMError("external: обрыв")):
            sse(tc.post(f"/api/games/{gid}/turn", json={"action": "войти"}))
        with patched(provider="local", tokens=["ишь старика."], state={"xp_award": 2}):
            sse(tc.post(f"/api/games/{gid}/continue"))
        check("обрыв: дописан другой веткой — пометка снята, «оборван» тоже",
              "provider" not in _last(gid) and "interrupted" not in _last(gid), str(_last(gid).get("interrupted")))

    # обычный ответ + сбойное «Продолжить»: дописанное становится отдельным
    # оборванным сообщением — оно помечается веткой продолжения
    g = _game()
    gid = g["id"]
    with patched(provider="external", tokens=["Полный ответ."]):
        with TestClient(m.app) as tc:
            sse(tc.post(f"/api/games/{gid}/turn", json={"action": "войти"}))
    with patched(provider="local", tokens=["Начало продолжения"], exc=LLMError("local: обрыв")):
        with TestClient(m.app) as tc:
            sse(tc.post(f"/api/games/{gid}/continue"))
    msgs = storage.load(gid)["messages"]
    check("сбойное продолжение: отдельное оборванное сообщение помечено веткой продолжения",
          [x.get("provider") for x in msgs[2:]] == ["external", "local"] and msgs[-1].get("interrupted") is True,
          str([(x.get("provider"), x.get("interrupted")) for x in msgs]))


def t_old_save_and_edit():
    """Сейв без пометок и ручная правка не ломают ни пометку, ни список вариантов."""
    g = _game()
    g["messages"].append({"role": "user", "content": "войти", "ts": "2"})
    g["messages"].append({"role": "assistant", "content": "Старый ответ", "ts": "3",
                          "swipes": ["Старый ответ", "Второй старый"], "swipe_id": 1})
    storage.save(g)
    gid = g["id"]
    with TestClient(m.app) as tc:
        r = tc.post(f"/api/games/{gid}/swipe/0")
        check("старый сейв: переключение вариантов без пометок работает",
              r.status_code == 200 and "provider" not in _last(gid) and "provider_swipes" not in _last(gid))
        tc.post(f"/api/games/{gid}/swipe/1")
        with patched(provider="external", tokens=["Новый вариант."]):
            sse(tc.post(f"/api/games/{gid}/regenerate"))
        last = _last(gid)
        check("старый сейв: перегенерация помечает только новый вариант",
              last.get("provider_swipes") == ["", "", "external"] and last.get("provider") == "external"
              and last.get("swipes") == ["Старый ответ", "Второй старый", "Новый вариант."], str(last.get("provider_swipes")))
        idx = len(storage.load(gid)["messages"]) - 1
        r = tc.patch(f"/api/games/{gid}/messages/{idx}", json={"content": "Новый вариант (правка)."})
        check("ручная правка не снимает пометку (она о происхождении текста, а не о правках)",
              r.status_code == 200 and _last(gid).get("provider") == "external"
              and _last(gid).get("provider_swipes") == ["", "", "external"], f"{r.status_code} {r.text[:120]}")


def t_mp_round_mark():
    """Раунд мультиплеера рассказывает тот же стрим — пометка та же."""
    g = _game()
    g["mp"] = {"invite_token": "a" * 12,
               "players": [{"player_id": "p1", "secret": "s" * 12, "name": "Ведущий",
                            "is_host": True, "hero": None, "joined_at": "1"}],
               "round": 1, "pending": [{"player_id": "p1", "action": "открываю дверь", "ts": "1"}]}
    storage.save(g)
    with patched(provider="external", tokens=["Дверь отворяется."]):
        res = asyncio.run(mp_mod._mp_resolve_round(g["id"]))
    check("мультиплеер: раунд решён через фейк (сентинель)", res.get("ok") is True and CALLS["stream"] == 1, str(res))
    check("мультиплеер: рассказ раунда помечен веткой", _last(g["id"]).get("provider") == "external",
          str(_last(g["id"]).get("provider")))


def t_helpers():
    msg = {"content": "ответ"}
    t._set_provider(msg, "external")
    check("помощник: одиночный ответ — только provider, списка вариантов нет",
          msg == {"content": "ответ", "provider": "external"}, str(msg))
    t._set_provider(msg, None)
    check("помощник: снять пометку", "provider" not in msg, str(msg))
    msg = {"content": "второй", "swipes": ["первый", "второй"], "swipe_id": 1}
    t._set_provider(msg, "local", inherited=["external"])
    check("помощник: унаследованные пометки вариантов + пометка текущего",
          msg.get("provider") == "local" and msg.get("provider_swipes") == ["external", "local"], str(msg))
    marks = t._provider_variants(msg)          # кто написал какой вариант — до переключения
    msg["swipe_id"] = 0
    t._set_provider(msg, marks[0])             # как эндпоинт swipe: пометка возвращается с вариантом
    check("помощник: переключение варианта возвращает его пометку",
          marks == ["external", "local"] and msg.get("provider") == "external"
          and msg.get("provider_swipes") == ["external", "local"], str(msg))
    msg = {"content": "старый", "swipes": ["старый", "новее"], "swipe_id": 0, "provider": "external"}
    check("помощник: сейв со списком вариантов, но без пометок — текущий взят из provider",
          t._provider_variants(msg) == ["external", ""], str(t._provider_variants(msg)))


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        t_llm_report()
        t_turn_mark()
        t_variants_mark()
        t_continue_other_leg()
        t_cut_mark()
        t_old_save_and_edit()
        t_mp_round_mark()
        t_helpers()
        check("тесты герметичны: ни одного настоящего вызова модели", LEAK["n"] == 0, str(LEAK["n"]))
    finally:
        config.config.saves_dir = _SNAP["saves_dir"]
        config.config.auto_npc_portraits = _SNAP["auto_npc_portraits"]
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nКто ответил: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
