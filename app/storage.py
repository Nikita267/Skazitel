"""Сейвы: одна партия — один JSON в saves/. Схема сейва с версией: старые партии
доводятся до текущей схемы при чтении — в одном месте, а не setdefault по коду."""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import config

BACKUP_KEEP = 10  # сколько прошлых версий партии держим в saves/<id>/backups/
_BACKUP_NAME_RE = re.compile(r"save_\d{8}_\d{6}_[0-9a-f]{4}\.json")


# ---------- версия схемы сейва ----------
# Схема 0 — сейвы без поля schema_version: всё, что записано до сцены 4. Поля появлялись
# по мере развития, и каждый узел кода дописывал недостающие себе сам. Схема 1 — состав
# обязательных полей зафиксирован (_defaults), остальное читается с запасным значением.
# Новое поле партии: должно быть всегда — добавить в _defaults() и в новый шаг _to_vN
# (подняв SCHEMA_VERSION); отсутствие означает значение по умолчанию — читать с .get(…).
# Схема описывает только партию: у героя, мультиплеера и сообщений «нет поля» значит «по умолчанию».
SCHEMA_VERSION = 1


def _defaults() -> dict[str, Any]:
    """Поля, которые есть у каждой партии текущей схемы, со значениями по умолчанию.

    Единственный источник для new_game и миграций. Полей партии может не быть
    (отсутствие = значение по умолчанию): mp (одиночная партия), companion, sampler,
    ref_portrait, dice_crit (правило критических бросков), chronicle, authors_note.
    """
    return {
        "character": None,
        "messages": [],          # {role: user|assistant|companion|system_roll, content, ts, roll?}
        "lore": [],              # [{title, keywords, content, enabled}] — знания мира
        "quests": [],            # [{title, status, note}]
        "xp": 0,
        "images": [],            # {file, prompt, mode, ts}
        "favorite": False,       # избранное в списке партий
        "status": "active",      # active | finished
        "master_mode": "ai",     # кто ведёт: ai | human (тогда ИИ отыгрывает героя)
        # Волна 1: главы, тома памяти, кодекс, стоп-темы
        "chapters": [],        # [{id, title, start, ts}] — start = индекс сообщения
        "chapter_size": 8,     # ходов мастера на главу
        "memory_prompt": "",   # что обязательно сохранить при сжатии летописи
        "volumes": [],         # [{id, ts, turns: [from, to], prompt}] — история томов
        "codex": [],           # [{id, kind: location|item|npc, title, text, first_chapter}]
        "taboos": [],          # [{id, title, items: [строки]}] — стоп-темы сюжета
    }


def _backfill_lore_keywords(game: dict[str, Any]) -> None:
    """Дополнить ключи записей знаний, созданных до появления разбора по словам.

    Было: «Лариса, старшая инженер» -> ключ ["лариса, старшая инженер"] (в тексте не найдётся).
    Стало: ["лариса", "инженер", ...]. Портреты и прочие поля не трогаются.
    """
    from .turn import _lore_keywords  # на месте: turn сам импортирует storage

    for e in game["lore"]:
        if not isinstance(e, dict) or not isinstance(e.get("title"), str):
            continue
        old = e.get("keywords")
        merged = list(old) if isinstance(old, list) else []
        # добавляем только новые ключи, существующие не теряем
        for k in _lore_keywords(e["title"], [x for x in merged if isinstance(x, str)]):
            if k not in merged:
                merged.append(k)
        if merged != old:
            e["keywords"] = merged[:14]


def _to_v1(game: dict[str, Any]) -> None:
    """Схема 0 -> 1: партия, записанная до появления версии схемы.

    Дописывает то, что до этого каждый узел кода ставил себе сам через setdefault
    по месту: обязательные поля и ключи записей знаний.
    """
    for key, default in _defaults().items():
        # список, который не список (null, испорченное значение), заменяем пустым:
        # терять в нём нечего, а чтение партии он ронял бы
        broken = isinstance(default, list) and not isinstance(game.get(key), list)
        if broken or key not in game:
            game[key] = copy.deepcopy(default)
    _backfill_lore_keywords(game)


MIGRATIONS: list[Callable[[dict[str, Any]], None]] = [_to_v1]   # MIGRATIONS[k] ведёт схему k -> k+1


def migrate(game: Any) -> Any:
    """Довести партию до текущей схемы — на месте; каждое чтение сейва идёт через сюда.

    Нет поля schema_version — схема 0. Партию из более новой программы не трогаем:
    её поля этому коду неизвестны. Партия текущей схемы не меняется.
    """
    if not isinstance(game, dict):
        return game
    version = game.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 0:
        version = 0
    if version >= SCHEMA_VERSION:
        return game
    for step in MIGRATIONS[version:]:
        step(game)
    game["schema_version"] = SCHEMA_VERSION
    return game


def _path(game_id: str) -> Path:
    return config.saves_dir / f"{game_id}.json"


def new_game(title: str, setting_key: str, custom_desc: str = "", mode: str = "classic",
             length: str = "normal") -> dict[str, Any]:
    from .gm import SETTINGS
    setting = dict(SETTINGS.get(setting_key, SETTINGS["custom"]))
    if custom_desc:
        setting = {"name": setting["name"], "description": custom_desc}
    return {
        "schema_version": SCHEMA_VERSION,
        "id": uuid.uuid4().hex[:12],
        "title": title or "Без названия",
        "setting": setting,
        "mode": mode if mode in ("classic", "novel", "hardcore") else "classic",
        "length": length if length in ("short", "normal", "long") else "normal",
        **_defaults(),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }


def _backup(game_id: str) -> None:
    """Сохранить текущую версию файла партии перед перезаписью (по кругу, BACKUP_KEEP штук).

    Защищает от испорченной записи и неудачных откатов: прошлая версия всегда
    лежит в saves/<id>/backups/, восстановление — скопировать файл поверх
    saves/<id>.json.
    """
    p = _path(game_id)
    if not p.exists():
        return
    try:
        bdir = config.saves_dir / game_id / "backups"
        bdir.mkdir(parents=True, exist_ok=True)
        name = f"save_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}.json"
        shutil.copy2(p, bdir / name)
        olds = sorted(bdir.glob("save_*.json"), key=lambda x: x.name)
        for old in olds[:-BACKUP_KEEP] if BACKUP_KEEP > 0 else olds:
            old.unlink(missing_ok=True)
    except Exception:
        pass  # сбой бэкапа не должен ломать само сохранение


def save(game: dict[str, Any]) -> None:
    if not _safe_id(str(game.get("id") or "")):
        raise ValueError("некорректный id партии — запись вне saves/ запрещена")
    game["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _backup(game["id"])
    # атомарно: временный файл + os.replace — обрыв записи не портит сейв
    p = _path(game["id"])
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(game, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def load(game_id: str) -> dict[str, Any] | None:
    if not _safe_id(game_id):
        return None   # обход пути (..%5C) и чужие файлы saves (achievements, heroes) — не партия
    p = _path(game_id)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None   # битый сейв: эндпоинты ответят 404, путь восстановления через бэкапы жив
    if not isinstance(data, dict):
        return None   # JSON есть, но это не партия — тот же путь, что у битого
    return migrate(data)


def list_backups(game_id: str) -> list[dict[str, Any]]:
    """Версии партии из saves/<id>/backups/ (свежие сверху) с краткой сводкой."""
    bdir = config.saves_dir / game_id / "backups"
    if not bdir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for f in sorted(bdir.glob("save_*.json"), key=lambda x: x.name, reverse=True):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue  # повреждённый бэкап в списке не показываем
        out.append({"file": f.name,
                    "messages": len(data.get("messages", [])),
                    "updated_at": data.get("updated_at", ""),
                    "xp": data.get("xp", 0)})
    return out


def restore_backup(game_id: str, fname: str) -> bool:
    """Восстановить версию из бэкапа поверх сейва.

    Текущее состояние ПЕРЕД восстановлением само становится бэкапом —
    откат отката возможен, данные не теряются.
    """
    if not _BACKUP_NAME_RE.fullmatch(fname or ""):
        return False
    src = config.saves_dir / game_id / "backups" / fname
    if not src.is_file() or not _path(game_id).exists():
        return False
    _backup(game_id)
    shutil.copy2(src, _path(game_id))
    return True


def load_by_invite(token: str) -> dict[str, Any] | None:
    """Партия по токену приглашения к мультиплееру (скан сейвов — их локально немного)."""
    if not isinstance(token, str) or not token:
        return None
    for p in config.saves_dir.glob("*.json"):
        try:
            g = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        mp = g.get("mp")
        if isinstance(mp, dict) and mp.get("invite_token") == token:
            return migrate(g)
    return None


def _safe_id(game_id: str) -> bool:
    """Id партии — 12 hex-символов. Защита от '../' и посторонних путей."""
    return isinstance(game_id, str) and len(game_id) == 12 and all(c in "0123456789abcdef" for c in game_id)


def delete(game_id: str) -> bool:
    """Удалить партию: JSON и папку с её иллюстрациями."""
    if not _safe_id(game_id):
        return False
    p = _path(game_id)
    if not p.exists():
        return False
    p.unlink()
    # картинки партии лежат в saves/<id>/images — убираем вместе с партией
    img_dir = config.saves_dir / game_id
    if img_dir.is_dir() and img_dir.resolve().parent == config.saves_dir.resolve():
        shutil.rmtree(img_dir, ignore_errors=True)
    return True


def list_games() -> list[dict[str, Any]]:
    import json
    games = []
    for p in sorted(config.saves_dir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            g = migrate(json.loads(p.read_text(encoding="utf-8")))
            games.append({
                "id": g["id"], "title": g["title"],
                "setting": g.get("setting", {}).get("name", ""),
                "mode": g.get("mode", "classic"),
                "character": (g.get("character") or {}).get("name", ""),
                "updated_at": g.get("updated_at", ""),
                "messages": len(g.get("messages", [])),
                "favorite": bool(g.get("favorite")),
                "status": g.get("status", "active"),
            })
        except Exception:
            continue
    return games


# ---------- библиотека героев (аналог персон ST): листы для новых партий ----------

def _heroes_dir() -> Path:
    return config.saves_dir / "heroes"


def save_hero(character: dict[str, Any]) -> dict[str, Any]:
    """Положить лист героя в библиотеку saves/heroes/, вернуть запись целиком."""
    _heroes_dir().mkdir(parents=True, exist_ok=True)
    hero = {"id": uuid.uuid4().hex[:12],
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "character": character}
    (_heroes_dir() / f"{hero['id']}.json").write_text(
        json.dumps(hero, ensure_ascii=False, indent=1), encoding="utf-8")
    return hero


def list_heroes() -> list[dict[str, Any]]:
    heroes = []
    for p in sorted(_heroes_dir().glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            h = json.loads(p.read_text(encoding="utf-8"))
            if h.get("id") and h.get("character"):
                heroes.append(h)
        except Exception:
            continue
    return heroes


def delete_hero(hero_id: str) -> bool:
    if not _safe_id(hero_id):
        return False
    p = _heroes_dir() / f"{hero_id}.json"
    if not p.exists():
        return False
    p.unlink()
    return True


# ---------- достижения: глобальные вехи по всем партиям ----------

def _achv_path() -> Path:
    return config.saves_dir / "achievements.json"


def load_unlocked() -> dict[str, str]:
    """Открытые достижения: {id: дата-время}."""
    try:
        data = json.loads(_achv_path().read_text(encoding="utf-8"))
        if isinstance(data.get("unlocked"), dict):
            return {str(k): str(v) for k, v in data["unlocked"].items()}
    except Exception:
        pass
    return {}


def save_unlocked(unlocked: dict[str, str]) -> None:
    """Атомарно записать набор открытых достижений."""
    p = _achv_path()
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({"unlocked": unlocked}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, p)


def gather_stats() -> dict[str, int]:
    """Сводная статистика по всем сейвам и библиотеке — топливо достижений.

    Один проход по saves/*.json (как list_games), битые файлы пропускаются.
    """
    stats = {"games": 0, "finished": 0, "turns": 0, "rolls": 0, "level": 0,
             "quests_done": 0, "lore": 0, "images": 0, "heroes": 0}
    for p in config.saves_dir.glob("*.json"):
        try:
            g = json.loads(p.read_text(encoding="utf-8"))
            # служебные файлы (achievements.json) и структурно битые сейвы пропускаем
            if not isinstance(g, dict) or not isinstance(g.get("id"), str):
                continue
            g = migrate(g)
            stats["games"] += 1
            if g.get("status") == "finished":
                stats["finished"] += 1
            msgs = g.get("messages") or []
            # ход = действие игрока (ответ мастера — часть того же хода)
            stats["turns"] += sum(1 for m in msgs if isinstance(m, dict) and m.get("role") == "user")
            stats["rolls"] += sum(1 for m in msgs if isinstance(m, dict) and m.get("roll"))
            char = g.get("character") or {}
            stats["level"] = max(stats["level"], int(char.get("level") or 1))
            stats["quests_done"] += sum(1 for q in g.get("quests") or []
                                         if isinstance(q, dict) and q.get("status") == "done")
            stats["lore"] += len(g.get("lore") or [])
            stats["images"] += len(g.get("images") or [])
        except Exception:
            continue
    try:
        stats["heroes"] = len(list_heroes())
    except Exception:
        pass
    return stats
