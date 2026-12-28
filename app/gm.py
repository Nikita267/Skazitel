"""Игровая логика мастера: сеттинги, промпты, проверки, извлечение состояния."""
from __future__ import annotations

import json
import re

from typing import Any, AsyncIterator

from .llm import llm
from .prompts import get_parts, render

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
        equip = ", ".join(f"{e.get('name')} ({STAT_RU.get(e.get('stat', ''), '?')} {int(e.get('mod', 0)):+d})"
                          for e in (char.get("equipment") or []))
        equip_line = (f"Снаряжение (активное, даёт бонусы к броскам): {equip}\n"
                      if equip else "")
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
            f"{equip_line}"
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
              if not p.get("is_host") and p.get("hero") and not p.get("ai")]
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
            + ("У каждого героя свой лист. Указывай явно, кто пострадал и кто получил награду.\n"
               if game["mp"].get("separate_checks") else
               "Числовой лист ведётся только у главного героя — состояние остальных игроков "
               "описывай словами. Действия игроков приходят с именем автора — отыгрывай всех.\n")
        )
    ai_members = [p for p in (game.get("mp") or {}).get("players", [])
                  if p.get("ai") and p.get("hero")]
    if ai_members:
        lines = []
        for p in ai_members:
            h = p["hero"]
            lines.append(f"- {h.get('name')}: {h.get('race', '')}, {h.get('class', '')}. "
                         f"Внешность: {h.get('appearance', '—')}. "
                         f"Характер: {h.get('personality', '—')}. "
                         f"Инвентарь: {', '.join(h.get('inventory', [])) or '—'}")
        sheet += (
            "\nИИ-СОПАРТИЙЦЫ (их действия приходят отдельными сообщениями от их имени — "
            "вплетай их в повествование наравне с героем, НЕ пиши за них сам):\n"
            + "\n".join(lines) + "\n"
        )
    quests = game.get("quests") or []
    q_text = "\n".join(f"- {q['title']} [{q['status']}]" for q in quests) or "—"

    # стоп-темы партии: чего мастер никогда не вплетает в сюжет
    taboos_lines = []
    for group in game.get("taboos") or []:
        items = [i for i in group.get("items", []) if str(i).strip()]
        if items:
            taboos_lines.append(f"- {group.get('title', 'Без темы')}: " + "; ".join(items))
    taboos = ("ИЗБЕГАТЬ В СЮЖЕТЕ (никогда не вплетай, даже намёком):\n"
              + "\n".join(taboos_lines) + "\n\n") if taboos_lines else ""

    if mode == "novel":
        rules_role = "rules_novel"
    elif mode == "hardcore":
        rules_role = "rules_hardcore"
    else:
        rules_role = "rules_classic"
    rules = render(get_parts(rules_role)["system"], length=length)

    return render(
        get_parts("narrator")["system"],
        setting_name=setting.get('name', 'свободный'),
        setting_desc=setting.get('description', ''),
        hero_sheet=sheet,
        quests=q_text,
        taboos=taboos,
        rules=rules,
    )


def character_generation_messages(answers: str, setting: dict[str, str]) -> list[dict[str, str]]:
    parts = get_parts("hero_gen")
    return [
        {"role": "system", "content": parts["system"]},
        {"role": "user", "content": render(
            parts["user"],
            setting_name=setting.get('name'),
            setting_desc=setting.get('description'),
            answers=answers or 'создай сам на свой вкус')},
    ]


def _scene_line(m: dict[str, str]) -> str:
    """Строка сцены для справки: реплика мастера и действие игрока подписаны, а факты
    в скобках («[БРОСОК: …]», «[Спутник …]: …») уже подписаны."""
    content = str(m.get("content", ""))
    if content.startswith("["):
        return content
    return ("Мастер: " if m.get("role") == "assistant" else "Игрок: ") + content


def check_decision_messages(history: list[dict[str, str]], action: str) -> list[dict[str, str]]:
    """Судье — два сообщения: его правила и одно пользовательское, где история партии
    идёт справкой. Прежде история шла как есть, и вторым сообщением роли system приходил
    промпт мастера («Ты — Мастер Подземелий…»): модель вела рассказ вместо решения, все
    150 токенов уходили на прозу, и решал только строгий повтор (живой замер 25.12.2026:
    42 с + 11 с в каждом ходе)."""
    parts = get_parts("judge")
    tail = history[-8:]
    context = ""
    ref = [str(m.get("content", "")) for m in tail if m.get("role") == "system"]
    scene = [_scene_line(m) for m in tail if m.get("role") != "system"]
    if ref:
        context += "Справка об игре (фон, а не задание тебе):\n" + "\n\n".join(ref) + "\n\n"
    if scene:
        context += "Последние события:\n" + "\n".join(scene) + "\n\n"
    return [
        {"role": "system", "content": parts["system"]},
        {"role": "user", "content": context + render(parts["user"], action=action)},
    ]


def state_extraction_messages(narrative: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": get_parts("state")["system"]},
        {"role": "user", "content": narrative},
    ]


def translate_prompt_messages(scene: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": get_parts("translator")["system"]},
        {"role": "user", "content": scene},
    ]


# --- Летопись: сжатие старых событий ---
def chronicle_messages(prev: str, chunk: str, memory_hint: str = "") -> list[dict[str, str]]:
    hint = (f"ОБЯЗАТЕЛЬНО СОХРАНИ ИЗ СОБЫТИЙ: {memory_hint.strip()}\n"
            if memory_hint.strip() else "")
    parts = get_parts("chronicle")
    return [
        {"role": "system", "content": render(parts["system"], memory_hint=hint)},
        {"role": "user", "content": render(parts["user"], prev=prev or '—', chunk=chunk)},
    ]


def chapter_title_messages(narrative: str) -> list[dict[str, str]]:
    parts = get_parts("chapter_title")
    return [
        {"role": "system", "content": parts["system"]},
        {"role": "user", "content": render(parts["user"], narrative=narrative[:1200])},
    ]


async def chapter_title(narrative: str) -> str:
    """Название главы по её первому ходу. Сбой модели — пустая строка.

    Короткие роли (название главы, судья, состояние, спутник, ИИ-игрок, выборы новеллы, летописец
    сжатия и пробный запрос диагностики) просят ответ без рассуждений — reasoning=False: на думающей
    модели лимит в 40–350 токенов сгорал на размышлениях (живой замер 25.12.2026: состояние 127 с и
    однажды все 300 токенов вхолостую; название главы — все 40; летописец сжатия — все 350, и память
    партии не сжималась вовсе; пробник диагностики пустел 3 раза из 9). Рассказчику, генератору героя,
    реплике ИИ-героя, находкам и русификации рассуждения оставлены — это творческая работа.
    """
    try:
        res = await llm.chat_json(chapter_title_messages(narrative), max_tokens=40, role="chapter_title",
                                  reasoning=False)
        return str(res.get("title", "")).strip().strip('«»"„“')[:40]
    except Exception:
        return ""


async def summarize_chunk(prev_chronicle: str, chunk: str, memory_hint: str = "") -> str:
    """Сжать фрагмент летописи. Пустая строка = сбой: вызывающий НЕ архивирует
    сообщения (раньше сбойный вызов всё равно помечал их archived — события
    тихо выпадали из памяти мастера)."""
    try:
        parts = []
        async for tok in llm.chat_stream(chronicle_messages(prev_chronicle, chunk, memory_hint),
                                         temperature=0.3, max_tokens=350, role="chronicle",
                                         reasoning=False):
            parts.append(tok)
        text = "".join(parts).strip()
        return text or ""
    except Exception:
        return ""


def legacy_messages(hero: str, prev: str, tail: str) -> list[dict[str, str]]:
    parts = get_parts("legacy")
    return [
        {"role": "system", "content": parts["system"]},
        {"role": "user", "content": render(parts["user"], hero=hero, prev=prev or "—", tail=tail)},
    ]


LEGACY_TOKENS = 450   # итог партии: до 120 слов и запас — внешняя нога может потратить часть лимита на рассуждения


async def party_summary(hero: str, prev: str, tail: str) -> AsyncIterator[str]:
    """Итог партии для летописи мира кампании — токенами, как chat_stream: вызывающий
    (campaign.contribute) копит написанное и при таймауте или обрыве сохраняет целые
    предложения. Ничего не выдало = модель не ответила; сбой не глотает — вызывающий
    подставляет краткий итог.

    reasoning=False: итог — перечисление случившегося, размышления тут не нужны.
    Живой замер 25.12.2026 (KoboldCpp 1.125.1, Qwen3.8-27B с рассуждениями): без поля
    летописец все 45 с лимита думал и не написал ни знака — итог каждый раз был
    запасным. Локальной ноге уходит reasoning_effort="none", как якорю и переводчику.
    """
    async for tok in llm.chat_stream(legacy_messages(hero, prev, tail),
                                     temperature=0.3, max_tokens=LEGACY_TOKENS, role="legacy",
                                     reasoning=False):
        yield tok


# Окончания, которыми ключевое слово и слово текста могут отличаться от общей
# основы (род, число, падеж; «ё» заранее приведено к «е»). Так «лариса» находится
# в «Ларисой», а «кот» не выводится из «который»: остаток «орый» окончанием не бывает.
# Ключ хранится в словарной форме, поэтому его остаток тоже окончание — иначе
# «марк» срастался бы с «марго» (остаток «к»).
# Общая основа может поглотить и начало окончания («гильдия» → «гильдиях»: остаток
# всего «х»), поэтому окончанием считается и любой суффикс окончания.
_INFLECTIONS = (
    "а", "я", "о", "е", "ы", "и", "у", "ю", "ь", "й", "ия",
    "ая", "яя", "ое", "ее", "ые", "ие", "ый", "ий", "ой", "ей", "ею", "юю", "ую",
    "ем", "ом", "ам", "ям", "ах", "ях", "ми", "ов", "ев", "го", "му", "ым", "им", "ех",
    "ого", "его", "ому", "ему", "ами", "ями", "ыми", "ими",
)
_ENDINGS = frozenset(tail for ending in _INFLECTIONS for tail in (ending[i:] for i in range(len(ending) + 1)))
_WORD = re.compile(r"\w+")


def _norm_word(word: str) -> str:
    return word.lower().replace("ё", "е")


def text_words(text: str) -> list[str]:
    """Слова текста: нижний регистр, «е» вместо «ё» — так сравниваются формы."""
    return [_norm_word(w) for w in _WORD.findall(text)]


def word_hits(key: str, word: str) -> bool:
    """Ключ и слово текста — формы одного слова.

    Либо равны, либо основа общая не короче трёх букв, а остатки — окончания.
    """
    key, word = _norm_word(key), _norm_word(word)
    if key == word:
        return True
    stem = 0
    for a, b in zip(key, word):
        if a != b:
            break
        stem += 1
    return stem >= 3 and key[stem:] in _ENDINGS and word[stem:] in _ENDINGS


class WordIndex:
    """Слова текста, разложенные по первой букве: ключ проверяет только похожие."""

    def __init__(self, text: str) -> None:
        self.words = text_words(text)
        self._starts: dict[str, list[int]] = {}
        for i, w in enumerate(self.words):
            self._starts.setdefault(w[0], []).append(i)

    def has(self, phrase: str) -> bool:
        """Фраза есть в тексте: её слова идут подряд, каждое — форма того же слова."""
        tokens = text_words(phrase)
        if not tokens:
            return False
        n = len(tokens)
        for i in self._starts.get(tokens[0][0], ()):
            if i + n > len(self.words):
                break   # фраза не помещается до конца текста, а позиции дальше только растут
            if all(word_hits(k, w) for k, w in zip(tokens, self.words[i:i + n])):
                return True
        return False


def match_lore(lore: list[dict], recent_text: str, limit: int = 8) -> list[dict]:
    """Отобрать записи знаний мира для промпта мастера.

    Пришпиленные (pinned) записи попадают в контекст всегда — независимо от
    ключевых слов; лимит limit действует только на подобранные по ключам.
    Ключ найден, когда его слова стоят в тексте подряд как формы тех же слов
    (по границам слова, с окончаниями — `WordIndex`).
    """
    entries = [e for e in lore or [] if e.get("enabled", True)]
    out = [e for e in entries if e.get("pinned")]
    index = WordIndex(recent_text)
    matched = 0
    for e in entries:
        if matched >= limit or e.get("pinned"):
            continue
        if any(index.has(kw) for kw in e.get("keywords", []) if kw):
            out.append(e)
            matched += 1
    return out


def _mint(value: Any, default: int) -> int:
    """Терпимый int для полей модели: «сильный» вместо числа не роняет генерацию."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


async def generate_character(answers: str, setting: dict[str, str]) -> dict[str, Any]:
    char = await llm.chat_json(character_generation_messages(answers, setting),
                               temperature=0.7, max_tokens=900, role="hero_gen")
    # нормализация и защита от фантазий: нечисловые поля модели не роняют запрос
    raw_stats = char.get("stats") if isinstance(char.get("stats"), dict) else {}
    stats = {k: min(18, max(6, _mint(raw_stats.get(k, 10), 10))) for k in STAT_KEYS}
    max_hp = max(10, min(40, _mint(char.get("max_hp", 15 + stats["con"]), 15 + stats["con"])))
    raw_inv = char.get("inventory") if isinstance(char.get("inventory"), list) else []
    raw_ab = char.get("abilities") if isinstance(char.get("abilities"), list) else []
    return {
        "name": str(char.get("name") or "Безымянный")[:60],
        "race": str(char.get("race") or "")[:40],
        "class": str(char.get("class") or "")[:40],
        "appearance": str(char.get("appearance") or "")[:400],
        "anchor": clean_anchor(char.get("anchor")),   # внешность для художника; свой промпт может не дать
        "personality": str(char.get("personality") or "")[:400],
        "stats": stats,
        "hp": max_hp, "max_hp": max_hp,
        "inventory": [str(i)[:60] for i in raw_inv][:8],
        "abilities": [str(a)[:80] for a in raw_ab][:3],
        "gold": max(0, min(99999, _mint(char.get("gold", 10), 10))),
    }


def choices_messages(narrative: str, context: str) -> list[dict[str, str]]:
    parts = get_parts("choices")
    return [
        {"role": "system", "content": parts["system"]},
        {"role": "user", "content": render(parts["user"], context=context, narrative=narrative[-900:])},
    ]


async def generate_choices(narrative: str, mode: str = "classic", setting: str = "") -> list[str]:
    try:
        context = f"Сеттинг: {setting}. " + {"novel": "Режим новеллы, упор на драму и выборы.",
                                             "hardcore": "Хардкор: выживание и риск."}.get(mode, "")
        res = await llm.chat_json(choices_messages(narrative, context), max_tokens=200, role="choices",
                                  reasoning=False)
        choices = res.get("choices")
        # строка вместо списка итерировалась бы по буквам — кнопки из одиночных знаков
        if not isinstance(choices, list):
            return []
        return [str(c)[:90] for c in choices if str(c).strip()][:4]
    except Exception:
        return []


DICE_MODES = ("advantage", "disadvantage")   # два кубика: берём старший / младший


async def decide_check(history: list[dict[str, str]], action: str) -> dict[str, Any]:
    try:
        res = await llm.chat_json(check_decision_messages(history, action), max_tokens=150, role="judge",
                                  reasoning=False)
        if not res.get("needs_check"):
            return {"needs_check": False}
        stat = res.get("stat", "dex")
        if stat not in STAT_KEYS:
            stat = "dex"
        mode = res.get("mode")
        return {"needs_check": True, "stat": stat, "dc": min(25, max(5, int(res.get("dc", 12)))),
                "reason": str(res.get("reason", ""))[:200],
                "mode": mode if mode in DICE_MODES else ""}   # обстоятельства помогают или мешают
    except Exception:
        return {"needs_check": False}  # при сбое — просто повествуем


# --- Спутник: второй персонаж рядом с героем, мастер отыгрывает его сам ---
def companion_messages(recent: str, companion: dict[str, Any]) -> list[dict[str, str]]:
    who = (f"Спутник: {companion.get('name', '')}. "
           f"Внешность: {companion.get('appearance', 'не описана')}. "
           f"Характер: {companion.get('personality', 'не описан')}")
    parts = get_parts("companion")
    return [
        {"role": "system", "content": parts["system"]},
        {"role": "user", "content": render(parts["user"], who=who, recent=recent[-1500:])},
    ]


def ai_player_messages(recent: str, hero: dict[str, Any]) -> list[dict[str, str]]:
    """Промпт ИИ-сопартийца: игрок за героя, мастер потом расскажет сцену."""
    who = (f"Герой: {hero.get('name', '')}. Раса: {hero.get('race', '')}. "
           f"Класс: {hero.get('class', '')}. "
           f"Внешность: {hero.get('appearance', 'не описана')}. "
           f"Характер: {hero.get('personality', 'не описан')}. "
           f"Инвентарь: {', '.join(hero.get('inventory', [])) or '—'}")
    parts = get_parts("ai_player")
    return [
        {"role": "system", "content": parts["system"]},
        {"role": "user", "content": render(parts["user"], who=who, recent=recent[-1500:])},
    ]


async def ai_player_action(recent: str, hero: dict[str, Any]) -> str:
    """Что делает ИИ-игрок в раунде. Сбой модели — пустая строка (пропуск хода)."""
    try:
        res = await llm.chat_json(ai_player_messages(recent, hero),
                                  temperature=0.8, max_tokens=150, role="ai_player", reasoning=False)
        return str(res.get("action", "")).strip()[:400]
    except Exception:
        return ""


# --- Режим «человек — мастер»: ИИ отвечает за героя на сцену игрока ---
def pc_reply_messages(hero: dict[str, Any], recent: str) -> list[dict[str, str]]:
    sheet = (f"Герой: {hero.get('name', '')}. Раса: {hero.get('race', '')}. "
             f"Класс: {hero.get('class', '')}. "
             f"Внешность: {hero.get('appearance', 'не описана')}. "
             f"Характер: {hero.get('personality', 'не описан')}. "
             f"Снаряжение и инвентарь: "
             f"{', '.join([e.get('name', '') for e in (hero.get('equipment') or [])] + hero.get('inventory', [])) or '—'}")
    parts = get_parts("pc_reply")
    return [
        {"role": "system", "content": parts["system"]},
        {"role": "user", "content": render(parts["user"], hero_sheet=sheet,
                                           recent=recent[-3000:])},
    ]


async def pc_reply(hero: dict[str, Any], recent: str, note: str = "") -> str:
    """Ответ ИИ-героя на сцену человека-мастера. Сбой — пустая строка.

    note — «заметка мастеру» партии: здесь она адресована герою (ведёт человек).
    """
    if note.strip():
        recent = f"УКАЗАНИЕ ВЕДУЩЕГО: {note.strip()}\n\n{recent}"
    try:
        res = await llm.chat_json(pc_reply_messages(hero, recent),
                                  temperature=0.85, max_tokens=250, role="pc_reply")
        return str(res.get("action", "")).strip()[:600]
    except Exception:
        return ""


async def companion_action(recent: str, companion: dict[str, Any]) -> str:
    """Что делает спутник в ответ на происходящее. Сбой модели — просто пустая строка."""
    try:
        res = await llm.chat_json(companion_messages(recent, companion),
                                  temperature=0.8, max_tokens=150, role="companion", reasoning=False)
        return str(res.get("action", "")).strip()[:400]
    except Exception:
        return ""


# --- Генератор находок: идеи предметов для мастера и игрока ---
def loot_messages(setting: str, hint: str) -> list[dict[str, str]]:
    parts = get_parts("loot")
    return [
        {"role": "system", "content": parts["system"]},
        {"role": "user", "content": render(parts["user"], setting=setting,
                                           hint=hint or 'на усмотрение мастера')},
    ]


async def generate_loot(setting: str, hint: str = "") -> dict[str, Any]:
    """Набор находок-идей. Ошибки модели всплывают наружу (эндпоинт ответит 502)."""
    res = await llm.chat_json(loot_messages(setting, hint), temperature=0.9, max_tokens=400, role="loot")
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
        res = await llm.chat_json(msgs, max_tokens=250, role="russify")
        out = [str(x) for x in res.get("items", [])]
        return out if len(out) == len(items) else items
    except Exception:
        return items


async def extract_state(narrative: str) -> dict[str, Any]:
    empty = {"hp_change": 0, "gold_change": 0, "xp_award": 0, "inventory_add": [],
             "inventory_remove": [], "quest_updates": [], "npc_updates": [], "scene_en": "",
             "locations": [], "items": []}
    try:
        res = await llm.chat_json(state_extraction_messages(narrative), max_tokens=300, role="state",
                                  reasoning=False)
        res.setdefault("scene_en", "")
        state = {**empty, **{k: res[k] for k in empty if k in res}}
        for key in ("elapsed_minutes", "weather", "faction_updates", "current_location"):
            if key in res:
                state[key] = res[key]
        # локации/предметы кодекса: короткие русские строки, брак отсеиваем
        for key in ("locations", "items"):
            vals = []
            for v in (state.get(key) or [])[:8]:
                s = str(v).strip()[:60]
                if s and not _needs_russian(s):
                    vals.append(s)
            state[key] = vals
        # защита от англоязычных квестов/НПС: переводим бракованные строки;
        # кривые записи модели (строка вместо объекта, поля не того типа) отсеиваем —
        # раньше одна такая запись роняла весь state хода
        state["quest_updates"] = [q for q in state["quest_updates"]
                                  if isinstance(q, dict) and isinstance(q.get("title"), str)]
        state["npc_updates"] = [n for n in state["npc_updates"]
                                if isinstance(n, dict) and isinstance(n.get("name"), str)]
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


TRANSLATE_TOKENS = 400   # запас переводчику картинки: сам промпт — 30–50 токенов, но модель
                         # с рассуждениями (<think>) сперва думает, и на лимите 80 падала
                         # в 7 случаях из 8 (живой замер 24.12.2026); на 400 отвечала всегда


ANCHOR_MAX = 240   # знаков: описание-якорь внешности должно оставаться коротким (см. app/anchors.py)


def clean_anchor(text: Any) -> str:
    """Привести текст к описанию-якорю: без рассуждений модели, кавычек и переносов,
    не длиннее ANCHOR_MAX (обрезание — по границе слова)."""
    s = str(text or "")
    if "</think>" in s:                      # модель с рассуждениями: мысли — до закрывающего тега
        s = s.split("</think>", 1)[1]
    s = s.replace("<think>", " ").replace("</think>", " ")
    s = " ".join(s.split()).strip().strip("\"'`«»").strip()
    if len(s) > ANCHOR_MAX:
        s = s[:ANCHOR_MAX].rsplit(" ", 1)[0].rstrip(" ,;.")
    return s


async def translate_scene(scene: str) -> str:
    if not scene.strip():
        return ""
    try:
        messages = translate_prompt_messages(scene)
        # маленький не-JSON вызов — переиспользуем chat_json не будем; сделаем прямой стрим-сбор.
        # Без рассуждений (reasoning=False): KoboldCpp обрывает <think> на своей стороне, и
        # перевод приходит за ~15 с, а не за 45–100 с думающей модели — это главная часть
        # ожидания картинки сцены (живой замер 24.12.2026)
        chunks = []
        async for chunk in llm.chat_stream(messages, temperature=0.3, max_tokens=TRANSLATE_TOKENS,
                                           role="translator", reasoning=False):
            chunks.append(chunk)
        return "".join(chunks).strip().strip('"')
    except Exception:
        return scene
