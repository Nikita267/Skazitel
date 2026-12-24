"""Описание-якорь внешности: короткое устойчивое описание персонажа для художника.

У героя, спутника и записи НПС (знания мира) — поле anchor: на английском, не длиннее
ANCHOR_MAX знаков. Новый герой получает якорь от генератора героя; у остальных его
сочиняет мастер один раз — при первой картинке, где персонаж нужен, — и якорь
сохраняется в сейв. Якорь подставляется в промпт каждой сцены и портрета, поэтому
герой на картинках узнаваем на любом движке. Сбой модели не мешает картинке: она
рисуется по-старому, без якоря.
"""
from __future__ import annotations

import asyncio
from typing import Any

from . import storage
from .gm import ANCHOR_MAX, WordIndex, clean_anchor
from .llm import llm
from .prompts import get_parts, render

ANCHOR_TOKENS = 400   # запас мастеру: сам ответ — 30–50 токенов, но модель с рассуждениями (<think>)
                      # сперва думает и на малом лимите падает (живой замер 24.12.2026; см. TRANSLATE_TOKENS в gm.py)

# переводчику сцены: кто в кадре и как он выглядит
CAST_NOTE = "Постоянные персонажи сцены (внешность у каждого неизменна — опиши в промпте точно так, без имён): "
# готовый промпт заканчивается якорями дословно — вдруг переводчик их переиначит
CAST_HEAD = "Recurring characters, same appearance as always: "



def mentioned(text: str, name: str) -> bool:
    """Имя названо в тексте — по формам слов: «Ларисой» находит Ларису, «Листва» не выдаёт Лиса."""
    name = str(name or "").strip()
    return bool(name) and WordIndex(text).has(name)


def _holder(game: dict[str, Any], who: str, name: str = "") -> dict[str, Any] | None:
    """Где живёт якорь: лист героя, спутник или запись знаний мира по заголовку."""
    if who == "hero":
        return game.get("character") or None
    if who == "companion":
        return game.get("companion") or None
    if who == "npc":
        return next((e for e in game.get("lore", []) if e.get("title") == name), None)
    return None


def holder(game: dict[str, Any], who: str, name: str = "") -> dict[str, Any] | None:
    """Публичный доступ к тому же (эндпоинт проверяет, есть ли такой персонаж)."""
    return _holder(game, who, name)


def _who(game: dict[str, Any], who: str, name: str = "") -> dict[str, str]:
    """Что известно мастеру о персонаже, кроме внешности, которую он сочиняет."""
    setting = (game.get("setting") or {}).get("name", "")
    if who == "npc":
        e = _holder(game, who, name) or {}
        return {"kind": who, "name": name, "title": name,
                "content": str(e.get("content", ""))[:400], "setting": setting}
    c = _holder(game, who, name) or {}
    info = {"kind": who, "name": str(c.get("name", "")), "setting": setting,
            "appearance": str(c.get("appearance", ""))[:400],
            "personality": str(c.get("personality", ""))[:400]}
    if who == "hero":
        info["race"] = str(c.get("race", ""))
        info["class"] = str(c.get("class", ""))
    return info


def _card(who: dict[str, str]) -> str:
    """Карточка персонажа для мастера: только известное."""
    rows = (("Имя", who.get("name")), ("Раса", who.get("race")), ("Класс", who.get("class")),
            ("Внешность", who.get("appearance")), ("Характер", who.get("personality")),
            ("Кто такой", who.get("content")), ("Мир", who.get("setting")))
    return "\n".join(f"{k}: {v}" for k, v in rows if v)


def anchor_messages(who: dict[str, str]) -> list[dict[str, str]]:
    parts = get_parts("anchor")
    return [{"role": "system", "content": parts["system"]},
            {"role": "user", "content": render(parts["user"], who=_card(who))}]


async def generate_anchor(who: dict[str, str]) -> str:
    """Попросить мастера описание-якорь; "" — не ответил или ответил пустым.

    Как и другие обёртки gm.py, глотает сбои модели: якорь — украшение картинки,
    а не условие хода. Рассуждения не просим (reasoning=False): живой замер 24.12.2026 —
    думающий мастер на карточке НПС израсходовал весь запас на <think>, якоря не было.
    """
    try:
        chunks: list[str] = []
        async for chunk in llm.chat_stream(anchor_messages(who), temperature=0.3,
                                           max_tokens=ANCHOR_TOKENS, role="anchor", reasoning=False):
            chunks.append(chunk)
        return clean_anchor("".join(chunks))
    except Exception:
        return ""


def _store(game_id: str, who: str, name: str, value: str) -> None:
    """Вписать якорь в сейв, перечитав его: вписывается только само поле — правки,
    случившиеся за время сочинения, не затираются; удалённую партию не воскрешаем."""
    fresh = storage.load(game_id) if game_id else None
    if fresh is None:
        return
    target = _holder(fresh, who, name)
    if target is None:
        return
    target["anchor"] = value
    storage.save(fresh)


async def ensure_anchor(game: dict[str, Any], who: str, name: str = "", *, force: bool = False) -> str:
    """Якорь персонажа партии; нет якоря (или force) — мастер сочиняет, и он сохраняется.

    who: hero | companion | npc (запись знаний мира с заголовком name).
    "" — персонажа нет либо мастер не смог.
    """
    target = _holder(game, who, name)
    if target is None:
        return ""
    if not force:
        have = str(target.get("anchor") or "").strip()
        if have:
            return target["anchor"]
    made = await generate_anchor(_who(game, who, name))
    if made:
        _store(str(game.get("id") or ""), who, name, made)
        target["anchor"] = made   # в памяти тоже: промпт строится по этому же словарю
    return made


async def scene_anchors(game: dict[str, Any], scene: str) -> list[str]:
    """Якоря тех, кого рисуем в сцене: герой всегда, спутник и НПС — если названы в тексте.

    Недостающие сочиняются параллельно — одна картинка не ждёт трёх ответов мастера подряд.
    """
    wanted: list[tuple[str, str]] = []
    if game.get("character"):
        wanted.append(("hero", ""))
    comp = game.get("companion")
    if comp and mentioned(scene, comp.get("name", "")):
        wanted.append(("companion", ""))
    for e in game.get("lore", []):
        if e.get("enabled", True) and mentioned(scene, e.get("title", "")):
            wanted.append(("npc", str(e.get("title", ""))))
    made = await asyncio.gather(*(ensure_anchor(game, who, name) for who, name in wanted))
    return list(dict.fromkeys(a for a in made if a))


def sentence(anchor: str) -> str:
    """Якорь без концевых знаков: мастер часто ставит точку, а промпт продолжает якорь
    дальше — выходило «gloves.. человек» и «coat.; следующий якорь» (живой замер 24.12.2026)."""
    return str(anchor or "").rstrip(" .,;:!?")


def cast_note(cast: list[str], scene: str) -> str:
    """Текст для переводчика сцены: персонажи с их внешностью, затем сама сцена."""
    return f"{CAST_NOTE}{'; '.join(sentence(a) for a in cast)}\n\nСцена: {scene}"


def with_cast(prompt_en: str, cast: list[str]) -> str:
    """Готовый промпт сцены + блок постоянных персонажей с их внешностью."""
    if not cast:
        return prompt_en
    head = prompt_en.rstrip(" .,;:")
    return (head + " " if head else "") + CAST_HEAD + "; ".join(sentence(a) for a in cast) + "."
