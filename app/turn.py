"""Конвейер хода: одиночный ход, регенерация/свайпы, «Продолжить», мастер-ход
(партию ведёт человек), главы/летопись, применение и откат состояния.

Вся swipe/merge-семантика живёт здесь: base_len считается после pop()
заменённого ответа, в swipe-режиме эффекты старого ответа не переносятся.
Правки читаются после последнего запроса к модели. Изменять аккуратно —
инварианты неочевидны снаружи (см. тесты T13/T33).

Сбой хода ничего не теряет: что мастер успел написать до обрыва, попадает
в сейв сообщением с пометкой «оборван» (interrupted) — эффекты из такого
текста ещё не извлекались, «Продолжить» рассчитывает его целиком. Без
единого токена ход не записывается вовсе. Инвариант: пометка стоит только
у текста, ни одно изменение состояния из которого не применено."""
from __future__ import annotations

import asyncio
import json
import random
import time
import uuid
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import adventure, realm, anchors, campaign, images, pace, storage
from .achievements import evaluate as evaluate_achievements
from .config import config
from .gm import (DICE_MODES, STAT_RU, WordIndex, build_system_prompt, chapter_title as gm_chapter_title,
                 companion_action, decide_check, extract_state, generate_choices,
                 match_lore, modifier, pc_reply, summarize_chunk, translate_scene)
from .llm import LLMError, estimate_tokens, llm
from .usage import usage

router = APIRouter()


def _norm_hero_sheet(char: dict[str, Any]) -> dict[str, Any]:
    """Клэмп ручного листа героя: статы/здоровье/золото приводятся к числам.

    Золото раньше проходило как есть (строка рендерилась в DOM) — теперь
    клэмпится на входе, как остальные числовые поля."""
    from .gm import STAT_KEYS
    stats = {k: min(18, max(6, int(char.get("stats", {}).get(k, 10)))) for k in STAT_KEYS}
    max_hp = max(10, min(40, int(char.get("max_hp", 15 + stats["con"]))))
    try:
        gold = max(0, min(99999, int(char.get("gold", 10))))
    except (TypeError, ValueError):
        gold = 10
    return {**char, "stats": stats, "max_hp": max_hp, "hp": max_hp, "gold": gold}


def _int(value: Any, default: int = 0) -> int:
    """Терпимое приведение модельных значений к int: «−4» (типографский минус),
    «25.0» (float из JSON), строки с пробелами, None — не роняют ход после
    готового нарратива и не обнуляют урон/опыт."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    try:
        s = str(value).strip()
        for dash in ("−", "–", "—"):
            s = s.replace(dash, "-")
        return int(float(s))
    except (TypeError, ValueError):
        return default


_ROLE_STOPWORDS = {"старшая", "старший", "старший", "младший", "младшая", "главный", "главная",
                   "местный", "местная", "первый", "первый", "последний"}


def _split_npc_title(name: str) -> tuple[str, str]:
    """«Лариса, старшая инженер» -> («Лариса», «старшая инженер»)."""
    for sep in (" — ", " - ", ",", " · "):
        if sep in name:
            title, role = name.split(sep, 1)
            title, role = title.strip(), role.strip()
            if title and role:
                return title[:40], role[:60]
    return name, ""


def _lore_keywords(title: str, extra: list[str], limit: int = 10) -> list[str]:
    """Ключевые слова записи: заголовок целиком, его слова по одному и доп. слова.

    «Лариса, старшая инженер» -> ["лариса, старшая инженер", "лариса", "инженер"]
    Короткие (<3 симв.) и служебные слова отсеиваются.
    """
    out: list[str] = []

    def norm(w: str) -> str:
        return w.strip().strip(".,;:!?()«»\"'").lower()

    def meaningful(w: str) -> bool:
        """Слово может быть ключом: не короткое и не служебное."""
        return len(w) >= 3 and w not in _ROLE_STOPWORDS

    def add(w: str) -> None:
        # ключом может быть только слово или фраза из «значимых» слов:
        # иначе «Я и ОН» подсвечивал бы «и он» в любом тексте
        if all(meaningful(p) for p in w.split(" ")) and w not in out and len(out) < limit:
            out.append(w)

    for phrase in [title, *extra]:
        if not phrase:
            continue
        words = [norm(w) for w in phrase.replace(",", " ").split()]
        words = [w for w in words if w]
        if not words:
            continue
        # фраза целиком — только если это одно слово (составная роль вроде
        # «старшая инженер» остаётся в ключах ниже, как пара слов)
        if len(words) == 1:
            add(words[0])
        for w in words:
            add(w)
        for a, b in zip(words, words[1:]):
            add(a + " " + b)
    return out


def _achv_public(fresh: list[dict]) -> list[dict[str, str]]:
    return [{"id": d["id"], "title": d["title"], "desc": d["desc"]} for d in fresh]


async def _check_achievements() -> list[dict]:
    """Пересчитать статистику по сейвам и открыть достигнутое. Возвращает новое.

    gather_stats читает и парсит все сейвы (мегабайты у длинных партий) —
    уводим из event loop, чтобы токены активных SSE-ходов не замирали."""
    def _recalc() -> list[dict]:
        unlocked = storage.load_unlocked()
        fresh = evaluate_achievements(storage.gather_stats(), unlocked)
        if fresh:
            for d in fresh:
                unlocked[d["id"]] = _now()
            storage.save_unlocked(unlocked)
        return fresh
    return await asyncio.to_thread(_recalc)



# ---------- ход игрока: SSE ----------
def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


CHRONICLE_KEEP = 8       # сколько свежих сообщений остаются вне летописи
CHRONICLE_TRIGGER = 22   # сжимаем, когда неархивированных сообщений больше
CHRONICLE_CHARS = 6000   # бюджет отрывка без предыдущей сводки

LENGTH_TOKENS = {"short": 350, "normal": 650, "long": 1000}


@dataclass(frozen=True)
class _ChronicleUpdate:
    """Сводка и её исходные строки. До записи хода живут только в памяти."""

    previous: str
    hint: str
    source: list[tuple[int, dict[str, Any]]]
    text: str

    def apply(self, game: dict[str, Any]) -> bool:
        # Правка или откат внутри отрывка отменяет сводку целиком. На следующем
        # ходе летописец увидит исправленный текст. Правки за отрывком не мешают.
        msgs = game["messages"]
        if (game.get("chronicle", "") != self.previous or game.get("memory_prompt", "") != self.hint
                or any(i >= len(msgs) or msgs[i] != original for i, original in self.source)):
            return False
        game["chronicle"] = self.text
        for i, _ in self.source:
            msgs[i]["archived"] = True
        return True


async def _prepare_chronicle(game: dict[str, Any], summarize: Callable[[str, str, str], Awaitable[str]],
                             threshold: int) -> _ChronicleUpdate | None:
    """Общий отрывок для автоматической летописи и ручного тома."""
    fresh = [(i, m) for i, m in enumerate(game["messages"]) if not m.get("archived")]
    if len(fresh) <= threshold:
        return None

    def _who(m: dict) -> str:
        if m["role"] == "user":
            return "Герой"
        if m["role"] == "assistant":
            return "Мастер"
        if m["role"] == "companion":
            return m.get("name") or "Спутник"
        return "Кости"

    # Берём только те реплики, чьи выдержки целиком помещаются в запрос.
    # Иначе при длинной партии в архив попадали и не показанные модели события.
    lines: list[str] = []
    remaining = CHRONICLE_CHARS
    source = []
    for i, msg in fresh[:-CHRONICLE_KEEP]:
        line = f"{_who(msg)}: {msg['content'][:400]}"
        if len(line) > remaining:
            break
        lines.append(line)
        remaining -= len(line) + 1
        source.append((i, msg.copy()))
    if not source:
        return None
    prev, hint = game.get("chronicle", ""), game.get("memory_prompt", "")
    text = await summarize(prev, "\n".join(lines), hint)
    return _ChronicleUpdate(prev, hint, source, text) if text and text.strip() else None


async def maybe_summarize(game: dict[str, Any]) -> _ChronicleUpdate | None:
    update = await _prepare_chronicle(game, summarize_chunk, CHRONICLE_TRIGGER)
    if update:
        update.apply(game)  # в промпте этого хода уже нужна новая летопись
    return update


def _load_for_merge(game: dict[str, Any], update: _ChronicleUpdate | None) -> dict[str, Any] | None:
    """Перенести сводку вместе с отметками в свежую историю перед объединением."""
    fresh = storage.load(game["id"])
    if fresh:
        adventure.refresh(game, fresh)
        if update:
            update.apply(fresh)
        # При конфликте берём память с диска, включая том из другой вкладки.
        if "volumes" in fresh:
            game["volumes"] = fresh["volumes"]
        if "chronicle" in fresh:
            game["chronicle"] = fresh["chronicle"]
        else:
            game.pop("chronicle", None)
    return fresh


def _history(game: dict[str, Any], action: str = "") -> list[dict[str, str]]:
    """История для LLM: система + летопись + мир кампании + знания мира + заметка + свежие сообщения.

    action — текущий ход игрока (если есть), тоже участвует в матчинге знаний мира.
    """
    fresh = [m for m in game["messages"] if not m.get("archived")]
    system = build_system_prompt(game)
    if game.get("chronicle"):
        system += f"\n\nЛЕТОПИСЬ (сжатая память прошлых событий):\n{game['chronicle']}"
    # мир кампании (летопись мира и наследие прошлых героев) читается с диска на каждом ходе —
    # у самостоятельной партии и без файла кампании блок пустой
    world = campaign.world_block(game)
    if world:
        system += f"\n\n{world}"
    # знания мира: ключевые слова ищем в последних сообщениях + текущем действии.
    # Окно — с конца: действие игрока стоит последним и не отрезается на длинных репликах
    recent = (" ".join(m["content"] for m in fresh[-6:]) + " " + action)[-4000:]
    background = adventure.background(game, recent)
    if background:
        system += "\n\n" + background
    matched = match_lore(game.get("lore"), recent)
    if matched:
        lore_text = "\n".join(f"- {e['title']}: {e['content']}" for e in matched)
        system += f"\n\nЗНАНИЯ МИРА (используй как установленные факты):\n{lore_text}"
    # кодекс: известные места и вещи, упомянутые в последних событиях
    codex_matched = _match_codex(game.get("codex"), recent)
    if codex_matched:
        codex_text = "\n".join(f"- {e['title']}" + (f": {e['text']}" if e.get("text") else "")
                               for e in codex_matched)
        system += f"\n\nКОДЕКС МИРА (известные места и вещи):\n{codex_text}"
    if game.get("authors_note", "").strip():
        system += f"\n\nПРИОРИТЕТНАЯ ЗАМЕТКА АВТОРА (следуй неукоснительно): {game['authors_note'].strip()}"
    msgs: list[dict[str, str]] = [{"role": "system", "content": system}]
    for m in fresh:
        if m["role"] == "user":
            # в мультиплеере действие помечено автором — модель различает игроков
            prefix = f"{m['who']}: " if m.get("who") else ""
            msgs.append({"role": "user", "content": prefix + m["content"]})
        elif m["role"] == "assistant":
            msgs.append({"role": "assistant", "content": m["content"]})
        elif m["role"] == "companion":
            # действие спутника модель видит как факт сцены, а не свои слова
            name = m.get("name") or (game.get("companion") or {}).get("name", "Спутник")
            msgs.append({"role": "user", "content": f"[Спутник {name}]: {m['content']}"})
        elif m["role"] == "system_roll":
            # текст броска уже в скобках «[БРОСОК: …]» — второй раз не заворачиваем
            text = str(m.get("content", ""))
            msgs.append({"role": "user", "content": text if text.startswith("[БРОСОК:") else f"[БРОСОК: {text}]"})
    return pace.fit(game, msgs)


def _roll_d20(mod: int, mode: str = "", crit: bool = False) -> dict[str, Any]:
    """Бросок проверки: d20 с модификатором.

    Преимущество и помеха — два кубика, берём старший или младший. Правило
    критических (включается на партию): натуральная 20 на любом кубике —
    автоматический успех, натуральная 1 — автоматический провал.
    """
    die = random.randint(1, 20)
    dice = [die]
    if mode in DICE_MODES:
        dice = sorted((die, random.randint(1, 20)), reverse=True)   # старший первым
        die = dice[0] if mode == "advantage" else dice[1]
    mark = ""
    if crit:
        if 20 in dice:
            mark = "success"
        elif 1 in dice:
            mark = "fail"
    return {"die": die, "modifier": mod, "total": die + mod, "mode": mode if len(dice) > 1 else "",
            "dice": dice, "crit": mark}


def _roll_info(stat: str, decision: dict[str, Any], r: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Сведения о броске проверки (клиенту и в сейв) и его текст (в историю и модели)."""
    dc, mod = decision["dc"], r["modifier"]
    success = True if r["crit"] == "success" else False if r["crit"] == "fail" else r["total"] >= dc
    verdict = ("КРИТИЧЕСКИЙ УСПЕХ (натуральная 20)" if r["crit"] == "success"
               else "КРИТИЧЕСКИЙ ПРОВАЛ (натуральная 1)" if r["crit"] == "fail"
               else "УСПЕХ" if success else "ПРОВАЛ")
    how = {"advantage": "с преимуществом", "disadvantage": "с помехой"}.get(r["mode"], "")
    thrown = (f"На кубиках {r['dice'][0]} и {r['dice'][1]}, берём {r['die']}" if len(r["dice"]) > 1
              else f"На кубике {r['die']}")
    info = {"stat": STAT_RU[stat], "stat_key": stat, "mod": mod, "dc": dc,
            "die": r["die"], "total": r["total"], "success": success,
            "reason": decision.get("reason", ""), "mode": r["mode"], "dice": r["dice"], "crit": r["crit"]}
    text = (f"[БРОСОК: {STAT_RU[stat]}, сложность {dc}{', ' + how if how else ''}. "
            f"{thrown} {'+' if mod >= 0 else ''}{mod} = {r['total']} — {verdict}]")
    return info, text


def _check_roll(game: dict[str, Any], decision: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Проверка по решению судьи: преимущество или помеха — из решения,
    правило критических — из партии."""
    char = game["character"]
    stat = decision["stat"]
    mod = modifier(char["stats"][stat]) + _equip_bonus(char, stat)
    return _roll_info(stat, decision, _roll_d20(mod, decision.get("mode", ""), bool(game.get("dice_crit"))))


def _merge_messages(fresh: dict[str, Any] | None, base_len: int,
                    game_msgs: list[dict[str, Any]], old_swipes: list[str] | None = None) -> list[dict[str, Any]]:
    """Срез влива сообщений: правки игрока ниже границы генерации побеждают,
    сообщения самой генерации сохраняются. В swipe-режиме не даём вытолкнутому
    ответу вернуться, даже если диск за время генерации укоротили удалением
    (тогда старый ответ съезжает на границу среза)."""
    fm = ((fresh or {}).get("messages") or [])[:base_len]
    if old_swipes is not None and fm:
        last = fm[-1]
        if last.get("content") in old_swipes or (last.get("swipes") or None) == (old_swipes or None):
            fm = fm[:-1]
            return fm + game_msgs[base_len - 1:]
    return fm + game_msgs[base_len:]


def _merge_quests(game: dict[str, Any], fresh: dict[str, Any],
                  state: dict[str, Any] | None = None, *,
                  swipe_base: list[dict[str, Any]] | None = None) -> None:
    """Пустой список — тоже правка. Устаревший ответ не отменяет ручное изменение."""
    quests = fresh.get("quests")
    if not isinstance(quests, list):
        return
    initial = game["quests"] if swipe_base is None else swipe_base
    if quests == initial:
        return

    def key(q: dict[str, Any]) -> str:
        return str(q.get("title", "")).strip().lower()

    before = {key(q): q for q in initial}
    after = {key(q): q for q in quests}
    edited = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    if state and state.get("quest_updates"):
        state["quest_updates"] = [q for q in state["quest_updates"] if key(q) not in edited]
    if swipe_base is None:
        game["quests"] = quests
    else:
        # Уже откатили прошлый вариант. Переносим только изменения игрока за время
        # генерации, иначе квесты из отвергнутого варианта вернутся вместе с ними.
        game["quests"] = ([q for q in game["quests"] if key(q) not in edited]
                          + [q for q in quests if key(q) in edited])


def _set_interrupted(msg: dict[str, Any], on: bool) -> None:
    """Поставить/снять пометку «оборван» у ТЕКУЩЕГО варианта ответа мастера.

    Пометка живёт на варианте, а не на сообщении: после перегенерации обрывок
    остаётся одним из вариантов, и при возврате к нему стрелками она (вместе
    с «Продолжить», рассчитывающим весь текст) должна вернуться.
    interrupted — пометка текущего варианта (её читают клиент и экспорт),
    interrupted_swipes — номера оборванных вариантов.
    """
    swipes = msg.get("swipes") or []
    cur = msg.get("swipe_id")
    cur = (len(swipes) - 1 if swipes else 0) if cur is None else int(cur)
    cuts = [i for i in msg.get("interrupted_swipes") or []
            if 0 <= i < max(1, len(swipes)) and i != cur]
    if on:
        cuts.append(cur)
    if cuts:
        msg["interrupted_swipes"] = sorted(cuts)
        if cur in cuts:
            msg["interrupted"] = True
        else:
            msg.pop("interrupted", None)
    else:
        msg.pop("interrupted_swipes", None)
        msg.pop("interrupted", None)


def _cut_variants(old: dict[str, Any]) -> list[int]:
    """Номера оборванных вариантов, которые перегенерация уносит в новое
    сообщение: прежние варианты сохраняются — их пометки тоже."""
    if old.get("interrupted"):
        _set_interrupted(old, True)   # пометка могла достаться от сейва без списка вариантов
    return list(old.get("interrupted_swipes") or [])


def _cut_separator(text: str) -> str:
    """Чем приклеить дописанное к оборванному тексту: обрыв посреди фразы
    склеиваем пробелом (иначе разрыв слова станет новым абзацем)."""
    return "\n\n" if not text or text[-1] in ".!?…»\"" else " "


# ---------- кто ответил: пометка ветки на ответе мастера ----------
def _provider_variants(msg: dict[str, Any]) -> list[str]:
    """Кто написал каждый вариант ответа ("" — неизвестно), по порядку swipes.

    Пометка живёт на варианте: provider — текущего (его читают клиент и
    «Продолжить»), provider_swipes — всех; ответ без вариантов — один вариант.
    """
    swipes = msg.get("swipes") or [msg.get("content", "")]
    marks = list(msg.get("provider_swipes") or [])
    marks += [""] * (len(swipes) - len(marks))
    cur = msg.get("swipe_id")
    cur = (len(swipes) - 1 if swipes else 0) if cur is None else int(cur)
    if 0 <= cur < len(swipes):
        marks[cur] = msg.get("provider") or ""   # текущий вариант помечен полем provider
    return marks[:len(swipes)]


def _set_provider(msg: dict[str, Any], provider: str | None,
                  inherited: list[str] | None = None) -> None:
    """Пометить ТЕКУЩИЙ вариант ответа тем, кто его написал (local | external).

    provider None — пометки нет: неизвестно кто написал или текст дописала
    другая ветка. Перегенерация уносит прежние варианты в новое сообщение —
    inherited задаёт их пометки по порядку (без нового, последнего варианта).
    """
    swipes = msg.get("swipes") or []
    cur = msg.get("swipe_id")
    cur = (len(swipes) - 1 if swipes else 0) if cur is None else int(cur)
    marks = list(inherited) if inherited is not None else _provider_variants(msg)
    marks += [""] * (len(swipes) - len(marks))
    marks = marks[:len(swipes)]
    if 0 <= cur < len(marks):
        marks[cur] = provider if provider in ("local", "external") else ""
    if provider in ("local", "external"):
        msg["provider"] = provider
    else:
        msg.pop("provider", None)
    if marks and any(marks):
        msg["provider_swipes"] = marks
    else:
        msg.pop("provider_swipes", None)


def _continue_provider(msg: dict[str, Any], provider: str | None) -> None:
    """«Продолжить»: дописанное той же веткой пометку не меняет. Другая ветка —
    пометка снимается: текст получился смешанным, честной пометки у него нет."""
    if msg.get("provider") and msg.get("provider") != provider:
        _set_provider(msg, None)


def _cap_notice_sse(report: dict[str, Any]) -> str:
    """Событие notice: исчерпан дневной лимит внешнего API, до завтра отвечает
    локальная ветка. '' — не нужно: лимит не сработал или сегодня уже сообщали
    (usage.cap_notice следит, чтобы игрок получил уведомление один раз за день)."""
    if not report.get("capped"):
        return ""
    notice = usage.cap_notice()
    return _sse("notice", {"text": notice}) if notice else ""


@router.post("/api/games/{game_id}/turn")
async def turn(game_id: str, req: TurnReq, _swipe_mode: bool = False) -> StreamingResponse:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("mp"):
        raise HTTPException(400, "это многопользовательская партия — ход идёт раундами через /mp/action")
    if game.get("master_mode") == "human":
        raise HTTPException(400, "вы ведёте эту партию — опишите сцену (мастер-ход)")
    if not game.get("character"):
        raise HTTPException(400, "сначала создайте персонажа")
    action = req.action.strip()[:1000]
    if not action and not _swipe_mode:
        raise HTTPException(400, "пустое действие")
    base_len = len(game["messages"])  # для влива правок, сделанных во время генерации
    swipe_quests = game["quests"] if _swipe_mode else None

    async def stream() -> AsyncIterator[str]:
        clock = pace.Clock(game, "swipe" if _swipe_mode else "novel" if game.get("mode") == "novel" else "turn")
        clock.step("memory")

        def emit(event: str, data: dict) -> str:
            clock.event(event, data)
            return _sse(event, data)

        parts: list[str] = []                   # что мастер успел написать до сбоя
        old_swipes: list[str] | None = None
        new_msg: dict[str, Any] | None = None   # ответ мастера этого хода
        saved = False                           # ход уже в сейве целиком
        report: dict[str, Any] = {}             # кто ответил (заполняет chat_stream)

        memory: _ChronicleUpdate | None = None

        def merge_fresh(state: dict[str, Any] | None = None) -> None:
            """Влить прямые правки игрока, сделанные во время генерации (квесты/
            инвентарь/очки/заметка/спутник/откат), — ход их не затирает."""
            fresh = _load_for_merge(game, memory)
            if not fresh:
                return
            fchar = fresh.get("character") or {}
            # В свайпе лист уже откатил _rollback_state. С диска нужны лишь
            # ручные правки квестов, а не награды отвергнутого варианта.
            merge_keys: tuple[str, ...] = ()
            if old_swipes is None:
                merge_keys = ("inventory", "stat_points", "level", "max_hp",
                              "equipment", "pending_loot")
            for key in merge_keys:
                if key in fchar:
                    game["character"][key] = fchar[key]
            _merge_quests(game, fresh, state, swipe_base=swipe_quests)
            if fresh.get("authors_note") is not None:
                game["authors_note"] = fresh["authors_note"]
            for key in ("companion", "favorite", "status"):
                if key in fresh:
                    game[key] = fresh[key]
            # правки стоп-тем/памяти, сделанные во время генерации, не затираем
            for key in ("taboos", "memory_prompt", "chapter_size"):
                if key in fresh:
                    game[key] = fresh[key]
            # правки знаний мира, сделанные во время генерации, не затираем
            if isinstance(fresh.get("lore"), list):
                known = {str(e.get("title", "")).lower() for e in fresh["lore"] if isinstance(e, dict)}
                game["lore"] = list(fresh["lore"]) + [e for e in game.get("lore", [])
                                                     if str(e.get("title", "")).lower() not in known]
            game["messages"] = _merge_messages(fresh, base_len, game["messages"], old_swipes)

        def save_cut() -> bool:
            """Сбой посреди ответа: сохранить действие игрока и обрывок.

            Обрывок — обычное сообщение мастера с пометкой «оборван»: эффекты
            из него не извлекались, «Продолжить» рассчитает весь текст целиком,
            а state_before хранит состояние на момент записи. В swipe-режиме
            ничего не пишем — прежний ответ остаётся целым. Без единого токена
            ход не записывается вовсе (клиент вернёт действие в поле ввода).
            """
            nonlocal new_msg, saved
            text = "".join(parts).strip()
            if saved or old_swipes is not None or not text:
                return False
            try:
                if new_msg is not None:
                    # Отменить эффекты до чтения ручных правок, чтобы не затереть их снимком.
                    _rollback_state(game, new_msg)
                merge_fresh()
                if new_msg is None:
                    new_msg = {"role": "assistant", "content": text, "ts": _now()}
                    _set_provider(new_msg, report.get("provider"))   # видно, кто начал ответ
                    game["messages"].append(new_msg)
                _set_interrupted(new_msg, True)
                new_msg["state_before"] = _state_snapshot(game)
                storage.save(game)
            except Exception:  # noqa: BLE001 — сейв не записался: клиент покажет причину сбоя
                return False
            saved = True
            return True

        try:
            mode = game.get("mode", "classic")
            yield emit("phase", {"phase": "memory"})
            memory = await maybe_summarize(game)

            old_cuts: list[int] = []   # оборванные варианты заменяемого ответа
            if _swipe_mode:
                # свайп: убираем старый ответ из вида модели, его варианты сохраняем;
                # изменения состояния старого варианта откатываем — иначе опыт/урон
                # будут начислены повторно поверх уже применённых
                old = game["messages"].pop()
                _rollback_state(game, old)
                old_swipes = old.get("swipes") or [old["content"]]
                old_cuts = _cut_variants(old)
                old_marks = _provider_variants(old)   # кто написал прежние варианты
                # срез влива считаем ПОСЛЕ выталкивания: иначе свежий сейв вернёт
                # заменённый ответ в историю, и дубликаты накопятся (по одному на свайп)
                nonlocal base_len
                base_len = len(game["messages"])
                history = _history(game)
            else:
                history = _history(game, action)
                roll_info = None

                if mode == "novel":
                    # новелла: без судьи и кубиков — сразу повествование
                    game["messages"].append({"role": "user", "content": action, "ts": _now()})
                    history.append({"role": "user", "content": action})
                else:
                    yield emit("phase", {"phase": "judge"})
                    decision = await decide_check(history, action)
                    if decision.get("needs_check"):
                        roll_info, roll_text = _check_roll(game, decision)
                        game["messages"].append({"role": "user", "content": action, "ts": _now()})
                        game["messages"].append({"role": "system_roll", "content": roll_text,
                                                 "ts": _now(), "roll": roll_info})
                        yield emit("roll", roll_info)
                        history.append({"role": "user", "content": f"Действие: {action}\n{roll_text}"})
                    else:
                        game["messages"].append({"role": "user", "content": action, "ts": _now()})
                        history.append({"role": "user", "content": action})

            # спутник героя решает, что делает в ответ на происходящее
            # (свайп/перегенерация не запускают новое действие — только пересказ)
            companion = game.get("companion")
            if companion and not _swipe_mode:
                yield emit("phase", {"phase": "companion"})
                recent = "\n".join(m["content"][:400] for m in game["messages"][-4:])
                act = realm.reaction(game) or await companion_action(realm.brief(game, recent), companion)
                if act:
                    game["messages"].append({"role": "companion", "content": act,
                                             "ts": _now(), "name": companion["name"]})
                    yield emit("companion", {"name": companion["name"], "action": act})
                    # нарратив строится по той же истории: мастер видит факт сцены
                    history.append({"role": "user",
                                    "content": f"[Спутник {companion['name']}]: {act}"})

            yield emit("phase", {"phase": "narrate"})
            budget, sampler = pace.generation(game, LENGTH_TOKENS.get(game.get("length", "normal"), 650))
            async for chunk in llm.chat_stream(
                    history, max_tokens=budget,
                    temperature=sampler.get("temperature"),
                    top_p=sampler.get("top_p"), report=report, role="narrator"):
                parts.append(chunk)
                yield emit("token", {"text": chunk})

            narrative = "".join(parts).strip()
            yield emit("phase", {"phase": "settle"})
            state = await extract_state(narrative)
            if mode == "novel":
                clock.step("choices")
            choices = (await generate_choices(narrative, mode, game["setting"].get("name", ""))
                       if mode == "novel" else [])
            clock.step("save")
            # Между чтением правок, снимком для отката и записью нет ожиданий модели.
            merge_fresh(state)
            if old_swipes is not None:
                # вернуть сообщение с расширенным списком вариантов
                swipes = old_swipes + [narrative]
                new_msg = {"role": "assistant", "content": narrative, "ts": _now(),
                           "swipes": swipes, "swipe_id": len(swipes) - 1}
                if old_cuts:
                    new_msg["interrupted_swipes"] = old_cuts   # обрывок остался вариантом
                _set_provider(new_msg, report.get("provider"), inherited=old_marks)
            else:
                new_msg = {"role": "assistant", "content": narrative, "ts": _now()}
                _set_provider(new_msg, report.get("provider"))
            game["messages"].append(new_msg)
            # снапшот состояния ДО применения — для отката свайпами/перегенерацией
            new_msg["state_before"] = _state_snapshot(game)

            died, leveled_to = _apply_state_changes(game, state)
            new_npc_titles = _apply_npc_lore(game, state)
            _apply_codex(game, state)
            adventure.settle(game, state, narrative)

            # индикатор контекста
            ctx = _ctx_usage(game)

            _maybe_new_chapter(game, narrative)
            storage.save(game)
            saved = True
            # авто-портрет нового НПС (в фоне, без блокировки ответа)
            if new_npc_titles and config.auto_npc_portraits:
                _bg(_npc_portrait(game["id"], new_npc_titles[0]))
            yield emit("state", _public_state(game, scene_en=state.get("scene_en", ""), ctx=ctx,
                                              new_lore=new_npc_titles))
            if leveled_to:
                yield emit("levelup", {"level": leveled_to})
            if choices:
                yield emit("choices", {"choices": choices})
            if died:
                yield emit("death", {"name": game["character"].get("name", "Герой")})
            for d in await _check_achievements():
                yield emit("achievement", {"id": d["id"], "title": d["title"], "desc": d["desc"]})
            cap_event = _cap_notice_sse(report)   # ход зовёт на каждом ответе — текст уйдёт один раз за день
            if cap_event:
                yield cap_event
            yield emit("done", {"messages": len(game["messages"])})
        except (asyncio.CancelledError, GeneratorExit):
            # клиент ушёл посреди стрима (закрыл вкладку, уснул ноутбук): ответ
            # слать уже некому, но написанное до обрыва обязано попасть в сейв
            save_cut()
            raise
        except Exception as exc:  # noqa: BLE001 — LLMError и непредвиденное: после начала
            # стрима ошибку отдаём только событием, а написанное до сбоя — в сейв
            detail = str(exc) if isinstance(exc, LLMError) else f"непредвиденная ошибка: {exc}"
            if save_cut():
                # обрывок стал ходом в сейве — достижения пересчитываются по сейвам;
                # их сбой не должен глотать причину оборванного ответа
                try:
                    fresh = await _check_achievements()
                except Exception:  # noqa: BLE001
                    fresh = []
                for d in fresh:
                    yield emit("achievement", {"id": d["id"], "title": d["title"], "desc": d["desc"]})
                yield emit("error", {"detail": detail, "interrupted": True})
            else:
                yield emit("error", {"detail": detail})
        finally:
            clock.finish()

    return StreamingResponse(stream(), media_type="text/event-stream")


def _level_for_xp(xp: int) -> int:
    """Уровень по накопленному опыту: переход L→L+1 стоит 100*L xp (100/200/300...)."""
    level, spent = 1, 0
    while xp >= spent + 100 * level:
        spent += 100 * level
        level += 1
    return level


def _ch_id() -> str:
    """Короткий hex-id для глав/томов/записей кодекса/групп стоп-тем."""
    import uuid
    return uuid.uuid4().hex[:8]


def _now_ts() -> int:
    import time
    return int(time.time())


def _ensure_chapters(game: dict[str, Any]) -> list[dict[str, Any]]:
    """Список глав партии; если реплики мастера есть, а глав нет (партия начата до
    глав), создаём «Главу 1» на месте.

    Пустая партия (нет сообщений мастера) главы не имеет. Созданная глава
    попадает в сейв — сохранение делает вызывающий (обычный storage.save хода).
    """
    chapters = game["chapters"]
    has_master = any(m.get("role") == "assistant" for m in game.get("messages", []))
    if not chapters and has_master:
        chapters.append({"id": _ch_id(), "title": "Глава 1", "start": 0, "ts": _now_ts()})
    return chapters


def _maybe_new_chapter(game: dict[str, Any], last_narrative: str) -> None:
    """Закрыть главу при превышении размера и открыть новую на последнем ходе.

    Счётчик — сообщения мастера от начала активной главы. Заголовок — от модели
    (фолбэк «Глава N», имя догенерируется фоном). Вызывается после settle
    ДО storage.save хода — сейв делает вызывающий.
    """
    chapters = _ensure_chapters(game)
    if not chapters:
        return
    size = max(2, int(game.get("chapter_size", 8) or 8))
    last = game["messages"][-1] if game.get("messages") else None
    if not last or last.get("role") != "assistant":
        return
    active = chapters[-1]
    n_master = sum(1 for m in game["messages"][active["start"]:]
                   if m.get("role") == "assistant")
    if n_master < size:
        if not last.get("chapter"):
            last["chapter"] = active["id"]
        return
    new = {"id": _ch_id(), "title": f"Глава {len(chapters) + 1}",
           "start": len(game["messages"]) - 1, "ts": _now_ts()}
    chapters.append(new)
    last["chapter"] = new["id"]
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return  # в синхронном вызове оставляем «Глава N», не создавая корутину
    _bg(_name_chapter(game["id"], new["id"], last_narrative))


async def _name_chapter(game_id: str, chapter_id: str, narrative: str) -> None:
    """Фоновое имя главы от модели; сбой молчит (останется «Глава N»)."""
    try:
        title = await gm_chapter_title(narrative)
        if not title:
            return
        fresh = storage.load(game_id)
        if not fresh:
            return
        ch = next((c for c in fresh.get("chapters", []) if c["id"] == chapter_id), None)
        if not ch:
            return
        ch["title"] = title
        storage.save(fresh)
    except Exception:
        pass


def _equip_slots(level: int) -> int:
    """Открытых ячеек снаряжения: 3 на первом уровне, +1 за уровень, кап 6."""
    return min(6, 2 + max(1, int(level or 1)))


def _inventory_cap(char: dict[str, Any]) -> int:
    """Вместимость склада: 10 + положительный модификатор Силы."""
    str_val = int((char.get("stats") or {}).get("str", 10) or 10)
    return 10 + max(0, (str_val - 10) // 2)


def _equip_bonus(char: dict[str, Any], stat: str) -> int:
    """Суммарный бонус снаряжения к характеристике (для броска d20)."""
    return sum(int(e.get("mod", 0)) for e in (char.get("equipment") or [])
               if e.get("stat") == stat)


def _state_snapshot(game: dict[str, Any]) -> dict[str, Any]:
    """Снимок изменяемого состоянием игры ДО применения изменений ответа мастера."""
    import copy
    return {"xp": game.get("xp", 0), "adventure": adventure.snapshot(game),
            "character": copy.deepcopy(game.get("character")),
            "quests": copy.deepcopy(game.get("quests", []))}


def _rollback_state(game: dict[str, Any], msg: dict[str, Any]) -> None:
    """Откатить изменения состояния, принесённые конкретным ответом мастера.

    Снапшот хранится в самом сообщении (state_before): свайпы и перегенерации
    не должны накапливать опыт/урон от вариантов, которых не было в истории.
    Старые сообщения без снапшота не трогаем.
    """
    snap = msg.get("state_before")
    if not snap:
        return
    game["xp"] = snap.get("xp", 0)
    if snap.get("character") is not None:
        game["character"] = snap["character"]
    game["quests"] = snap.get("quests", [])
    if "adventure" in snap:
        adventure.restore(game, snap["adventure"])
    if "team_sheets" in snap:
        from .team import restore_sheets
        restore_sheets(game, snap)


def _apply_state_changes(game: dict[str, Any], state: dict[str, Any]) -> tuple[bool, int]:
    """Применить изменения состояния из ответа мастера (одиночный ход и раунд мультиплеера).

    Числовой лист ведётся только у главного героя (хозяина партии). Возвращает
    (герой_умер, новый_уровень_или_0).
    """
    mode = game.get("mode", "classic")
    char = game["character"]
    died, leveled_to = False, 0
    if mode != "novel":
        char["hp"] = max(0, min(char["max_hp"], char["hp"] + _int(state.get("hp_change", 0))))
        died = char["hp"] <= 0  # смерть фиксируем ДО хила уровня
        game["xp"] = game.get("xp", 0) + _int(state.get("xp_award", 0))
        # прокачка: новый уровень даёт +3 к пределу HP и очко характеристики
        new_level = _level_for_xp(game["xp"])
        old_level = int(char.get("level") or 1)
        if new_level > old_level:
            gained = new_level - old_level
            char["level"] = new_level
            char["max_hp"] = min(60, int(char["max_hp"]) + 3 * gained)
            if not died:  # хил уровня не маскирует смерть в тот же ход
                char["hp"] = min(char["max_hp"], int(char["hp"]) + 3 * gained)
            char["stat_points"] = int(char.get("stat_points") or 0) + gained
            leveled_to = new_level
    char["gold"] = max(0, char["gold"] + _int(state.get("gold_change", 0)))
    inv = char.get("inventory", [])
    for raw in state.get("inventory_remove", []):
        item = str(raw).strip()[:60]
        if item in inv:
            inv.remove(item)
        elif item in (char.get("pending_loot") or []):  # не разобран — убираем из находок
            char["pending_loot"] = [x for x in char["pending_loot"] if x != item]
    # новые предметы мастер кладёт в «находки» — герой берёт только то, что
    # игрок решил взять (кнопки в листе героя); дубликаты не копим, имя
    # нормализуем сразу: иначе loot/resolve его не сматчит
    pending = char.setdefault("pending_loot", [])
    for raw in state.get("inventory_add", []):
        item = str(raw).strip()[:60]
        if item and item not in inv and item not in pending and len(pending) < 10:
            pending.append(item)
    for q in state.get("quest_updates", []):
        title = str(q.get("title", "")).strip()
        if not title:
            continue
        found = next((x for x in game["quests"] if x["title"].lower() == title.lower()), None)
        if found:
            found["status"] = q.get("status", found["status"])
            found["note"] = q.get("note", found.get("note", ""))
        else:
            game["quests"].append({"title": title, "status": q.get("status", "active"),
                                   "note": q.get("note", "")})
    return died, leveled_to


def _apply_npc_lore(game: dict[str, Any], state: dict[str, Any]) -> list[str]:
    """НПС из нарратива -> знания мира (авто-лор). Возвращает новых."""
    new_npc_titles: list[str] = []
    # спутник уже описан у мастера и имеет свой якорь; запись знаний на него заводила
    # второй, чужой якорь — на картинке оказывались двое «Берт» (Nemotron писал спутницу
    # в npc_updates каждый ход)
    heroes = [game.get("character"), game.get("companion")]
    heroes.extend(p.get("hero") for p in (game.get("mp") or {}).get("players", []))
    own_names = {hero["name"].strip().casefold() for hero in heroes if hero and hero.get("name")}
    for npc in state.get("npc_updates", []) or []:
        name = str(npc.get("name", "")).strip()[:60]
        note = str(npc.get("note", "")).strip()[:300]
        if not name or name.casefold() in own_names:
            continue
        lore = game["lore"]
        # модель часто пишет «Имя, роль»: заголовком оставляем только имя,
        # роль уходит в описание, а ключами становятся и имя, и роль по словам
        title, role = _split_npc_title(name)
        if title.casefold() in own_names:
            continue
        if note and role and role.lower() not in note.lower():
            note = (role[:1].upper() + role[1:] + ". " + note).strip()[:400]
        found = next((e for e in lore if e["title"].lower() == title.lower()), None)
        if found:
            if note and len(note) > len(found.get("content", "")):
                found["content"] = note
            continue
        lore.append({"title": title, "keywords": _lore_keywords(title, [role] if role else []),
                     "content": note or role, "enabled": True})
        new_npc_titles.append(title)
    return new_npc_titles


def _apply_codex(game: dict[str, Any], state: dict[str, Any]) -> list[str]:
    """Локации и предметы мира из нарратива -> кодекс (авто-энциклопедия).

    НПС остаются в знаниях мира (lore); кодекс хранит места и вещи. Новые
    записи получают first_chapter активной главы. Возвращает новые заголовки.
    """
    new_titles: list[str] = []
    codex = game["codex"]
    if len(codex) >= 40:
        return new_titles
    chapters = game.get("chapters") or []
    active = chapters[-1]["id"] if chapters else ""
    known = {str(e.get("title", "")).lower() for e in codex}
    hero_inv = {str(i).lower() for i in (game.get("character") or {}).get("inventory", [])}
    for key, kind in (("locations", "location"), ("items", "item")):
        for raw in state.get(key) or []:
            title = str(raw).strip()[:60].rstrip(".,;")
            if not title or title.lower() in known or title.lower() in hero_inv:
                continue
            codex.append({"id": _ch_id(), "kind": kind, "title": title,
                          "text": "", "first_chapter": active, "source": "auto"})
            known.add(title.lower())
            new_titles.append(title)
            if len(codex) >= 40:
                return new_titles
    return new_titles


def _match_codex(codex: list[dict] | None, recent_text: str, limit: int = 6) -> list[dict]:
    """Подобрать записи кодекса: заголовок (по границам слов, с окончаниями) есть в последних событиях."""
    index = WordIndex(recent_text)
    out: list[dict] = []
    for e in codex or []:
        if len(out) >= limit:
            break
        if index.has(e.get("title") or ""):   # без заголовка запись не находится
            out.append(e)
    return out


def _now() -> str:
    import datetime
    return datetime.datetime.now().isoformat(timespec="seconds")


def _public_state(game: dict[str, Any], scene_en: str = "", ctx: dict | None = None,
                   new_lore: list[str] | None = None) -> dict[str, Any]:
    return {
        "character": game["character"], "quests": game.get("quests", []),
        "xp": game.get("xp", 0), "scene_en": scene_en, "companion": game.get("companion"),
        "ctx": ctx or _ctx_usage(game), "lore": game.get("lore", []), "new_lore": new_lore or [],
    }


_BG_TASKS: set = set()


def _bg(coro) -> None:
    """Запустить фоновую задачу, удерживая ссылку (иначе GC её съест)."""
    task = asyncio.create_task(coro)
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)


def _ctx_usage(game: dict[str, Any]) -> dict[str, int]:
    """Оценка заполнения контекста LLM (токены грубо ~3 символа)."""
    hist = _history(game)
    used = sum(estimate_tokens(m["content"]) for m in hist)
    return {"used": used, "max": pace.window(game)}


async def _npc_portrait(game_id: str, npc_name: str) -> None:
    """Фоновая генерация портрета НПС и прикрепление к записи знаний мира."""
    try:
        game = storage.load(game_id)
        entry = next((e for e in game.get("lore", []) if e["title"] == npc_name), None)
        if not entry or entry.get("portrait"):
            return
        # описание-якорь НПС сочиняется один раз и хранится в записи; нет его (мастер не
        # смог) — как раньше, переводчик описывает запись целиком
        anchor = await anchors.ensure_anchor(game, "npc", npc_name)
        setting = game["setting"].get("name", "")
        if anchor:
            prompt = f"fantasy portrait of a recurring character: {anchors.sentence(anchor)}" + (f". {setting}" if setting else "")
        else:
            prompt = "fantasy portrait of a character, " + await translate_scene(
                f"character portrait, {npc_name}: {entry.get('content', '')}")
        meta = await images.generate(game_id, prompt, mode="npc", kind="npc",
                                     label=f"портрет НПС: {npc_name}")
        # генерация шла долго: сейв мог измениться параллельным ходом —
        # перечитываем и вписываем ТОЛЬКО портрет, не затирая чужие изменения
        fresh = storage.load(game_id)
        if not fresh:
            return
        target = next((e for e in fresh.get("lore", []) if e["title"] == npc_name), None)
        if not target or target.get("portrait"):
            return
        target["portrait"] = meta["file"]
        storage.save(fresh)
    except Exception:
        pass  # портрет — не критично


class TurnReq(BaseModel):
    action: str


# ---------- перегенерация последнего ответа (сохраняет варианты-свайпы) ----------
@router.post("/api/games/{game_id}/regenerate")
async def regenerate(game_id: str) -> StreamingResponse:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("mp"):
        raise HTTPException(400, "в многопользовательской партии свайпы и перегенерации отключены")
    if not game["messages"]:
        raise HTTPException(400, "нечего перегенерировать")
    last = game["messages"][-1]
    if last["role"] == "assistant":
        # свайп: старый текст уйдёт в варианты, сгенерируется альтернатива
        if game.get("master_mode") == "human":
            return await master_turn(game_id, MasterTurnReq(scene=""), _swipe_mode=True)
        return await turn(game_id, TurnReq(action=""), _swipe_mode=True)
    while game["messages"] and game["messages"][-1]["role"] != "user":
        dropped = game["messages"].pop()
        _rollback_state(game, dropped)  # снять изменения состояния убираемых ответов
    if not game["messages"]:
        raise HTTPException(400, "нечего перегенерировать")
    if game.get("master_mode") == "human":
        raise HTTPException(400, "в этой партии отвечает герой — перегенерируется его реплика")
    # ход убираем тоже: turn() добавит его заново — иначе сообщение задвоится
    action_text = game["messages"].pop()["content"]
    return await turn(game_id, TurnReq(action=action_text))


def _last_user_text(game: dict[str, Any]) -> str:
    for m in reversed(game["messages"]):
        if m["role"] == "user":
            return m["content"]
    return ""


@router.post("/api/games/{game_id}/swipe/{n}")
async def swipe(game_id: str, n: int) -> dict[str, Any]:
    """Переключить последний ответ мастера на вариант n (0-based)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("mp"):
        raise HTTPException(400, "в многопользовательской партии свайпы отключены")
    if not game["messages"]:
        raise HTTPException(404, "партия не найдена")
    last = game["messages"][-1]
    swipes = last.get("swipes") or []
    if last["role"] != "assistant" or not swipes:
        raise HTTPException(400, "нет вариантов — сначала перегенерируйте ответ")
    if not (0 <= n < len(swipes)):
        raise HTTPException(404, f"вариант {n} из {len(swipes)} не существует")
    marks = _provider_variants(last)   # кто написал каждый вариант — до переключения
    from .fates import select_variant
    select_variant(game, n)
    last = game["messages"][-1]
    last["content"] = swipes[n]
    last["swipe_id"] = n
    # обрывок — один из вариантов: вместе с ним возвращается и пометка
    if n in (last.get("interrupted_swipes") or []):
        last["interrupted"] = True
    else:
        last.pop("interrupted", None)
    _set_provider(last, marks[n])      # и пометка того, кто написал этот вариант
    storage.save(game)
    return {"swipe_id": n, "total": len(swipes), "content": last["content"]}

# ---------- Продолжить (нарратив обрезался) ----------
@router.post("/api/games/{game_id}/continue")
async def continue_turn(game_id: str) -> StreamingResponse:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("mp"):
        raise HTTPException(400, "в многопользовательской партии продолжение отключено")
    if game.get("master_mode") == "human":
        raise HTTPException(400, "в этой партии говорит герой — попросите его иначе через новую сцену или перегенерируйте ответ")
    if not game["messages"] or game["messages"][-1]["role"] != "assistant":
        raise HTTPException(400, "продолжать можно только ответ мастера")

    async def stream() -> AsyncIterator[str]:
        clock = pace.Clock(game, "continue")
        clock.step("memory")

        def emit(event: str, data: dict) -> str:
            clock.event(event, data)
            return _sse(event, data)

        parts: list[str] = []      # дописанное: при сбое оно остаётся в сейве
        kept = False               # дописанное уже записано в сейв
        creport: dict[str, Any] = {}   # ветка, которая дописывала (заполняет chat_stream)
        memory: _ChronicleUpdate | None = None

        def merge_fresh(state: dict[str, Any] | None = None, *, read_quests: bool = True) -> None:
            """Влить правки игрока, сделанные за время стрима: продолжение
            дописывается в СВЕЖУЮ версию последней реплики (срез сообщений из
            /turn здесь неприменим — новое сообщение не создаётся, а срез по
            базе затирал бы только что дописанный текст)."""
            fresh = _load_for_merge(game, memory)
            if not fresh:
                return
            fchar = fresh.get("character") or {}
            for key in ("inventory", "stat_points", "level", "max_hp", "equipment", "pending_loot"):
                if key in fchar:
                    game["character"][key] = fchar[key]
            if read_quests:
                _merge_quests(game, fresh, state)
            if fresh.get("authors_note") is not None:
                game["authors_note"] = fresh["authors_note"]
            for key in ("companion", "favorite", "status", "taboos", "memory_prompt", "chapter_size"):
                if key in fresh:
                    game[key] = fresh[key]
            if isinstance(fresh.get("lore"), list):
                known = {str(e.get("title", "")).lower() for e in fresh["lore"] if isinstance(e, dict)}
                game["lore"] = list(fresh["lore"]) + [e for e in game.get("lore", [])
                                                     if str(e.get("title", "")).lower() not in known]
            fmsgs = fresh.get("messages") or []
            if fmsgs and fmsgs[-1].get("role") == "assistant":
                # правки игрока выше + его же правка последней реплики — к ней и допишем
                game["messages"] = fmsgs
            # последнюю реплику удалили/заменили за время стрима: остаёмся на своей

        def save_cut() -> bool:
            """Сбой посреди дописывания: написанное остаётся в сейве с пометкой «оборван»."""
            nonlocal kept
            text = "".join(parts).strip()
            if kept or not text:
                return False
            merge_fresh()
            last = game["messages"][-1]
            if last.get("interrupted"):
                # оборванное сообщение так и осталось оборванным: эффекты всего
                # текста по-прежнему не извлечены — их рассчитает следующий «Продолжить»
                last["content"] = last["content"].rstrip() + _cut_separator(last["content"]) + text
            else:
                # обычный ответ уже учтён в состоянии (урон и опыт начислены ходом):
                # пометить дописанное на нём нельзя — «Продолжить» применил бы
                # эффекты ответа второй раз. Дописанное становится отдельным
                # оборванным сообщением.
                cut = {"role": "assistant", "content": text, "ts": _now()}
                _set_interrupted(cut, True)
                _set_provider(cut, creport.get("provider"))
                game["messages"].append(cut)
                cut["state_before"] = _state_snapshot(game)
            storage.save(game)
            kept = True
            return True

        try:
            fail: str | None = None   # сбой стрима; написанное до него — в сейве
            try:
                memory = await maybe_summarize(game)
                history = _history(game)  # заканчивается сообщением мастера
                clock.step("narrate")
                budget = max(200, pace.generation(game, LENGTH_TOKENS.get(game.get("length", "normal"), 650))[0] // 2)
                async for chunk in llm.chat_stream(history, max_tokens=budget, report=creport, role="narrator"):
                    parts.append(chunk)
                    yield emit("token", {"text": chunk})
            except (asyncio.CancelledError, GeneratorExit):
                save_cut()   # клиент ушёл посреди стрима — дописанное не теряется
                raise
            except Exception as exc:  # noqa: BLE001 — после заголовков HTTP ошибку отдаём только событием
                fail = str(exc) if isinstance(exc, LLMError) else f"сбой продолжения: {exc}"

            text = "".join(parts).strip()
            if fail:
                if save_cut():
                    yield emit("error", {"detail": fail, "interrupted": True})
                else:
                    yield emit("error", {"detail": fail})   # мастер не ответил вовсе: ничего не меняется
                return
            if not text:
                yield emit("state", _public_state(game))
                cap_event = _cap_notice_sse(creport)
                if cap_event:
                    yield cap_event
                yield emit("done", {"continued": True})
                return

            clock.step("settle")
            merge_fresh(read_quests=False)  # исходные квесты нужны для сравнения после итогов
            base = game["messages"][-1]
            if base.get("interrupted"):
                # оборванный ответ дописан: пометка снимается, а состояние (урон,
                # опыт, находки, квесты) извлекается из ВСЕГО текста — обрывок
                # вместе с дописанным: из обрывка до сих пор ничего не применено
                full = base["content"].rstrip() + _cut_separator(base["content"]) + text
                state = await extract_state(full)
                merge_fresh(state)
                last = game["messages"][-1]
                last["content"] = last["content"].rstrip() + _cut_separator(last["content"]) + text
                _set_interrupted(last, False)
                _continue_provider(last, creport.get("provider"))   # другая ветка дописывала — снимет
                # ничего из этого текста ещё не применено: снимок — состояние до его эффектов
                last["state_before"] = _state_snapshot(game)
                died, leveled_to = _apply_state_changes(game, state)
                new_npc_titles = _apply_npc_lore(game, state)
                _apply_codex(game, state)
                adventure.settle(game, state, full)
                _maybe_new_chapter(game, last["content"])
                storage.save(game)
                kept = True
                if new_npc_titles and config.auto_npc_portraits:
                    _bg(_npc_portrait(game_id, new_npc_titles[0]))
                yield emit("state", _public_state(game, scene_en=state.get("scene_en", ""),
                                                  ctx=_ctx_usage(game), new_lore=new_npc_titles))
                if leveled_to:
                    yield emit("levelup", {"level": leveled_to})
                if died:
                    yield emit("death", {"name": game["character"].get("name", "Герой")})
                cap_event = _cap_notice_sse(creport)
                if cap_event:
                    yield cap_event
                yield emit("done", {"continued": True})
                return

            # обычный ответ: дописанное учитывается само по себе (ответ уже применён ходом).
            # Извлечение — до влива правок и правки текста: до записи сейва не остаётся
            # окна, в котором отмены клиента могли бы застать полудописанную реплику
            state = await extract_state(text)
            merge_fresh()
            last = game["messages"][-1]
            last["content"] = (last["content"].rstrip() + "\n\n" + text)
            _continue_provider(last, creport.get("provider"))
            char = game["character"]
            if game.get("mode", "classic") != "novel":
                char["hp"] = max(0, min(char["max_hp"], char["hp"] + _int(state.get("hp_change", 0))))
            char["gold"] = max(0, char["gold"] + _int(state.get("gold_change", 0)))
            # находки продолжения — туда же, куда обычного хода: в pending
            pending = char.setdefault("pending_loot", [])
            for item in state.get("inventory_add", []):
                s = str(item).strip()[:60]
                if s and s not in char.get("inventory", []) and s not in pending \
                        and len(pending) < 10:
                    pending.append(s)
            died = False
            leveled_to = 0
            if game.get("mode", "classic") != "novel":
                # продолжение тоже приносит опыт и может поднять уровень
                game["xp"] = game.get("xp", 0) + _int(state.get("xp_award", 0))
                new_level = _level_for_xp(game["xp"])
                old_level = int(char.get("level") or 1)
                died = char["hp"] <= 0     # смерть фиксируем ДО хила уровня
                if new_level > old_level:
                    gained = new_level - old_level
                    char["level"] = new_level
                    char["max_hp"] = min(60, int(char["max_hp"]) + 3 * gained)
                    if not died:            # мёртвого хил уровня не поднимает (как в ходе)
                        char["hp"] = min(char["max_hp"], int(char["hp"]) + 3 * gained)
                    char["stat_points"] = int(char.get("stat_points") or 0) + gained
                    leveled_to = new_level
            adventure.settle(game, state, text)
            storage.save(game)
            kept = True
            if leveled_to:
                yield emit("levelup", {"level": leveled_to})
            yield emit("state", _public_state(game))
            if died:
                yield emit("death", {"name": char.get("name", "Герой")})
            cap_event = _cap_notice_sse(creport)
            if cap_event:
                yield cap_event
            yield emit("done", {"continued": True})
        except (asyncio.CancelledError, GeneratorExit):
            save_cut()   # клиент ушёл во время расчёта итогов — дописанное не теряется
            raise
        except Exception as exc:   # после заголовков HTTP ошибку отдаём только событием
            # сбой в итогах продолжения: дописанное всё равно остаётся в сейве
            if save_cut():
                yield emit("error", {"detail": f"сбой продолжения: {exc}", "interrupted": True})
            else:
                yield emit("error", {"detail": f"сбой продолжения: {exc}"})
        finally:
            clock.finish()

    return StreamingResponse(stream(), media_type="text/event-stream")

# ---------- Мастер-ход: партию ведёт человек, ИИ отыгрывает героя ----------
class MasterTurnReq(BaseModel):
    scene: str = ""


@router.post("/api/games/{game_id}/master-turn")
async def master_turn(game_id: str, req: MasterTurnReq, _swipe_mode: bool = False) -> StreamingResponse:
    """Ход игрока-мастера: сцена человека -> реакция ИИ-героя -> состояние.

    Роли не меняются, переворачивается их смысл: сцена — user с who=Мастер,
    реплика героя — assistant с who=имя героя (свайпы/регенерация работают).
    _swipe_mode (из /regenerate): сцена уже в истории — только новая реплика.
    """
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("master_mode") != "human":
        raise HTTPException(400, "эту партию ведёт нейросеть — обычный ход в поле действия")
    if game.get("mp"):
        raise HTTPException(400, "в мультиплеере мастер-ход пока недоступен")
    if not game.get("character"):
        raise HTTPException(400, "сначала создайте героя — им будет играть ИИ")
    scene = req.scene.strip()
    swipe_quests = game["quests"] if _swipe_mode else None
    old_swipes: list[str] | None = None
    old_cuts: list[int] = []   # оборванные варианты заменяемой реплики
    if _swipe_mode:
        if not game["messages"] or game["messages"][-1].get("role") != "assistant":
            raise HTTPException(400, "нечего перегенерировать")
        # пролог до первого мастера-хода перегенерировать нечем — нет сцены
        if not any(x.get("role") == "user" and x.get("who") == "Мастер"
                   for x in game["messages"][:-1]):
            raise HTTPException(400, "нечего перегенерировать")
        old = game["messages"].pop()
        _rollback_state(game, old)
        old_swipes = old.get("swipes") or [old["content"]]
        old_cuts = _cut_variants(old)
    elif not scene:
        raise HTTPException(400, "пустая сцена")
    base_len = len(game["messages"])  # для влива правок, сделанных во время генерации

    def _merge_fresh(g: dict[str, Any], state: dict[str, Any] | None = None) -> None:
        """Влить прямые правки игрока (находки/квесты/заметка/лор), сделанные,
        пока герой думал — ход их не затирает (паттерн одиночного /turn).
        При смене варианта лист уже восстановлен. В квесты переносим только ручные правки."""
        fresh = _load_for_merge(g, None)
        if not fresh:
            return
        if not _swipe_mode:
            fchar = fresh.get("character") or {}
            for key in ("inventory", "stat_points", "level", "max_hp", "equipment", "pending_loot"):
                if key in fchar:
                    g["character"][key] = fchar[key]
        _merge_quests(g, fresh, state, swipe_base=swipe_quests)
        if fresh.get("authors_note") is not None:
            g["authors_note"] = fresh["authors_note"]
        for key in ("companion", "favorite", "status"):
            if key in fresh:
                g[key] = fresh[key]
        for key in ("taboos", "memory_prompt", "chapter_size"):
            if key in fresh:
                g[key] = fresh[key]
        if isinstance(fresh.get("lore"), list):
            known = {str(e.get("title", "")).lower() for e in fresh["lore"] if isinstance(e, dict)}
            g["lore"] = list(fresh["lore"]) + [e for e in g.get("lore", [])
                                               if str(e.get("title", "")).lower() not in known]
        g["messages"] = _merge_messages(fresh, base_len, g["messages"], old_swipes)

    async def stream() -> AsyncIterator[str]:
        clock = pace.Clock(game, "master")
        clock.step("memory")

        def emit(event: str, data: dict) -> str:
            clock.event(event, data)
            return _sse(event, data)

        hero_msg: dict[str, Any] | None = None   # реплика ИИ-героя этого хода
        saved = False                            # ход уже в сейве целиком

        def save_cut() -> bool:
            """Сбой после реплики героя: сцена и реплика остаются в сейве, реплика —
            с пометкой «оборван» (её итоги не подведены). В swipe-режиме ничего не
            пишем — прежняя реплика остаётся целой. Без реплики ход не записывается."""
            nonlocal saved
            if saved or _swipe_mode or hero_msg is None:
                return False
            try:
                _rollback_state(game, hero_msg)   # итоги могли подвестись частично — отматываем
                _merge_fresh(game)
                _set_interrupted(hero_msg, True)
                hero_msg["state_before"] = _state_snapshot(game)
                storage.save(game)
            except Exception:  # noqa: BLE001 — сейв не записался: клиент покажет причину сбоя
                return False
            saved = True
            return True

        try:
            if not _swipe_mode:
                yield emit("phase", {"phase": "master"})
                game["messages"].append({"role": "user", "content": scene[:4000],
                                         "ts": _now(), "who": "Мастер"})
            # герой отвечает на происходящее: свежая история целиком — он
            # помнит контекст лучше, чем по четырём последним сообщениям
            yield emit("phase", {"phase": "hero"})
            recent = "\n".join(f"{('Мастер' if x.get('who') == 'Мастер' else x.get('who') or 'Герой') if x.get('role') in ('user', 'assistant') else 'История'}: {x['content'][:400]}"
                               for x in game["messages"][-12:])
            action = await pc_reply(game["character"], recent,
                                    game.get("authors_note", ""))
            if not action:
                # модель промолчала: сцену оставляем (правки не теряем), герой
                # «замер» — можно перегенерировать
                _merge_fresh(game)
                storage.save(game)
                yield emit("error", {"detail": "герой не ответил — попробуйте ещё раз или переформулируйте сцену"})
                yield emit("done", {"messages": len(game["messages"])})
                return
            hero_name = game["character"].get("name", "Герой")
            if old_swipes is not None:
                swipes = old_swipes + [action]
                hero_msg = {"role": "assistant", "content": action, "ts": _now(),
                            "who": hero_name, "swipes": swipes, "swipe_id": len(swipes) - 1}
                if old_cuts:
                    hero_msg["interrupted_swipes"] = old_cuts   # обрывок остался вариантом
            else:
                hero_msg = {"role": "assistant", "content": action, "ts": _now(),
                            "who": hero_name}
            game["messages"].append(hero_msg)
            yield emit("hero", {"name": hero_name, "action": action})

            # спутник героя отыгрывает свой ход (если есть) — как в обычном ходу
            companion = game.get("companion")
            if companion and not _swipe_mode:
                yield emit("phase", {"phase": "companion"})
                comp_recent = "\n".join(m["content"][:400] for m in game["messages"][-4:])
                comp_act = realm.reaction(game) or await companion_action(realm.brief(game, comp_recent), companion)
                if comp_act:
                    game["messages"].append({"role": "companion", "content": comp_act,
                                             "ts": _now(), "name": companion["name"]})
                    yield emit("companion", {"name": companion["name"], "action": comp_act})

            # состояние из сцены и действия героя (находки/урон/квесты)
            yield emit("phase", {"phase": "settle"})
            scene_text = scene
            if _swipe_mode:
                # сцена уже в истории — берём последний ход мастера-человека
                scene_text = next((x["content"] for x in reversed(game["messages"])
                                   if x.get("role") == "user" and x.get("who") == "Мастер"), "")
            state = await extract_state(scene_text + "\n" + action)
            _merge_fresh(game, state)
            hero_msg["state_before"] = _state_snapshot(game)
            died, leveled_to = _apply_state_changes(game, state)
            new_npc_titles = _apply_npc_lore(game, state)
            _apply_codex(game, state)
            adventure.settle(game, state, scene_text + "\n" + action)
            ctx = _ctx_usage(game)
            _maybe_new_chapter(game, action)
            storage.save(game)
            saved = True
            if new_npc_titles and config.auto_npc_portraits:
                _bg(_npc_portrait(game_id, new_npc_titles[0]))
            yield emit("state", _public_state(game, scene_en=state.get("scene_en", ""),
                                              ctx=ctx, new_lore=new_npc_titles))
            if leveled_to:
                yield emit("levelup", {"level": leveled_to})
            if died:
                yield emit("death", {"name": hero_name})
            for d in await _check_achievements():
                yield emit("achievement", {"id": d["id"], "title": d["title"], "desc": d["desc"]})
            yield emit("done", {"messages": len(game["messages"])})
        except (asyncio.CancelledError, GeneratorExit):
            # клиент ушёл посреди хода: ответ слать некому, сцена и реплика — в сейв
            save_cut()
            raise
        except Exception as exc:  # noqa: BLE001 — LLMError и непредвиденное
            detail = str(exc) if isinstance(exc, LLMError) else f"непредвиденная ошибка: {exc}"
            if save_cut():
                yield emit("error", {"detail": detail, "interrupted": True})
            else:
                yield emit("error", {"detail": detail})
        finally:
            clock.finish()

    return StreamingResponse(stream(), media_type="text/event-stream")
