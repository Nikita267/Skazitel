"""Сейвы: одна партия — один JSON в saves/."""
from __future__ import annotations

import json
import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import config

BACKUP_KEEP = 10  # сколько прошлых версий партии держим в saves/<id>/backups/


def _path(game_id: str) -> Path:
    return config.saves_dir / f"{game_id}.json"


def new_game(title: str, setting_key: str, custom_desc: str = "", mode: str = "classic",
             length: str = "normal") -> dict[str, Any]:
    from .gm import SETTINGS
    setting = dict(SETTINGS.get(setting_key, SETTINGS["custom"]))
    if custom_desc:
        setting = {"name": setting["name"], "description": custom_desc}
    return {
        "id": uuid.uuid4().hex[:12],
        "title": title or "Без названия",
        "setting": setting,
        "mode": mode if mode in ("classic", "novel", "hardcore") else "classic",
        "length": length if length in ("short", "normal", "long") else "normal",
        "character": None,
        "messages": [],          # {role: user|assistant|system_roll, content, ts, roll?}
        "quests": [],
        "xp": 0,
        "images": [],            # {file, prompt, mode, ts}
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
    game["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _backup(game["id"])
    # атомарно: временный файл + os.replace — обрыв записи не портит сейв
    p = _path(game["id"])
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(game, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def load(game_id: str) -> dict[str, Any] | None:
    p = _path(game_id)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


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
            g = json.loads(p.read_text(encoding="utf-8"))
            games.append({
                "id": g["id"], "title": g["title"],
                "setting": g.get("setting", {}).get("name", ""),
                "mode": g.get("mode", "classic"),
                "character": (g.get("character") or {}).get("name", ""),
                "updated_at": g.get("updated_at", ""),
                "messages": len(g.get("messages", [])),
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
