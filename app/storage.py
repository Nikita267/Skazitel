"""Сейвы: одна партия — один JSON в saves/."""
from __future__ import annotations

import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import config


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


def save(game: dict[str, Any]) -> None:
    game["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _path(game["id"]).write_text(
        __import__("json").dumps(game, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def load(game_id: str) -> dict[str, Any] | None:
    p = _path(game_id)
    if not p.exists():
        return None
    return __import__("json").loads(p.read_text(encoding="utf-8"))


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
