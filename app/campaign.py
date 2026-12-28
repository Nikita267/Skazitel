"""Кампания: книга мира, в которой партия — рассказ (сцена 5).

Домен соединяет партии одной кампании. Файл кампании — в storage
(saves/campaigns/<id>.json); здесь — правила, что из партии попадает в мир и что мир
отдаёт новой партии:
  - старт: из готовой партии (её мир становится каноном) или флажком в мастере новой;
  - новая партия в кампании получает копию канона — знания мира (с портретами и якорями)
    и кодекс. Знания — копией при старте, а не чтением из кампании на каждом ходе:
    список знаний партии остаётся тем, что игрок видит и правит;
  - мир в промпте (world_block): после летописи партии мастер видит летопись мира и
    наследие прошлых героев — читается с диска при каждом сборе промпта, поэтому свежий
    для всех партий кампании; вызывает turn._history;
  - вклад при завершении (contribute): партия отдаёт миру знания и кодекс, итог в летопись
    мира и наследие героя; вызывает games.put_finish;
  - экран кампании (книга мира): канон, летопись, наследие и партии со статусами — чтение
    и правка; правка канона достаётся только новым партиям (знания — копия при старте),
    летопись и наследие — всем партиям уже на следующем ходу;
  - карточка мира кампании (campaign_card): тот же формат skazitel-card-1, что у партии,
    с необязательным кодексом; между машинами переносится мир, а не его история. Импорт
    карточки с флажком «начать кампанию» строит книгу мира из канона карточки
    (start_from_card); вызывает games.import_card;
  - границы: импорт архива снимает у партии campaign_id (archive.import_archive — партия из
    архива самостоятельная, кампания остаётся дома); удаление партии книгу не трогает — итог
    и наследие остаются, на экране мира партия названа пропавшей; удаление кампании
    (delete_campaign) отвязывает партии, не удаляя их.

Импорты из games и turn — только внутри функций: те модули сами зовут этот домен
(create_game, import_card, _history, put_finish, import_archive через storage), цикл на
уровне модулей запрещён.
"""
from __future__ import annotations

import asyncio
import shutil
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel

from . import anchors, gm, storage
from .config import config
from .gm import MODES, SETTINGS

router = APIRouter()

CANON_LORE = 50    # сколько знаний входит в партию — как у PUT /lore и импорта карточки
CANON_CODEX = 60   # предел кодекса партии
CAMPAIGN_LORE = 200    # предел канона знаний: мир знает больше, чем входит в одну партию
CAMPAIGN_CODEX = 240   # предел канона кодекса
WORLD_CHRONICLE_CHARS = 2400   # бюджет летописи мира в промпте: свежие итоги важнее старых
LEGACY_ROWS = 12               # сколько героев наследия мастер видит в промпте — последние
LEGACY_TIMEOUT = 90.0  # сколько ждать итога партии от мастера; дольше — сохраняем написанное целыми предложениями
# живой замер 25.12.2026 (KoboldCpp 1.125.1, Qwen3.8-27B с рассуждениями, ~3,4 ток/с): итог без рассуждений
# пишется 43–57 с — прежние 45 с срезали бы два итога из трёх; 90 с — полуторакратный запас к худшему замеру
LEGACY_MAX = 900       # итог партии в летописи мира — не длиннее (знаков)
LEGACY_CUT_MIN = 60    # сколько знаков целых предложений должно набраться в недописанном итоге, чтобы его оставить
LEGACY_TAIL = 12       # сколько последних сообщений партии читает летописец мира


class StartCampaignReq(BaseModel):
    game_id: str                   # партия, с которой начинается кампания
    title: str = ""                # имя мира; пусто — название мира партии или её заголовок


class CampaignGameReq(BaseModel):
    title: str = ""                # пусто — «<мир>. Рассказ N»
    mode: str = ""                 # пусто — режим кампании
    length: str = "normal"
    master: str = "ai"             # ai | human — кто ведёт


class CampaignWorldReq(BaseModel):
    title: str | None = None       # имя мира; None — не менять
    description: str | None = None


class CampaignLoreReq(BaseModel):
    lore: list[Any]


class CampaignCodexReq(BaseModel):
    codex: list[Any]


class ChronicleTextReq(BaseModel):
    text: str


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def canon_lore(entries: Any, limit: int | None = None) -> list[dict[str, Any]]:
    """Записи знаний так, как их хранит партия (PUT /lore): с портретом и якорем.

    Ключи переносим как есть — они уже разобраны по словам; своих нет — выводим из
    заголовка. Мусор пропускаем, лишнюю длину режем до пределов записи. limit режет до
    предела партии — закреплённые всегда первыми.
    """
    from .games import _IMAGE_NAME_RE
    from .turn import _lore_keywords
    clean: list[dict[str, Any]] = []
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict):
            continue
        title = str(e.get("title") or "").strip()[:80]
        content = str(e.get("content") or "").strip()[:1200]
        if not (title and content):
            continue
        portrait = str(e.get("portrait") or "")[:200]
        # портрет — имя серверной картинки; строки с кавычками и разметкой не принимаем
        if not _IMAGE_NAME_RE.fullmatch(portrait):
            portrait = ""
        kw = e.get("keywords")
        keys = [str(k).strip() for k in kw if str(k).strip()][:14] if isinstance(kw, list) else []
        clean.append({
            "title": title,
            "keywords": keys or _lore_keywords(title, []),
            "content": content,
            "enabled": bool(e.get("enabled", True)),
            "pinned": bool(e.get("pinned", False)),
            "portrait": portrait,
            "anchor": anchors.clean_anchor(e.get("anchor", "")),
        })
    clean.sort(key=lambda e: not e["pinned"])   # закреплённые — первыми и в каноне, и в партии: устойчиво, порядок внутри групп прежний
    return clean[:limit] if limit is not None else clean


def canon_codex(entries: Any, limit: int | None = None) -> list[dict[str, Any]]:
    """Кодекс без принадлежности к партии: главы у каждой свои, first_chapter не переносим."""
    from .games import _clean_codex_entry
    clean = []
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict):
            continue
        row = _clean_codex_entry({**e, "first_chapter": ""}, str(e.get("source") or "manual"))
        if row:
            clean.append(row)
    return clean[:limit] if limit is not None else clean


def add_member(campaign: dict[str, Any], game: dict[str, Any]) -> None:
    """Вписать партию в члены кампании — один раз, каким бы способом она ни входила."""
    members = [x for x in campaign.setdefault("games", []) if not (isinstance(x, dict) and x.get("id") == game["id"])]
    members.append({"id": game["id"], "title": str(game.get("title") or "")[:60], "added_at": _now()})
    campaign["games"] = members


def _portrait_file(campaign: dict[str, Any], name: str):
    """Файл портрета в папках партий кампании — своих картинок кампания не хранит."""
    for x in campaign.get("games") or []:
        member_id = x.get("id") if isinstance(x, dict) else None
        if storage._safe_id(member_id):
            p = config.saves_dir / member_id / "images" / name
            if p.is_file():
                return p
    return None


def start_from_game(game: dict[str, Any], title: str = "") -> dict[str, Any]:
    """Кампания из существующей партии: её мир — канон, она — первый рассказ.

    Имя мира — явное, иначе название мира партии (кроме «Своего мира»), иначе заголовок.
    """
    setting = game.get("setting") if isinstance(game.get("setting"), dict) else {}
    world = str(setting.get("name") or "")
    if world == SETTINGS["custom"]["name"]:
        world = ""
    campaign = storage.new_campaign(str(title or "").strip() or world or str(game.get("title") or ""), setting,
                                    str(game.get("mode") or "classic"))
    campaign["lore"] = canon_lore(game.get("lore"))
    campaign["codex"] = canon_codex(game.get("codex"))
    game["campaign_id"] = campaign["id"]
    add_member(campaign, game)
    storage.save(game)
    from . import atlas
    atlas.contribute(campaign, game)
    storage.save_campaign(campaign)
    return campaign


def _card_entries(lore: Any) -> list[Any]:
    """Записи знаний из карточки: список либо лорбук внешнего формата {"entries": […] | {…}}}."""
    if isinstance(lore, dict) and isinstance(lore.get("entries"), (list, dict)):
        entries = lore["entries"]
        return list(entries.values()) if isinstance(entries, dict) else entries
    return lore if isinstance(lore, list) else []


def start_from_card(game: dict[str, Any], card: dict[str, Any]) -> dict[str, Any]:
    """Кампания из импортированной карточки мира; партия — первый рассказ.

    Канон берётся из карточки целиком — до пределов канона, а не до предела партии:
    карточка кампании знает больше, чем вмещает одна партия. Знания партии — снова копия
    канона, тем же порядком, что и у «Новой партии в этом мире» (закреплённые первыми).
    Вызывает games.import_card.
    """
    setting = game["setting"]
    world = storage.new_campaign(str(setting.get("name") or game.get("title") or ""), setting,
                                 game.get("mode") if game.get("mode") in MODES else "classic")
    world["lore"] = canon_lore(_card_entries(card.get("lore")), CAMPAIGN_LORE)
    world["codex"] = canon_codex(card.get("codex") if isinstance(card.get("codex"), list) else [], CAMPAIGN_CODEX)
    game["campaign_id"] = world["id"]
    game["lore"] = canon_lore(world["lore"], CANON_LORE)
    game["codex"] = canon_codex(world["codex"], CANON_CODEX)
    add_member(world, game)
    storage.save(game)
    storage.save_campaign(world)
    return world


def seed_party(campaign: dict[str, Any], title: str = "", mode: str = "", length: str = "normal",
               master: str = "ai") -> dict[str, Any]:
    """Новая партия в кампании: мир, режим и копия канона — знания становятся её собственными.

    Портрет записи переносится файлом из партий кампании; файла нет — ссылка снимается,
    картинка не показывается.
    """
    world_mode = str(campaign.get("mode") or "classic")
    game = storage.new_game(title, "custom", "", mode if mode in MODES else world_mode, length)
    game["setting"] = {"name": campaign["setting"]["name"], "description": campaign["setting"]["description"]}
    if not str(title or "").strip():
        game["title"] = f"{campaign['title']}. Рассказ {len(campaign.get('games') or []) + 1}"[:60]
    game["master_mode"] = "human" if master == "human" else "ai"
    game["campaign_id"] = campaign["id"]
    lore = canon_lore(campaign.get("lore"), CANON_LORE)
    img_dir = config.saves_dir / game["id"] / "images"
    for entry in lore:
        if not entry["portrait"]:
            continue
        src = _portrait_file(campaign, entry["portrait"])
        try:
            if src is None:
                raise FileNotFoundError(entry["portrait"])
            img_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, img_dir / entry["portrait"])
        except OSError:
            entry["portrait"] = ""
    game["lore"] = lore
    game["codex"] = canon_codex(campaign.get("codex"), CANON_CODEX)
    from . import atlas
    atlas.seed(campaign, game)
    storage.save(game)
    add_member(campaign, game)
    storage.save_campaign(campaign)
    return game


def _world_chronicle(campaign: dict[str, Any], mine: Any) -> list[str]:
    """Итоги прошлых партий — строками промпта, по хронологии, в бюджете.

    Берём сfreshих: когда бюджет кончается, более старые итоги остаются за пределами
    промпта (в кампании они целы). Первый итог длиннее бюджета — режем его одного.
    """
    picked: list[str] = []
    used = 0
    for row in reversed(campaign.get("chronicle") or []):
        # запись без id партии — испорченная: её не обновить и не убрать, в промпт не берём
        if not isinstance(row, dict) or not row.get("game_id") or row.get("game_id") == mine:
            continue
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        title = str(row.get("title") or "").strip()[:60]
        line = f"- {title + ': ' if title else ''}{text}"
        if used + len(line) > WORLD_CHRONICLE_CHARS:
            if not picked:
                picked.append(line[:WORLD_CHRONICLE_CHARS].rstrip())
            break
        picked.append(line)
        used += len(line)
    picked.reverse()
    return picked


def _legacy_row(hero: dict[str, Any]) -> str:
    """Строка наследия: «- Имя (раса, класс, N ур.) — судьба · спутники: …» — из того, что есть."""
    name = str(hero.get("name") or "").strip()[:60]
    bits = [str(hero.get(k) or "").strip()[:40] for k in ("race", "class")]
    bits = [b for b in bits if b]
    level = hero.get("level")
    if isinstance(level, int) and not isinstance(level, bool) and level > 0:
        bits.append(f"{min(level, 99)} ур.")
    head = name + (f" ({', '.join(bits)})" if bits else "")
    fate = str(hero.get("fate") or "").strip()[:200]
    mates = hero.get("companions") if isinstance(hero.get("companions"), list) else []
    mates = [str(x).strip()[:40] for x in mates if str(x).strip()][:6]
    tail = f" — {fate}" if fate else ""
    if mates:
        tail += f" · спутники: {', '.join(mates)}"
    return f"- {head}{tail}"


def world_block(game: dict[str, Any]) -> str:
    """Мир кампании в промпте мастера: летопись мира и наследие прошлых героев.

    Читается с диска при каждом сборе промпта — свежий для всех партий кампании. Итог и
    наследие самой партии не показываем: для неё это не прошлое мира, а её собственный
    путь. Нет файла кампании — пустая строка: партия работает как самостоятельная.
    """
    campaign = storage.load_campaign(game.get("campaign_id") or "")
    if not campaign:
        return ""
    blocks: list[str] = []
    entries = _world_chronicle(campaign, game.get("id"))
    if entries:
        blocks.append("ЛЕТОПИСЬ МИРА (итоги прошлых партий этого мира — установленные факты, "
                      "случившиеся до героя; не пересказывай заново):\n" + "\n".join(entries))
    heroes = [h for h in campaign.get("legacy") or []
              if isinstance(h, dict) and h.get("game_id") and h.get("game_id") != game.get("id")
              and str(h.get("name") or "").strip()]
    if heroes:
        blocks.append("НАСЛЕДИЕ ПРОШЛЫХ ГЕРОЕВ (их дела и имена в мире известны; вспоминай, "
                      "когда это уместно):\n" + "\n".join(_legacy_row(h) for h in heroes[-LEGACY_ROWS:]))
    return "\n\n".join(blocks)


def _to_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _companions(game: dict[str, Any]) -> list[str]:
    """Кто шёл с героем: спутник партии и герои остальных игроков мультиплеера."""
    names: list[str] = []
    comp = game.get("companion") if isinstance(game.get("companion"), dict) else {}
    name = str(comp.get("name") or "").strip()[:40]
    if name:
        names.append(name)
    players = game.get("mp").get("players") if isinstance(game.get("mp"), dict) else None
    for p in players or []:
        hero = p.get("hero") if isinstance(p, dict) and not p.get("is_host") else None
        name = str((hero or {}).get("name") or "").strip()[:40] if isinstance(hero, dict) else ""
        if name and name not in names:
            names.append(name)
    return names[:8]


def _tail(game: dict[str, Any]) -> str:
    """Последние сообщения партии — чем они были, в том же виде, что читает летописец."""
    def who(m: dict) -> str:
        if m.get("role") == "user":
            return str(m.get("who") or "Герой")[:40]   # в мультиплеере действие подписано игроком
        if m.get("role") == "assistant":
            return "Мастер"
        if m.get("role") == "companion":
            return str(m.get("name") or "Спутник")[:40]
        return "Кости"

    msgs = [m for m in game.get("messages") or [] if isinstance(m, dict) and not m.get("archived")]
    if not msgs:   # всё уже сжато в летопись партии — берём последние сообщения из архива
        msgs = [m for m in game.get("messages") or [] if isinstance(m, dict)]
    lines = [f"{who(m)}: {str(m.get('content') or '')[:400]}" for m in msgs[-LEGACY_TAIL:]]
    return "\n".join(lines)[:3000]


def _short_summary(game: dict[str, Any], hero: dict[str, Any]) -> str:
    """Краткий итог без мастера: герой и его судьба, ходы, квесты, последняя сцена."""
    msgs = [m for m in game.get("messages") or [] if isinstance(m, dict)]
    turns = sum(1 for m in msgs if m.get("role") == "user")
    quests = [q for q in game.get("quests") or [] if isinstance(q, dict)]
    done = sum(1 for q in quests if q.get("status") == "done")
    failed = sum(1 for q in quests if q.get("status") == "failed")
    text = f"{hero['name']} — {hero['fate']}. Ходов: {turns}; квесты: выполнено {done}, провалено {failed}."
    last = next((str(m.get("content") or "").strip() for m in reversed(msgs)
                 if m.get("role") == "assistant" and str(m.get("content") or "").strip()), "")
    if last:
        text += f" Последняя сцена: {last[:300]}"
    return text


def _cut_summary(text: str) -> str:
    """Недописанный итог мастера: целые предложения, если их набралось достаточно.

    Живой замер 25.12.2026: на медленной думающей модели итог пишется дольше лимита, и
    обрыв приходится на готовый на две трети текст — жалко выбрасывать. Последнее
    предложение без точки отбрасывается; обрывок короче LEGACY_CUT_MIN — тоже: три слова
    летописца хуже честного запасного итога.
    """
    text = text.strip()
    last = max(text.rfind(ch) for ch in ".!?…")
    while last + 1 < len(text) and text[last + 1] in '»")':   # закрывающая кавычка — часть предложения
        last += 1
    return text[:last + 1] if last + 1 >= LEGACY_CUT_MIN else ""


async def _legacy_and_summary(game: dict[str, Any]) -> dict[str, Any]:
    """Наследие героя и итог партии. Мастер подводит итог один раз; пустой ответ —
    краткий итог, помеченный запасным (на экране кампании его поправят). Таймаут или
    обрыв связи посреди ответа — написанное остаётся целыми предложениями (источник cut)."""
    char = game.get("character") if isinstance(game.get("character"), dict) else {}
    name = str(char.get("name") or "").strip()[:60]
    if not name or not game.get("messages"):
        return {"legacy": None, "entry": None, "source": "none"}
    dead = _to_int(char.get("hp"), 1) <= 0
    hero = {"game_id": game["id"], "name": name,
            "race": str(char.get("race") or "").strip()[:40], "class": str(char.get("class") or "").strip()[:40],
            "level": max(1, min(99, _to_int(char.get("level"), 1))),
            "fate": "пал" if dead else "завершил путь",
            "companions": _companions(game), "ts": _now()}
    folk = ", ".join(x for x in (hero["race"], hero["class"]) if x)
    line = f"{name}{', ' + folk if folk else ''}, {hero['level']} уровень. Партия окончена: герой {hero['fate']}."
    text, source = "", "fallback"
    parts: list[str] = []   # написанное копится здесь — его видно и после отмены по таймауту

    async def write() -> None:
        async for tok in gm.party_summary(line, str(game.get("chronicle") or "").strip()[-2000:], _tail(game)):
            parts.append(tok)

    try:
        await asyncio.wait_for(write(), timeout=LEGACY_TIMEOUT)
        text = "".join(parts).strip()
        if text:
            source = "model"
    except Exception:   # LLMError, обрыв связи, таймаут — мир не остаётся без итога
        text = _cut_summary("".join(parts))
        if text:
            source = "cut"
    if not text:
        text = _short_summary(game, hero)
    return {"legacy": hero, "source": source,
            "entry": {"game_id": game["id"], "title": str(game.get("title") or "")[:60],
                      "ts": _now(), "text": text[:LEGACY_MAX], "source": source}}


def _replace_or_append(rows: list, row: dict) -> None:
    """Записи ключованы по id партии: повторное завершение обновляет, а не дублирует."""
    for i, old in enumerate(rows):
        if isinstance(old, dict) and old.get("game_id") == row["game_id"]:
            rows[i] = row
            return
    rows.append(row)


def _merge_lore(campaign: dict[str, Any], entries: Any) -> tuple[int, int]:
    """Знания партии → канон: по заголовку; у совпавшей записи остаётся более длинный текст."""
    canon = campaign.setdefault("lore", [])
    index = {str(e.get("title") or "").strip().lower(): i for i, e in enumerate(canon) if isinstance(e, dict)}
    added = updated = 0
    for e in canon_lore(entries):
        key = e["title"].lower()
        if key in index:
            cur = canon[index[key]]
            changed = False
            if key.casefold() not in campaign.get("fact_sources", {}) and len(e["content"]) > len(str(cur.get("content") or "")):
                cur["content"] = e["content"]
                changed = True
            for field in ("portrait", "anchor"):   # портрет и якорь у канона появляются, только если их не было
                if e[field] and not cur.get(field):
                    cur[field] = e[field]
                    changed = True
            updated += int(changed)
        elif len(canon) < CAMPAIGN_LORE:
            canon.append(e)
            index[key] = len(canon) - 1
            added += 1
    return added, updated


def _merge_codex(campaign: dict[str, Any], entries: Any) -> tuple[int, int]:
    canon = campaign.setdefault("codex", [])
    index = {str(e.get("title") or "").strip().lower(): i for i, e in enumerate(canon) if isinstance(e, dict)}
    added = updated = 0
    for e in canon_codex(entries):
        key = e["title"].lower()
        if key in index:
            cur = canon[index[key]]
            if len(e["text"]) > len(str(cur.get("text") or "")):
                cur["text"] = e["text"]
                updated += 1
        elif len(canon) < CAMPAIGN_CODEX:
            canon.append(e)
            index[key] = len(canon) - 1
            added += 1
    return added, updated


async def contribute(game: dict[str, Any]) -> dict[str, Any] | None:
    """Вклад завершённой партии в мир кампании; None — партия самостоятельная или мир пропал.

    Итог и наследие считаются первыми: мастер думает, и за это время кампанию могли
    поправить в другой вкладке — канон сливается уже после вызова модели, с чтением
    и записью подряд, без ожиданий между ними.
    """
    cid = game.get("campaign_id") or ""
    if not storage.load_campaign(cid):
        return None
    done = await _legacy_and_summary(game)
    campaign = storage.load_campaign(cid)
    if not campaign:
        return None   # кампанию удалили, пока мастер подводил итог
    lore_added, lore_updated = _merge_lore(campaign, game.get("lore"))
    codex_added, codex_updated = _merge_codex(campaign, game.get("codex"))
    from . import atlas, journal
    atlas.contribute(campaign, game)
    journal.contribute(campaign, game)
    if done["legacy"]:
        _replace_or_append(campaign.setdefault("legacy", []), done["legacy"])
    if done["entry"]:
        _replace_or_append(campaign.setdefault("chronicle", []), done["entry"])
    for member in campaign.get("games") or []:
        if isinstance(member, dict) and member.get("id") == game["id"]:
            member["title"] = str(game.get("title") or "")[:60]
    storage.save_campaign(campaign)
    entry = done["entry"] or {}
    return {"id": campaign["id"], "title": campaign["title"],
            "lore_added": lore_added, "lore_updated": lore_updated,
            "codex_added": codex_added, "codex_updated": codex_updated,
            "legacy": done["legacy"], "summary": entry.get("text", ""), "summary_source": done["source"]}


@router.get("/api/campaigns")
async def list_campaigns() -> dict[str, Any]:
    """Сводки кампаний — карточки в лобби."""
    return {"campaigns": storage.list_campaigns()}


@router.post("/api/campaigns")
async def start_campaign(req: StartCampaignReq) -> dict[str, Any]:
    """Начать кампанию с существующей партии: её мир — канон, она — первый рассказ."""
    game = storage.load(req.game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("campaign_id"):
        raise HTTPException(409, "партия уже в кампании")
    campaign = start_from_game(game, req.title)
    return {"campaign": campaign, "game_id": game["id"]}


@router.post("/api/campaigns/{campaign_id}/games")
async def new_campaign_game(campaign_id: str, req: CampaignGameReq) -> dict[str, Any]:
    """Новая партия в этом мире — с копией канона; герой создаётся как обычно."""
    campaign = storage.load_campaign(campaign_id)
    if not campaign:
        raise HTTPException(404, "кампания не найдена")
    return seed_party(campaign, req.title, req.mode, req.length, req.master)


def _world_or_404(campaign_id: str) -> dict[str, Any]:
    campaign = storage.load_campaign(campaign_id)
    if not campaign:
        raise HTTPException(404, "кампания не найдена")
    return campaign


def _row_or_404(campaign: dict[str, Any], key: str, game_id: str, what: str) -> dict[str, Any]:
    row = next((r for r in campaign.get(key) or []
                if isinstance(r, dict) and r.get("game_id") == game_id), None)
    if row is None:
        raise HTTPException(404, f"{what} не найден")
    return row


@router.get("/api/campaigns/{campaign_id}")
async def get_campaign(campaign_id: str) -> dict[str, Any]:
    """Книга мира для экрана кампании: сама кампания, живые партии и пропавшие члены.

    Партии берутся из списка storage по полю campaign_id, а не по журналу кампании:
    восстановленная из бэкапа партия — тоже часть мира. Член журнала без файла
    партии — пропавший: его итог и наследие остаются в книге.
    """
    campaign = _world_or_404(campaign_id)
    parties = [{"id": g["id"], "title": g.get("title", ""), "hero": g.get("character") or "",
                "status": g.get("status", "active"), "messages": g.get("messages", 0),
                "updated_at": g.get("updated_at", "")}
               for g in storage.list_games() if g.get("campaign_id") == campaign_id]
    known = {p["id"] for p in parties}
    missing = [{"id": str(m.get("id") or ""), "title": str(m.get("title") or "")}
               for m in campaign.get("games") or [] if isinstance(m, dict) and str(m.get("id") or "") not in known]
    return {"campaign": campaign, "parties": parties, "missing": missing}


@router.patch("/api/campaigns/{campaign_id}")
async def patch_campaign(campaign_id: str, req: CampaignWorldReq) -> dict[str, Any]:
    """Имя и описание мира. Имя — заодно имя сеттинга: его получают новые партии."""
    campaign = _world_or_404(campaign_id)
    if req.title is None and req.description is None:
        raise HTTPException(422, "нужно имя или описание мира")
    if req.title is not None:
        title = req.title.strip()[:60]
        if not title:
            raise HTTPException(400, "нужно имя мира")
        campaign["title"] = title
        campaign["setting"]["name"] = title
    if req.description is not None:
        campaign["setting"]["description"] = req.description.strip()[:2000]
    storage.save_campaign(campaign)
    return campaign


@router.put("/api/campaigns/{campaign_id}/lore")
async def put_campaign_lore(campaign_id: str, req: CampaignLoreReq) -> dict[str, Any]:
    """Канон знаний целиком — как знания партии: правка, выключение и закрепление на экране мира."""
    campaign = _world_or_404(campaign_id)
    campaign["lore"] = canon_lore(req.lore, CAMPAIGN_LORE)
    storage.save_campaign(campaign)
    return {"lore": campaign["lore"]}


@router.put("/api/campaigns/{campaign_id}/codex")
async def put_campaign_codex(campaign_id: str, req: CampaignCodexReq) -> dict[str, Any]:
    campaign = _world_or_404(campaign_id)
    campaign["codex"] = canon_codex(req.codex, CAMPAIGN_CODEX)
    storage.save_campaign(campaign)
    return {"codex": campaign["codex"]}


@router.put("/api/campaigns/{campaign_id}/chronicle/{game_id}")
async def put_chronicle_entry(campaign_id: str, game_id: str, req: ChronicleTextReq) -> dict[str, Any]:
    """Поправить итог партии в летописи мира — прежде всего запасный итог; помечается ручным."""
    campaign = _world_or_404(campaign_id)
    entry = _row_or_404(campaign, "chronicle", game_id, "итог партии")
    text = req.text.strip()
    if not text:
        raise HTTPException(400, "итог пуст")
    entry["text"] = text[:LEGACY_MAX]
    entry["source"] = "manual"
    storage.save_campaign(campaign)
    return {"chronicle": campaign["chronicle"]}


@router.delete("/api/campaigns/{campaign_id}/chronicle/{game_id}")
async def delete_chronicle_entry(campaign_id: str, game_id: str) -> dict[str, Any]:
    campaign = _world_or_404(campaign_id)
    _row_or_404(campaign, "chronicle", game_id, "итог партии")
    campaign["chronicle"] = [e for e in campaign["chronicle"] if not (isinstance(e, dict) and e.get("game_id") == game_id)]
    storage.save_campaign(campaign)
    return {"chronicle": campaign["chronicle"]}


@router.put("/api/campaigns/{campaign_id}/legacy/{game_id}")
async def put_legacy_entry(campaign_id: str, game_id: str, req: dict[str, Any]) -> dict[str, Any]:
    """Правка героя наследия — поле за полём: меняются только переданные.

    Тело — словарь без схемы: поле class в модели Питона не назвать.
    """
    campaign = _world_or_404(campaign_id)
    hero = _row_or_404(campaign, "legacy", game_id, "герой наследия")
    if "name" in req:
        name = str(req["name"] or "").strip()[:60]
        if not name:
            raise HTTPException(400, "нужно имя героя")
        hero["name"] = name
    if "race" in req:
        hero["race"] = str(req["race"] or "").strip()[:40]
    if "class" in req:
        hero["class"] = str(req["class"] or "").strip()[:40]
    if "level" in req:
        try:
            hero["level"] = max(1, min(99, int(req["level"])))
        except (TypeError, ValueError):
            pass   # не число — уровень не трогаем
    if "fate" in req:
        hero["fate"] = str(req["fate"] or "").strip()[:200]
    storage.save_campaign(campaign)
    return {"legacy": campaign["legacy"]}


@router.delete("/api/campaigns/{campaign_id}/legacy/{game_id}")
async def delete_legacy_entry(campaign_id: str, game_id: str) -> dict[str, Any]:
    campaign = _world_or_404(campaign_id)
    _row_or_404(campaign, "legacy", game_id, "герой наследия")
    campaign["legacy"] = [h for h in campaign["legacy"] if not (isinstance(h, dict) and h.get("game_id") == game_id)]
    storage.save_campaign(campaign)
    return {"legacy": campaign["legacy"]}


def card_lore(entries: Any) -> list[dict[str, Any]]:
    """Знания канона — в переносимой форме карточки: без портрета и якоря.

    Портрет — имя файла в папке партии на своей машине; в чужой его нет.
    """
    return [{k: v for k, v in e.items() if k not in ("portrait", "anchor")} for e in canon_lore(entries)]


def campaign_card(campaign: dict[str, Any]) -> dict[str, Any]:
    """Карточка мира кампании — тот же формат skazitel-card-1, что у партии.

    Уходит мир (имя, описание, режим, канон знаний), а не его история: летопись, наследие
    и список партий остаются дома. Кодекс — необязательное поле: его нет, когда канон
    кодекса пуст. Читает его games.import_card — и с флажком «начать кампанию» строит
    из карточки книгу мира (start_from_card).
    """
    card = {"format": "skazitel-card-1",
            "title": campaign["title"],
            "description": campaign["setting"].get("description", ""),
            "mode": campaign.get("mode", "classic"),
            "lore": card_lore(campaign.get("lore"))}
    codex = [{"kind": e["kind"], "title": e["title"], "text": e["text"]} for e in canon_codex(campaign.get("codex"))]
    if codex:
        card["codex"] = codex
    return card


@router.get("/api/campaigns/{campaign_id}/export/card")
async def export_campaign_card(campaign_id: str) -> Response:
    """Карточка мира кампании файлом — как карточка партии."""
    campaign = _world_or_404(campaign_id)
    from .games import _card_response
    return _card_response(campaign_card(campaign))


@router.delete("/api/campaigns/{campaign_id}")
async def delete_campaign(campaign_id: str) -> dict[str, Any]:
    """Удалить книгу мира. Партии остаются: каждая становится самостоятельной.

    Летопись, наследие и канон уходят вместе с книгой: у партий своих копий летописи и
    наследия нет (они читались с диска на каждом ходу), а знания и кодекс — свои.
    Отвязываются все партии с этим campaign_id, а не только члены журнала: восстановленная
    из бэкапа партия — тоже часть мира.
    """
    campaign = _world_or_404(campaign_id)
    detached = 0
    for row in storage.list_games():
        if row.get("campaign_id") != campaign_id or not storage._safe_id(row["id"]):
            continue
        game = storage.load(row["id"])
        if game and game.get("campaign_id") == campaign_id:
            game["campaign_id"] = ""
            storage.save(game)
            detached += 1
    storage.delete_campaign(campaign_id)
    return {"ok": True, "title": campaign["title"], "detached": detached}
