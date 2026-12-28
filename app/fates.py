"""Другие судьбы: локальная история изменений, именованные точки и развилки.

Одна база SQLite на партию. Полное состояние нужно лишь для сравнения со
следующей записью, в истории остаются изменения. Указатели на сохранения
и варианты ходов независимы от нумерации сообщений и секунд на часах.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import uuid
import zlib
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from . import storage
from .access import require_editor
from .config import config
from .games import _IMAGE_NAME_RE

router = APIRouter(prefix="/api/games/{game_id}/fates")
_log = logging.getLogger(__name__)


class FateReq(BaseModel):
    title: str = ""
    quick: bool = False


class BranchReq(BaseModel):
    title: str = ""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _root(gid: str) -> Path:
    if not storage._safe_id(gid):
        raise ValueError("неверный номер партии")
    root = config.saves_dir / gid / "fates"
    if root.resolve() != config.saves_dir.resolve() / gid / "fates":
        raise ValueError("путь истории вне папки партии")
    return root


@contextmanager
def _history(gid: str):
    root = _root(gid)
    try:
        root.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(root / "history.sqlite")) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS history (
                    rev INTEGER PRIMARY KEY, trail TEXT, variant TEXT, info TEXT, delta BLOB, digest TEXT, head BLOB
                );
                CREATE TABLE IF NOT EXISTS points (
                    id TEXT PRIMARY KEY, rev INTEGER, kind TEXT, title TEXT, created TEXT
                );
            """)
            yield db
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(500, "не удалось прочесть или записать историю партии") from exc
    except (ValueError, KeyError, TypeError, IndexError, zlib.error) as exc:
        raise HTTPException(409, "история повреждена, партия оставлена без изменений") from exc


def _encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _changes(old: Any, new: Any, path: list):
    """Пары [путь, значение], один путь — удаление ключа или хвоста списка."""
    if isinstance(new, dict) and isinstance(old, dict):
        for key in old.keys() - new.keys():
            yield [path + [key]]
        for key, value in new.items():
            if key not in old:
                yield [path + [key], value]
            else:
                yield from _changes(old[key], value, path + [key])
    elif isinstance(new, list) and isinstance(old, list):
        if len(new) < len(old):
            yield [path + [len(new)]]
        for i, value in enumerate(new):
            if i < len(old):
                yield from _changes(old[i], value, path + [i])
            else:
                yield [path + [i], value]
    elif type(old) is not type(new) or old != new:
        if isinstance(old, str) and isinstance(new, str) and old and new.startswith(old):
            yield [path, new[len(old):], "append"]
        else:
            yield [path, new]


def _apply(state: dict, delta: list) -> None:
    for path, *values in delta:
        target = state
        for key in path[:-1]:
            target = target[key]
        key = path[-1]
        if not values:
            if isinstance(target, list):
                del target[key:]
            else:
                del target[key]
        elif isinstance(target, list) and key == len(target):
            target.append(values[0])
        elif len(values) == 2:
            target[key] += values[0]
        else:
            target[key] = values[0]


def _read(db, gid: str, rev: int) -> dict:
    state = {}
    for delta, digest in db.execute("SELECT delta, digest FROM history WHERE rev<=? ORDER BY rev", (rev,)):
        _apply(state, json.loads(zlib.decompress(delta)))
    if not state or hashlib.sha256(_encode(state)).hexdigest() != digest:
        raise ValueError("нарушена цепочка изменений")
    game = state["game"]
    if game["id"] != gid or game.get("schema_version", 0) > storage.SCHEMA_VERSION:
        raise HTTPException(409, "снимок другой партии или более новой версии игры")
    storage.migrate(game)
    return state


def _image_names(value: Any):
    """Включаем также портреты и фоны в дополнительных разделах сейва."""
    if isinstance(value, dict):
        for item in value.values():
            yield from _image_names(item)
    elif isinstance(value, list):
        for item in value:
            yield from _image_names(item)
    elif isinstance(value, str) and _IMAGE_NAME_RE.fullmatch(value):
        yield value


def _copy(src: Path, dest: Path):
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(uuid.uuid4().hex + ".tmp")
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def _assets(game: dict, world: dict | None, old: dict) -> dict:
    """Сервер даёт иллюстрациям уникальные имена. Не перечитываем старые PNG на каждом ходу."""
    gid = game["id"]
    root = _root(gid) / "assets"
    members = [r.get("id") for r in (world or {}).get("games", []) if isinstance(r, dict)]
    canon = set(_image_names((world or {}).get("lore")))
    result = {}
    for name in set(_image_names(game)) | canon:
        if name in old and old[name]:
            result[name] = old[name]
            continue
        result[name] = ""
        for owner in ([gid] + members if name in canon else [gid]):
            if not storage._safe_id(owner):
                continue
            src = config.saves_dir / owner / "images" / name
            if not src.is_file() or src.resolve() != config.saves_dir.resolve() / owner / "images" / name:
                continue
            digest = hashlib.sha256(src.read_bytes()).hexdigest()
            if not (root / digest).is_file():
                _copy(src, root / digest)
            result[name] = digest
            break
    return result


def _install_assets(gid: str, target: str, assets: dict) -> None:
    for name, digest in assets.items():
        if not digest:
            continue
        if not _IMAGE_NAME_RE.fullmatch(name) or len(digest) != 64 or not digest.isalnum():
            raise ValueError("неверное имя иллюстрации")
        src = _root(gid) / "assets" / digest
        dest = config.saves_dir / target / "images" / name
        if not src.is_file() or hashlib.sha256(src.read_bytes()).hexdigest() != digest:
            raise HTTPException(409, "иллюстрация снимка утрачена или повреждена")
        if dest.exists():
            if hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
                raise HTTPException(409, "в партии уже есть другая иллюстрация с таким именем")
        else:
            _copy(src, dest)


def _trail(messages: list, variant: int | None = None) -> str:
    # Архивация при сжатии летописи и заголовки глав меняются задним числом.
    rows = [[m.get(k) for k in ("role", "content", "ts", "who", "swipe_id")] for m in messages]
    if variant is not None:
        # У каждой перегенерации новое время, у стрелок — только номер и текст.
        last = messages[-1]
        content = (last.get("swipes") or [last["content"]])[variant]
        rows[-1] = ["assistant", content, variant]
    return hashlib.sha256(_encode(rows)).hexdigest()


def _summary(state: dict) -> dict:
    game = state["game"]
    messages = game["messages"]
    chapters = game.get("chapters") or []
    return {"turn": sum(m.get("role") == "assistant" for m in messages),
            "hero": str((game.get("character") or {}).get("name") or "")[:64],
            "xp": game.get("xp", 0), "excerpt": str(messages[-1].get("content") or "")[:220] if messages else "",
            "chapter": str(chapters[-1].get("title") or "")[:80] if chapters else "",
            "campaign": (state["campaign"] or {}).get("title", ""),
            "missing_images": sum(not d for d in state["assets"].values())}


def _mark(db, rev: int, kind: str, title: str) -> str:
    if kind == "quick":
        db.execute("DELETE FROM points WHERE kind='quick'")
    pid = uuid.uuid4().hex[:12]
    db.execute("INSERT INTO points VALUES (?,?,?,?,?)", (pid, rev, kind, title, _now()))
    return pid


def _capture(db, game: dict) -> int:
    last = db.execute("SELECT rev, trail, head, digest FROM history ORDER BY rev DESC LIMIT 1").fetchone()
    old = {}
    if last:
        raw = zlib.decompress(last[2])
        if hashlib.sha256(raw).hexdigest() != last[3]:
            raise ValueError("повреждена последняя запись")
        old = json.loads(raw)
    solo = {k: v for k, v in game.items() if k not in ("mp", "ctx", "updated_at")}
    world = storage.load_campaign(game.get("campaign_id"))
    state = {"game": solo, "campaign": world, "assets": _assets(solo, world, old.get("assets", {}))}
    raw = _encode(state)
    digest = hashlib.sha256(raw).hexdigest()
    if last and digest == last[3]:
        return last[0]
    trail = _trail(solo["messages"])
    changes = list(_changes(old, state, []))
    if last:
        db.execute("UPDATE history SET head=NULL WHERE rev=?", (last[0],))
        # Пока не начался следующий ход, правки героя, иллюстрации и заметки
        # обновляют автоснимок. Именованные точки остаются на прежней записи.
        if last[1] == trail:
            db.execute("DELETE FROM points WHERE rev=? AND kind='auto'", (last[0],))
    messages = solo["messages"]
    variant = None
    if messages and messages[-1].get("role") == "assistant":
        last = messages[-1]
        index = last.get("swipe_id", 0)
        if 0 <= index < len(last.get("swipes") or [last["content"]]):
            variant = _trail(messages, index)
    row = db.execute("INSERT INTO history(trail,variant,info,delta,digest,head) VALUES(?,?,?,?,?,?)",
                     (trail, variant, _encode(_summary(state)), zlib.compress(_encode(changes)),
                      digest, zlib.compress(raw, 1)))
    _mark(db, row.lastrowid, "auto", "")
    return row.lastrowid


def record(game: dict) -> None:
    """Вызывается после успешной записи партии. Сбой истории не прерывает ход."""
    if not game.get("character"):
        return
    try:
        with _history(game["id"]) as db:
            _capture(db, game)
    except Exception:
        _log.warning("Не удалось записать снимок партии %s", game.get("id"), exc_info=True)


def _return_to(game: dict, keep: int, variant: int | None = None) -> bool:
    if game.get("mp"):
        return False
    gid = game["id"]
    messages = game["messages"]
    try:
        with _history(gid) as db:
            n = keep
            if variant is not None:
                row = db.execute("SELECT rev FROM history WHERE variant=? ORDER BY rev DESC LIMIT 1",
                                 (_trail(messages, variant),)).fetchone()
            else:
                # Перед границей главы могут уже стоять действие игрока и броски.
                # Не перескакиваем через ответ без снимка в старой партии.
                while True:
                    row = db.execute("SELECT rev FROM history WHERE trail=? ORDER BY rev DESC LIMIT 1",
                                     (_trail(messages[:n]),)).fetchone()
                    if row or not n or messages[n - 1].get("role") == "assistant":
                        break
                    n -= 1
            if not row:
                return False
            state = _read(db, gid, row[0])
            _install_assets(gid, gid, state["assets"])
        restored = state["game"]
        restored["messages"].extend(messages[n:keep])
        if variant is not None:
            last = restored["messages"][-1]
            for key in ("swipes", "provider_swipes", "interrupted_swipes"):
                if key in messages[-1]:
                    last[key] = messages[-1][key]
                else:
                    last.pop(key, None)
            last["swipe_id"] = variant
        # Обычный откат не меняет связь с миром и настройки списка партий.
        for key in ("campaign_id", "title", "favorite", "status"):
            restored[key] = game[key]
        game.clear()
        game.update(restored)
        return True
    except Exception:
        _log.warning("Полный снимок для отката недоступен", exc_info=True)
        return False


def rewind(game: dict, keep: int) -> bool:
    """Вернуть состояние записанного хода. Без снимка остаётся обычный откат."""
    return 0 <= keep < len(game["messages"]) and _return_to(game, keep)


def select_variant(game: dict, n: int) -> bool:
    """Стрелки возвращают последствия варианта, список альтернатив сохраняется."""
    return _return_to(game, len(game["messages"]), n)


def _game(gid: str, request: Request) -> dict:
    game = storage.load(gid)
    if not game or game.get("id") != gid:
        raise HTTPException(404, "партия не найдена")
    require_editor(game, request)
    return game


def _points(db, pid: str | None = None) -> list:
    rows = db.execute("""SELECT p.id,p.kind,p.title,p.created,h.info FROM points AS p
                         JOIN history AS h ON h.rev=p.rev WHERE ? IS NULL OR p.id=?
                         ORDER BY p.rowid DESC""", (pid, pid))
    return [{"id": key, "kind": kind, "title": title, "created": ts, **json.loads(meta)}
            for key, kind, title, ts, meta in rows]


def _lookup(db, gid: str, pid: str) -> dict:
    row = db.execute("SELECT rev FROM points WHERE id=?", (pid,)).fetchone()
    if not row:
        raise HTTPException(404, "снимок не найден, обновите список")
    return _read(db, gid, row[0])


def _fork_world(state: dict, gid: str) -> dict | None:
    """Канон получает свою книгу. Итог этой же партии не станет чужим прошлым."""
    from .campaign import add_member

    book, game = state["campaign"], state["game"]
    if not book:
        game["campaign_id"] = ""
        return None
    cid = uuid.uuid4().hex[:12]
    if (config.saves_dir / "campaigns" / f"{cid}.json").exists():
        raise HTTPException(409, "имя файла кампании уже занято")
    book.update(id=cid, games=[], title=f"{book['title'][:28]} · {game['title'][:28]}", created_at=_now())
    for key in ("legacy", "chronicle"):
        for item in book[key]:
            if isinstance(item, dict) and item.get("game_id") == gid:
                item["game_id"] = game["id"]
    game["campaign_id"] = cid
    add_member(book, game)
    return book


def _write(state: dict, gid: str, branch: bool) -> dict:
    game = state["game"]
    target = game["id"]
    _install_assets(gid, target, state["assets"])
    book = None
    if branch or state["campaign"] != storage.load_campaign(game.get("campaign_id")):
        book = _fork_world(state, gid)
    if book:
        storage.save_campaign(book)
    try:
        storage.save(game)
    except Exception:
        if book:
            storage.delete_campaign(book["id"])
        raise
    return {"id": target, "campaign_id": game.get("campaign_id", ""), "forked": bool(book)}


@router.get("")
async def list_fates(game_id: str, request: Request) -> dict:
    game = _game(game_id, request)
    with _history(game_id) as db:
        points = _points(db)
    turns = sum(m.get("role") == "assistant" for m in game["messages"])
    known = {p["turn"] for p in points if 1 <= p["turn"] <= turns}
    return {"points": points, "missing_turns": turns - len(known)}


@router.post("")
async def save_fate(game_id: str, req: FateReq, request: Request) -> dict:
    game = _game(game_id, request)
    title = "Быстрое сохранение" if req.quick else req.title.strip()[:60]
    if not title:
        raise HTTPException(400, "дайте сохранению название")
    with _history(game_id) as db:
        if not req.quick:
            titles = db.execute("SELECT title FROM points WHERE kind='named'")
            if any(row[0].casefold() == title.casefold() for row in titles):
                raise HTTPException(409, "сохранение с таким названием уже есть")
        rev = _capture(db, game)
        pid = _mark(db, rev, "quick" if req.quick else "named", title)
        return _points(db, pid)[0]


@router.post("/{point_id}/branch")
async def branch_fate(game_id: str, point_id: str, req: BranchReq, request: Request) -> dict:
    _game(game_id, request)
    with _history(game_id) as db:
        state = _lookup(db, game_id, point_id)
        game = state["game"]
        gid = uuid.uuid4().hex[:12]
        if (config.saves_dir / f"{gid}.json").exists() or (config.saves_dir / gid).exists():
            raise HTTPException(409, "имя файла партии уже занято")
        title = req.title.strip()[:60] or f"{game['title'][:45]} · новая ветка"
        game.update(id=gid, title=title, created_at=_now(), status="active", favorite=False)
        return _write(state, game_id, True)


@router.post("/{point_id}/restore")
async def restore_fate(game_id: str, point_id: str, request: Request) -> dict:
    game = _game(game_id, request)
    if game.get("mp"):
        raise HTTPException(409, "у сетевой партии можно создать только одиночную ветку")
    with _history(game_id) as db:
        state = _lookup(db, game_id, point_id)
        _mark(db, _capture(db, game), "backup", "Перед восстановлением")
        db.commit()  # точка возврата должна быть на диске до замены основного сейва
        return _write(state, game_id, False)


@router.delete("/{point_id}")
async def delete_fate(game_id: str, point_id: str, request: Request) -> dict:
    _game(game_id, request)
    with _history(game_id) as db:
        removed = db.execute("DELETE FROM points WHERE id=? AND kind!='auto'", (point_id,))
        if not removed.rowcount:
            raise HTTPException(404, "сохранение не найдено")
    return {"ok": True}
