"""Игровая логика мастера: сеттинги, промпты, проверки, извлечение состояния."""
from __future__ import annotations

import json

from typing import Any

from .llm import llm

# --- Режимы игры ---
MODES: dict[str, dict[str, str]] = {
    "classic": {
        "name": "Классика",
        "icon": "🎲",
        "description": "D&D-стиль: проверки с кубиками, здоровье, инвентарь, квесты.",
    },
    "novel": {
        "name": "Новелла",
        "icon": "📖",
        "description": "Без кубиков и расчётов — только история, выборы и последствия.",
    },
    "hardcore": {
        "name": "Хардкор",
        "icon": "💀",
        "description": "Как классика, но мир жесток: смерть реальна, ресурсы на счету, скрытые проверки.",
    },
}

LENGTHS: dict[str, str] = {
    "short": "1–2 абзаца, сжато и динамично",
    "normal": "2–5 абзацев",
    "long": "4–8 абзацев, обстоятельно и атмосферно",
}

# --- Сеттинги на старте ---
SETTINGS: dict[str, dict[str, str]] = {
    "dark_fantasy": {
        "name": "Тёмное фэнтези",
        "description": "Королевства на грани войны, руины древних империй, тёмная магия и чудовища. Атмосфера мрачной готики.",
    },
    "steampunk": {
        "name": "Стимпанк-детектив",
        "description": "Город шестерён и пара: заводы, дирижабли, тайные общества. Вы — частный сыщик.",
    },
    "scifi": {
        "name": "Космическая одиссея",
        "description": "Исследовательская станция на краю колонизированного космоса. Что-то пошло не так.",
    },
    "horror": {
        "name": "Хоррор в глуши",
        "description": "Заброшенная деревня в лесах, туман, пропавшие жители. Выживание и санити.",
    },
    "custom": {
        "name": "Свой мир",
        "description": "Игрок описывает мир сам — мастер подстраивается.",
    },
}

STAT_KEYS = ["str", "dex", "con", "int", "wis", "cha"]
STAT_RU = {
    "str": "Сила", "dex": "Ловкость", "con": "Телосложение",
    "int": "Интеллект", "wis": "Мудрость", "cha": "Харизма",
}


def modifier(value: int) -> int:
    """D&D-модификатор: floor((значение - 10) / 2)."""
    return (value - 10) // 2


def build_system_prompt(game: dict[str, Any]) -> str:
    char = game.get("character") or {}
    setting = game.get("setting") or {}
    mode = game.get("mode", "classic")
    length = LENGTHS.get(game.get("length", "normal"), LENGTHS["normal"])
    sheet = ""
    if char:
        stats = " ".join(f"{STAT_RU[k]} {char['stats'][k]}({modifier(char['stats'][k]):+d})" for k in STAT_KEYS)
        inv = ", ".join(char.get("inventory", [])) or "—"
        hp_line = "" if mode == "novel" else (
            f"Здоровье: {char.get('hp')}/{char.get('max_hp')}. "
            f"Золото: {char.get('gold', 0)}. Опыт: {game.get('xp', 0)}. "
            f"Уровень: {char.get('level', 1)}.\n")
        sheet = (
            f"\nГЕРОЙ ИГРОКА:\n"
            f"Имя: {char.get('name')}. Раса: {char.get('race')}. Класс: {char.get('class')}.\n"
            f"Внешность: {char.get('appearance')}\n"
            f"Характер: {char.get('personality')}\n"
            f"Характеристики: {stats}\n"
            f"{hp_line}"
            f"Инвентарь: {inv}\n"
            f"Способности: {', '.join(char.get('abilities', [])) or '—'}\n"
        )
    comp = game.get("companion")
    if comp:
        sheet += (
            f"\nСПУТНИК ГЕРОЯ (отыгрываешь ты, мастер):\n"
            f"Имя: {comp.get('name')}. Внешность: {comp.get('appearance', '—')}\n"
            f"Характер: {comp.get('personality', '—')}\n"
            f"Спутник идёт рядом с героем: вплетай его реплики и поступки в рассказ "
            f"(1–2 предложения за сцену). Он спорит, помогает, ошибается — но НИКОГДА "
            f"не решает за героя и не ведёт сюжет вместо него.\n"
        )
    others = [p for p in (game.get("mp") or {}).get("players", [])
              if not p.get("is_host") and p.get("hero")]
    if others:
        lines = []
        for p in others:
            h = p["hero"]
            st = " ".join(f"{STAT_RU[k]} {h.get('stats', {}).get(k, 10)}"
                          for k in STAT_KEYS)
            lines.append(f"- {h.get('name')} (за него играет {p.get('name', 'игрок')}): "
                         f"{h.get('race', '')}, {h.get('class', '')}. "
                         f"Внешность: {h.get('appearance', '—')}. "
                         f"Характер: {h.get('personality', '—')}. {st}")
        sheet += (
            "\nДРУГИЕ ИГРОКИ (ими управляют люди; НИКОГДА не решай и не пиши за них):\n"
            + "\n".join(lines) + "\n"
            "Числовой лист ведётся только у главного героя — состояние остальных игроков "
            "описывай словами. Действия игроков приходят с именем автора — отыгрывай всех.\n"
        )
    quests = game.get("quests") or []
    q_text = "\n".join(f"- {q['title']} [{q['status']}]" for q in quests) or "—"

    if mode == "novel":
        rules = (
            "РЕЖИМ: НОВЕЛЛА. Никаких кубиков, проверок и чисел урона — только повествование.\n"
            "ПРАВИЛА:\n"
            f"1. Пиши ТОЛЬКО на русском, художественной прозой, {length}. "
            "Не играй за героя и не описывай его мысли и решения.\n"
            "2. Судьба решается драматургией: успехи и провалы вытекают из логики истории, "
            "а не из бросков. Последствия выборов — необратимы и значимы.\n"
            "3. Не упоминай числа (здоровье, золото) вообще. Инвентарь и отношения помни по тексту.\n"
            "4. Мир живой: у второстепенных героев свои мотивы, они действуют между сценами.\n"
            "5. Каждый ответ заканчивай зацепкой — моментом, требующим решения игрока.\n"
            "6. Без выхода из роли и упоминаний ИИ."
        )
    elif mode == "hardcore":
        rules = (
            "РЕЖИМ: ХАРДКОР. Мир жесток и не прощает ошибок.\n"
            "ПРАВИЛА:\n"
            f"1. Пиши ТОЛЬКО на русском, {length}. Не играй за героя.\n"
            "2. Назначай проверки чаще (см. протокол), сложность выше. "
            "Результат броска приходит сообщением [БРОСОК: ...] — отыгрывай честно, включая смерть.\n"
            "3. Урон значителен. Если здоровье героя падает до 0 — опиши его гибель ярко и окончательно.\n"
            "4. Ресурсы конечны: еда, свет, время. Помечай траты («−1 факел», «−2 здоровья»). "
            "Враги умнее и не ждут по очереди.\n"
            "5. Награда соответствует риску. Отступление — тоже выход.\n"
            "6. Без выхода из роли и упоминаний ИИ."
        )
    else:
        rules = (
            "РЕЖИМ: КЛАССИКА.\n"
            "ПРАВИЛА:\n"
            f"1. Пиши ТОЛЬКО на русском, живым художественным стилем, {length}. "
            "Заканчивай моментом, где игрок принимает решение. Не играй за героя.\n"
            "2. Если исход действия неочевиден — назначь проверку (см. протокол). "
            "Результат броска приходит сообщением [БРОСОК: ...] — отыграй честно.\n"
            "3. Броски урона в бою делай сам и честно называй числа.\n"
            "4. Потери/находки помечай в тексте как «−4 здоровья», «+15 золотых».\n"
            "5. Мир живой: НПС помнят героя, у него свои цели, действия имеют последствия.\n"
            "6. Без выхода из роли и упоминаний ИИ."
        )

    return (
        "Ты — Мастер Подземелий в текстовой ролевой игре для одного игрока.\n"
        f"СЕТТИНГ: {setting.get('name', 'свободный')}. {setting.get('description', '')}\n"
        f"{sheet}\n"
        f"КВЕСТЫ:\n{q_text}\n\n"
        f"{rules}\n"
    )


def character_generation_messages(answers: str, setting: dict[str, str]) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": (
            "Ты генератор персонажей для ролевой игры. Верни ТОЛЬКО JSON без пояснений по схеме:\n"
            '{"name": "", "race": "", "class": "", "appearance": "", "personality": "", '
            '"stats": {"str": 10, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 10}, '
            '"max_hp": 20, "inventory": ["..."], "abilities": ["..."], "gold": 10}\n'
            "Характеристики 8–16, сумма ~66. max_hp = 15 + телосложение. 3–5 предметов, 1–2 способности. "
            "Всё на русском. Персонаж должен вписываться в сеттинг."
        )},
        {"role": "user", "content": f"Сеттинг: {setting.get('name')}. {setting.get('description')}\n"
                                    f"Пожелания игрока: {answers or 'создай сам на свой вкус'}"},
    ]


def check_decision_messages(history: list[dict[str, str]], action: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": (
            "Ты арбитр ролевой игры. Игрок описал действие. Реши, нужна ли проверка "
            "характеристики для исхода. Верни ТОЛЬКО JSON:\n"
            '{"needs_check": true/false, "stat": "str|dex|con|int|wis|cha", "dc": 12, "reason": "кратко"}\n'
            "Проверка нужна, если исход неочевиден и важен (риск, сопротивление, тайна). "
            "dc: 10 легко, 13 средне, 16 сложно, 19 очень сложно."
        )},
        *history[-8:],
        {"role": "user", "content": f"Действие игрока: {action}"},
    ]


def state_extraction_messages(narrative: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": (
            "Ты бухгалтер ролевой игры. Прочти отрывок нарратива мастера и верни ТОЛЬКО JSON:\n"
            '{"hp_change": 0, "gold_change": 0, "xp_award": 0, "inventory_add": [], '
            '"inventory_remove": [], "quest_updates": [{"title": "", "status": "active|done|failed", "note": ""}], '
            '"npc_updates": [{"name": "", "note": ""}], '
            '"scene_en": "english image prompt for this scene, 1-2 sentences, no names"}\n'
            "ВАЖНО: ВСЕ поля на русском языке, КРОМЕ scene_en (оно всегда на английском). "
            "Названия квестов и заметки — строго по-русски. "
            "Учитывай только ЯВНЫЕ изменения («−4 здоровья» и т.п.). Если ничего не менялось — нули и пустые списки. "
            "npc_updates — встреченные в отрывке второстепенные персонажи (имя + краткая роль/отношение к герою). "
            "scene_en — короткое описание финальной сцены на английском для генерации картинки."
        )},
        {"role": "user", "content": narrative},
    ]


def translate_prompt_messages(scene: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": "Переведи описание сцены в короткий промпт для image-модели на английском. Ответ — только промпт."},
        {"role": "user", "content": scene},
    ]


# --- Летопись: сжатие старых событий ---
def chronicle_messages(prev: str, chunk: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": (
            "Ты летописец ролевой игры. Сожми события в компактную сводку-хронику "
            "(до 200 слов): ключевые события, встреченные НПС и их отношение к герою, "
            "полученные/потерянные предметы, обещания, тайны, текущие цели. "
            "Пиши телеграфным списком на русском. Если дана прежняя хроника — объедини с новыми событиями. "
            "Ответ — только текст хроники."
        )},
        {"role": "user", "content": f"Прежняя хроника:\n{prev or '—'}\n\nНовые события:\n{chunk}"},
    ]


async def summarize_chunk(prev_chronicle: str, chunk: str) -> str:
    try:
        parts = []
        async for tok in llm.chat_stream(chronicle_messages(prev_chronicle, chunk),
                                         temperature=0.3, max_tokens=350):
            parts.append(tok)
        text = "".join(parts).strip()
        return text or prev_chronicle
    except Exception:
        return prev_chronicle  # при сбое не теряем прежнюю хронику


def match_lore(lore: list[dict], recent_text: str, limit: int = 8) -> list[dict]:
    """Отобрать записи знаний мира для промпта мастера.

    Пришпиленные (pinned) записи попадают в контекст всегда — независимо от
    ключевых слов; лимит limit действует только на подобранные по ключам.
    """
    low = recent_text.lower()
    entries = [e for e in lore or [] if e.get("enabled", True)]
    out = [e for e in entries if e.get("pinned")]
    matched = 0
    for e in entries:
        if matched >= limit or e.get("pinned"):
            continue
        for kw in e.get("keywords", []):
            if kw and kw.lower() in low:
                out.append(e)
                matched += 1
                break
    return out


async def generate_character(answers: str, setting: dict[str, str]) -> dict[str, Any]:
    char = await llm.chat_json(character_generation_messages(answers, setting),
                               temperature=0.7, max_tokens=900)
    # нормализация и защита от фантазий
    stats = {k: min(18, max(6, int(char.get("stats", {}).get(k, 10)))) for k in STAT_KEYS}
    max_hp = max(10, min(40, int(char.get("max_hp", 15 + stats["con"]))))
    return {
        "name": char.get("name", "Безымянный"),
        "race": char.get("race", ""),
        "class": char.get("class", ""),
        "appearance": char.get("appearance", ""),
        "personality": char.get("personality", ""),
        "stats": stats,
        "hp": max_hp, "max_hp": max_hp,
        "inventory": [str(i) for i in char.get("inventory", [])][:8],
        "abilities": [str(a) for a in char.get("abilities", [])][:3],
        "gold": max(0, int(char.get("gold", 10))),
    }


def choices_messages(narrative: str, context: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": (
            "Ты помощник игрового мастера. По текущему моменту истории предложи игроку "
            "3 варианта дальнейших действий. Верни ТОЛЬКО JSON:\n"
            '{"choices": ["действие 1", "действие 2", "действие 3"]}\n'
            "Варианты — от первого лица героя («Спросить у трактирщика…»), короткие (до 8 слов), "
            "существенно разные: активный / осторожный / неочевидный. Всё на русском."
        )},
        {"role": "user", "content": f"Контекст (сеттинг и ситуация): {context}\n\nОтрывок истории:\n{narrative[-900:]}"},
    ]


async def generate_choices(narrative: str, mode: str = "classic", setting: str = "") -> list[str]:
    try:
        context = f"Сеттинг: {setting}. " + {"novel": "Режим новеллы, упор на драму и выборы.",
                                             "hardcore": "Хардкор: выживание и риск."}.get(mode, "")
        res = await llm.chat_json(choices_messages(narrative, context), max_tokens=200)
        return [str(c)[:90] for c in res.get("choices", [])][:4]
    except Exception:
        return []


async def decide_check(history: list[dict[str, str]], action: str) -> dict[str, Any]:
    try:
        res = await llm.chat_json(check_decision_messages(history, action), max_tokens=150)
        if not res.get("needs_check"):
            return {"needs_check": False}
        stat = res.get("stat", "dex")
        if stat not in STAT_KEYS:
            stat = "dex"
        return {"needs_check": True, "stat": stat, "dc": min(25, max(5, int(res.get("dc", 12)))),
                "reason": str(res.get("reason", ""))[:200]}
    except Exception:
        return {"needs_check": False}  # при сбое — просто повествуем


# --- Спутник: второй персонаж рядом с героем, мастер отыгрывает его сам ---
def companion_messages(recent: str, companion: dict[str, Any]) -> list[dict[str, str]]:
    who = (f"Спутник: {companion.get('name', '')}. "
           f"Внешность: {companion.get('appearance', 'не описана')}. "
           f"Характер: {companion.get('personality', 'не описан')}")
    return [
        {"role": "system", "content": (
            "Ты играешь роль спутника героя в ролевой игре. Прочти последние события "
            "и реши, что спутник делает в этот момент — короткое действие или реплику "
            "от третьего лица. Верни ТОЛЬКО JSON:\n"
            '{"action": "1–2 предложения на русском"}\n'
            "Спутник — живой со своим характером: помогает, спорит, шутит, боится, "
            "иногда ошибается. НО: он никогда не решает за героя игрока, не отдаёт ему "
            "приказов и не двигает сюжет вместо него. Действие должно быть уместно сцене."
        )},
        {"role": "user", "content": f"{who}\n\nПоследние события:\n{recent[-1500:]}"},
    ]


async def companion_action(recent: str, companion: dict[str, Any]) -> str:
    """Что делает спутник в ответ на происходящее. Сбой модели — просто пустая строка."""
    try:
        res = await llm.chat_json(companion_messages(recent, companion),
                                  temperature=0.8, max_tokens=150)
        return str(res.get("action", "")).strip()[:400]
    except Exception:
        return ""


# --- Генератор находок: идеи предметов для мастера и игрока ---
def loot_messages(setting: str, hint: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": (
            "Ты генератор находок для ролевой игры. Верни ТОЛЬКО JSON:\n"
            '{"items": [{"name": "", "rarity": "обычный|необычный|редкий|легендарный", '
            '"note": "что это и зачем, одно предложение"}], "gold": 0}\n'
            "3–5 предметов, уместных сеттингу и ситуации, без повторов. gold — целое 0–250. "
            "Всё на русском, названия короткие (до 40 символов)."
        )},
        {"role": "user", "content": f"Сеттинг: {setting}\nСитуация: {hint or 'на усмотрение мастера'}"},
    ]


async def generate_loot(setting: str, hint: str = "") -> dict[str, Any]:
    """Набор находок-идей. Ошибки модели всплывают наружу (эндпоинт ответит 502)."""
    res = await llm.chat_json(loot_messages(setting, hint), temperature=0.9, max_tokens=400)
    rarities = ("обычный", "необычный", "редкий", "легендарный")
    items = []
    for i in res.get("items", []) or []:
        if not isinstance(i, dict):
            continue
        name = str(i.get("name", "")).strip()[:60]
        if not name:
            continue
        rarity = str(i.get("rarity", "")).strip()
        items.append({"name": name,
                      "rarity": rarity if rarity in rarities else "обычный",
                      "note": str(i.get("note", "")).strip()[:200]})
    try:
        gold = max(0, min(999, int(res.get("gold", 0) or 0)))
    except (TypeError, ValueError):
        gold = 0
    return {"items": items[:6], "gold": gold}


_LATIN_RE = None


def _needs_russian(text: str) -> bool:
    """True, если текст в основном латиницей (для квестов/НПС это брак)."""
    global _LATIN_RE
    if _LATIN_RE is None:
        import re as _re
        _LATIN_RE = _re.compile(r"[A-Za-z]")
    if not text:
        return False
    latin = len(_LATIN_RE.findall(text))
    cyr = sum(1 for ch in text if "Ѐ" <= ch <= "ӿ")
    return latin > max(3, cyr)


async def _russify(items: list[str]) -> list[str]:
    """Перевести прошившиеся английские строки на русский (одним вызовом)."""
    try:
        msgs = [
            {"role": "system", "content": "Переведи названия/описания на русский для фэнтези-игры. "
                                          "Ответ — ТОЛЬКО JSON: {\"items\": [\"перевод 1\", ...]}. Порядок сохраняй."},
            {"role": "user", "content": json.dumps(items, ensure_ascii=False)},
        ]
        res = await llm.chat_json(msgs, max_tokens=250)
        out = [str(x) for x in res.get("items", [])]
        return out if len(out) == len(items) else items
    except Exception:
        return items


async def extract_state(narrative: str) -> dict[str, Any]:
    empty = {"hp_change": 0, "gold_change": 0, "xp_award": 0, "inventory_add": [],
             "inventory_remove": [], "quest_updates": [], "npc_updates": [], "scene_en": ""}
    try:
        res = await llm.chat_json(state_extraction_messages(narrative), max_tokens=300)
        res.setdefault("scene_en", "")
        state = {**empty, **{k: res[k] for k in empty if k in res}}
        # защита от англоязычных квестов/НПС: переводим бракованные строки
        bad_titles = [q["title"] for q in state["quest_updates"] if _needs_russian(q["title"])]
        bad_names = [n["name"] for n in state["npc_updates"] if _needs_russian(n["name"])]
        if bad_titles or bad_names:
            fixed = await _russify(bad_titles + bad_names)
            ft, fn = fixed[:len(bad_titles)], fixed[len(bad_titles):]
            for q, new in zip([q for q in state["quest_updates"] if _needs_russian(q["title"])], ft):
                q["title"] = new
            for n, new in zip([n for n in state["npc_updates"] if _needs_russian(n["name"])], fn):
                n["name"] = new
        return state
    except Exception:
        return empty


async def translate_scene(scene: str) -> str:
    if not scene.strip():
        return ""
    try:
        messages = translate_prompt_messages(scene)
        # маленький не-JSON вызов — переиспользуем chat_json не будем; сделаем прямой стрим-сбор
        chunks = []
        async for chunk in llm.chat_stream(messages, temperature=0.3, max_tokens=80):
            chunks.append(chunk)
        return "".join(chunks).strip().strip('"')
    except Exception:
        return scene
