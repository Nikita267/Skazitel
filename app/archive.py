# -*- coding: utf-8 -*-
"""Архив партии одним файлом: сейв и картинки в ZIP — перенос между машинами и обмен.

    manifest.json   формат, версии, заголовок, число картинок
    game.json       партия текущей схемы, без мультиплеера (секреты игроков остаются дома)
    images/*.png    картинки галереи и портреты записей знаний и спутника — под их серверными именами

Импорт выдаёт партии новый id — чужая партия на этой машине ничего не перезаписывает.
Старый архив доводится до текущей схемы (storage.migrate), архив из более новой
программы отклоняется.
"""
from __future__ import annotations

import io
import json
import uuid
import zipfile
from datetime import datetime
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, Response

from . import storage
from .config import APP_VERSION, config
from .games import _IMAGE_NAME_RE, _safe_filename

router = APIRouter()

ARCHIVE_FORMAT = "skazitel-archive"
ARCHIVE_VERSION = 1                  # версия самого архива; схема сейва — отдельная, она в манифесте
MAX_UPLOAD = 512 * 1024 * 1024       # архив целиком: он читается в память
MAX_UNPACKED = 1024 * 1024 * 1024    # сумма распакованного — защита от zip-бомбы
MAX_ENTRIES = 3000
MAX_IMAGE = 48 * 1024 * 1024         # одна картинка


def _image_files(game: dict[str, Any]) -> list[str]:
    """Имена картинок партии: галерея, опорный портрет и портреты у записей знаний и
    спутника (карточки SillyTavern, фоновые портреты НПС — они в галерее не числятся).
    Без повторов, только честные имена."""
    holders: list[Any] = [*(game.get("images") or []), {"file": game.get("ref_portrait")},
                          game.get("companion"), *(game.get("lore") or [])]
    names: list[str] = []
    for pic in holders:
        f = str(pic.get("file") or pic.get("portrait") or "") if isinstance(pic, dict) else ""
        if _IMAGE_NAME_RE.fullmatch(f) and f not in names:
            names.append(f)
    return names


def build_archive(game: dict[str, Any]) -> tuple[bytes, dict[str, Any]]:
    """ZIP-архив партии целиком в памяти и манифест (он же — краткая сводка)."""
    img_dir = config.saves_dir / str(game["id"]) / "images"
    present, missing = [], 0
    for f in _image_files(game):
        if (img_dir / f).is_file():
            present.append(f)
        else:
            missing += 1
    solo = {k: v for k, v in game.items() if k not in ("mp", "ctx")}
    manifest = {"format": ARCHIVE_FORMAT, "format_version": ARCHIVE_VERSION, "app": APP_VERSION,
                "schema_version": storage.SCHEMA_VERSION, "title": game.get("title", ""),
                "exported_at": datetime.now().isoformat(timespec="seconds"),
                "images": len(present), "missing": missing}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1),
                   compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("game.json", json.dumps(solo, ensure_ascii=False, indent=1),
                   compress_type=zipfile.ZIP_DEFLATED)
        for f in present:
            z.write(img_dir / f, f"images/{f}", compress_type=zipfile.ZIP_STORED)   # PNG уже сжат
    return buf.getvalue(), manifest


def _is_image(data: bytes) -> bool:
    """Содержимое — правда картинка (PNG, JPEG или WebP), а не что-то под этим именем."""
    return (data.startswith(b"\x89PNG") or data.startswith(b"\xff\xd8\xff")
            or (data.startswith(b"RIFF") and data[8:12] == b"WEBP"))


def _version(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else -1


def read_archive(raw: bytes) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Разобрать архив: партия (новый id выдаст импорт) и картинки по именам.

    Ошибки — HTTPException с причиной. Распаковываются только manifest.json, game.json
    и images/<честное имя>; остальные записи архива не читаются.
    """
    if len(raw) > MAX_UPLOAD:
        raise HTTPException(413, "архив больше 512 МБ")
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise HTTPException(400, "это не архив партии (ожидался ZIP)")
    with z:
        infos = z.infolist()
        if len(infos) > MAX_ENTRIES or sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise HTTPException(413, "в архиве слишком много или слишком большие файлы")

        def entry(name: str) -> bytes:
            try:
                return z.read(name)
            except KeyError:
                raise HTTPException(400, f"в архиве нет {name}")
            except Exception:
                raise HTTPException(400, f"{name} в архиве повреждён")

        def document(name: str) -> Any:
            try:
                return json.loads(entry(name).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise HTTPException(400, f"{name} в архиве повреждён")

        manifest = document("manifest.json")
        if not isinstance(manifest, dict) or manifest.get("format") != ARCHIVE_FORMAT:
            raise HTTPException(400, "это не архив Сказителя")
        version = _version(manifest.get("format_version"))
        if version < 1:
            raise HTTPException(400, "неизвестная версия архива")
        if version > ARCHIVE_VERSION:
            raise HTTPException(400, "архив создан более новой версией программы — обновите Сказитель")
        game = document("game.json")
        if (not isinstance(game, dict) or not isinstance(game.get("title"), str)
                or not isinstance(game.get("messages"), list)):
            raise HTTPException(400, "в архиве не партия: нужны заголовок и сообщения")
        images: dict[str, bytes] = {}
        for info in infos:
            name = info.filename
            fname = name[len("images/"):] if name.startswith("images/") else ""
            # только честное имя без путей: записи вроде images/../../x.png не распаковываются
            if info.is_dir() or not fname or not _IMAGE_NAME_RE.fullmatch(fname) or fname in images:
                continue
            if info.file_size > MAX_IMAGE:
                raise HTTPException(413, f"картинка {fname} больше 48 МБ")
            data = entry(name)
            if _is_image(data):
                images[fname] = data
    return game, images


def _attachment(name: str) -> str:
    """Заголовок скачивания: русское имя кодируется по RFC 5987, запасное — латиницей."""
    try:
        name.encode("latin-1")   # HTTP-заголовки — только latin-1
        return f'attachment; filename="{name}"'
    except UnicodeEncodeError:
        return f"attachment; filename=skazitel-game.zip; filename*=UTF-8''{quote(name)}"


@router.get("/api/games/{game_id}/export/archive")
async def export_archive(game_id: str) -> Response:
    """Скачать архив партии одним файлом — унести на другую машину или передать."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    data, _ = build_archive(game)
    stem = _safe_filename(str(game.get("title") or "")) or "game"
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": _attachment(f"skazitel-{stem}-{datetime.now():%Y%m%d}.zip")})


@router.post("/api/import/archive")
async def import_archive(request: Request) -> dict[str, Any]:
    """Создать партию из загруженного архива: новый id, картинки на диске, без мультиплеера и кампании."""
    game, images = read_archive(await request.body())
    version = game.get("schema_version")
    if isinstance(version, int) and version > storage.SCHEMA_VERSION:
        raise HTTPException(400, f"партия записана более новой версией программы (схема {version}) — обновите Сказитель")
    for key in ("mp", "ctx"):   # мультиплеер с секретами игроков и расчётный контекст — не переносимы
        game.pop(key, None)
    # выживают только ссылки с настоящим файлом: ни галерея, ни портреты не должны показывать пропажу
    lost = [f for f in _image_files(game) if f not in images]
    game["images"] = [pic for pic in game.get("images") or []
                      if isinstance(pic, dict) and str(pic.get("file") or "") in images]
    if game.get("ref_portrait") and str(game["ref_portrait"]) not in images:
        game.pop("ref_portrait", None)
    for holder in [game.get("companion"), *(game.get("lore") or [])]:   # портреты записей знаний и спутника
        if isinstance(holder, dict) and holder.get("portrait") and str(holder["portrait"]) not in images:
            holder.pop("portrait", None)
    game = storage.migrate(game)   # старый архив доводится до текущей схемы
    game["id"] = uuid.uuid4().hex[:12]
    game["title"] = game["title"][:60]
    game.setdefault("created_at", datetime.now().isoformat(timespec="seconds"))
    # кампания остаётся дома: книга мира — другой файл, в архиве её нет. Партия из архива
    # самостоятельная — со своей копией знаний и кодекса; id чужой машины не должен висеть
    detached = bool(game.get("campaign_id"))
    game["campaign_id"] = ""
    written = [f for f in _image_files(game) if f in images]
    if written:
        img_dir = config.saves_dir / game["id"] / "images"
        img_dir.mkdir(parents=True, exist_ok=True)
        for f in written:
            (img_dir / f).write_bytes(images[f])
    storage.save(game)   # партия появляется в списке последней: картинки уже на месте
    return {**game, "imported": {"images": len(written), "missing": len(lost)}, "campaign_detached": detached}
